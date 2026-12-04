"""Regression tests for GitHub Issues #5 (Comment 2), #6, and #7."""
import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx

if 'DRAWING_DATA' not in os.environ:
    os.environ['DRAWING_DATA'] = tempfile.mkdtemp(prefix='drawing-test-i67-')

from . import main
from .auth import Auth, digest
from .comfy import Comfy, SYNC_CODE
from .database import Database
from .drive import Drive
from .oauth_flow import OAuthFlowManager
from .runtime import Runtime, private_json
from .test_issues_2_to_5 import _ThreadingHTTPServer, _make_range_handler
from .workflows import WorkflowStore

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / 'workflows'


def _write_colab_cred(root: Path, name: str = 'colab.json') -> Path:
    target = root / name
    private_json(
        target,
        {
            'client_id': 'cid-test',
            'client_secret': 'sec-test',
            'refresh_token': '1//ref-test',
            'access_token': 'ya29.tok-test',
            'expires_at': 9999999999,
        },
    )
    return target


class Issues6And7Tests(unittest.IsolatedAsyncioTestCase):
    def test_runtime_json_chinese_utf8_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rt_path = root / 'runtime.json'
            payload = {
                'state': 'error',
                'message': '暂无空闲算力，已中止（中文状态测试）',
                'error': 'Colab 隧道暂不可用或无空闲算力',
                'logs': [{'time': 1.0, 'message': '申请 G4 失败：无可用实例'}],
            }
            private_json(rt_path, payload)
            old_env = os.environ.get('DRAWING_DATA')
            os.environ['DRAWING_DATA'] = str(root)
            try:
                rt = Runtime(lambda: {})
                self.assertEqual(rt.handle['state'], 'error')
                self.assertEqual(rt.handle['error'], 'Colab 隧道暂不可用或无空闲算力')
            finally:
                if old_env is None:
                    os.environ.pop('DRAWING_DATA', None)
                else:
                    os.environ['DRAWING_DATA'] = old_env

    async def test_high_ram_passthrough_and_l4_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cred = _write_colab_cred(root)
            seen_assign_params = []

            rt = Runtime(lambda: {'colab_credentials_file': str(cred), 'mode': 'temporary'})
            rt.path = root / 'runtime.json'

            async def fake_execute(code, timeout=120, *, activity=True, interrupt_on_timeout=True):
                if 'DRAWING_READY:' in code:
                    return {'stdout': 'DRAWING_READY:' + json.dumps({'comfy': True, 'gpu': 'Tesla T4'}) + '\n', 'executionError': None}
                return {'stdout': 'OK\n', 'executionError': None}

            async def fake_tun(method, path, params=None, headers=None, account_id=None):
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 50.0, 'consumptionRateHourly': 2.0, 'assignmentsCount': 0, 'eligibleGpus': ['T4', 'L4', 'A100']}
                if path == '/tun/m/assignments':
                    return []
                if path == '/tun/m/assign':
                    if method == 'GET':
                        seen_assign_params.append(dict(params or {}))
                        return {'token': 'tok-1'}
                    return {
                        'endpoint': f'ep-{len(seen_assign_params)}',
                        'accelerator': (params or {}).get('accelerator', 'T4'),
                        'runtimeProxyInfo': {'url': 'https://proxy.example', 'token': 'ptok', 'tokenExpiresInSeconds': 3600},
                    }
                return {}

            rt.execute = fake_execute
            rt._tun_call = fake_tun

            await rt.start(gpu='T4', mode='temporary', high_ram=True)
            self.assertEqual(seen_assign_params[0].get('shape'), 'hm')
            self.assertEqual(rt.handle.get('high_ram'), True)

            rt.handle = {'state': 'off'}
            await rt.start(gpu='L4', mode='temporary', high_ram=True)
            self.assertNotIn('shape', seen_assign_params[1])

    async def test_api_runtime_start_forwards_high_ram_and_guards_409(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = Database(root / 'studio.sqlite3')
            db.save('settings', {'id': 'main', 'mode': 'temporary', 'high_ram': False})
            _write_colab_cred(root)
            rt = Runtime(lambda: db.get('settings', 'main') or {})
            rt.path = root / 'runtime.json'
            dr = Drive(lambda: {})
            mgr = OAuthFlowManager(rt, dr)

            captured_start = {}

            async def fake_start(gpu='G4', mode='temporary', **kwargs):
                captured_start['gpu'] = gpu
                captured_start['mode'] = mode
                captured_start.update(kwargs)

            rt.start = fake_start

            old_db, old_rt, old_dr, old_mgr, old_auth = main.db, main.runtime, main.drive, main.oauth_flows, main.auth
            main.db, main.runtime, main.drive, main.oauth_flows = db, rt, dr, mgr
            main.auth = Auth(db)
            token_val = 'test-highram-tok'
            main.auth.sessions[digest(token_val)] = time.time() + 3600
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://draw.example.com') as client:
                    resp = await client.post(
                        '/api/runtime/start',
                        json={'gpu': 'T4', 'mode': 'temporary', 'high_ram': True},
                        cookies={'drawing_session': token_val},
                    )
                    self.assertEqual(resp.status_code, 202)
                    data = resp.json()
                    self.assertEqual(data['high_ram'], True)
                    self.assertEqual((db.get('settings', 'main') or {}).get('high_ram'), True)
                    await asyncio.sleep(0)
                    self.assertEqual(captured_start.get('high_ram'), True)

                    # 409 conflict must not overwrite persisted high_ram setting
                    rt.handle = {'state': 'ready', 'endpoint': 'ep-busy'}
                    resp2 = await client.post(
                        '/api/runtime/start',
                        json={'gpu': 'T4', 'mode': 'temporary', 'high_ram': False},
                        cookies={'drawing_session': token_val},
                    )
                    self.assertEqual(resp2.status_code, 409)
                    self.assertEqual((db.get('settings', 'main') or {}).get('high_ram'), True)
            finally:
                main.db, main.runtime, main.drive, main.oauth_flows, main.auth = old_db, old_rt, old_dr, old_mgr, old_auth

    def test_anima_base_workflow_builds_and_stacks_optional_loras(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkflowStore(Path(tmp))
            anima_doc = json.loads((WORKFLOWS_DIR / 'anima-base.json').read_text(encoding='utf-8'))
            rec = store.save(anima_doc)
            self.assertEqual(rec['id'], 'anima-base')

            built = store.build(
                {
                    'workflow_id': 'anima-base',
                    'prompt': '1girl, azure eyes, studio anime lighting',
                    'negative_prompt': 'lowres, bad hands',
                    'width': 1024,
                    'height': 1024,
                    'steps': 10,
                    'cfg': 3.5,
                    'shift': 3.2,
                    'seed': 12345,
                    'loras': [
                        {'id': 'anima-turbo-lora-v0.2.safetensors', 'strength': 1.0},
                        {'id': 'anima-highres-aesthetic-boost.safetensors', 'strength': 0.75},
                    ],
                }
            )
            prompt = built['prompt']
            self.assertEqual(prompt['5']['inputs']['text'], '1girl, azure eyes, studio anime lighting')
            self.assertEqual(prompt['6']['inputs']['text'], 'lowres, bad hands')
            self.assertEqual(prompt['4']['inputs']['shift'], 3.2)
            self.assertEqual(prompt['7']['inputs']['width'], 1024)
            self.assertEqual(prompt['8']['inputs']['steps'], 10)
            self.assertIn('extra_lora_1', prompt)
            self.assertIn('extra_lora_2', prompt)
            self.assertEqual(prompt['8']['inputs']['model'], ['extra_lora_2', 0])

            req_names = [m.get('filename') or m.get('comfy_name') for m in built['required_models']]
            for expected in (
                'anima-base-v1.0.safetensors',
                'qwen_3_06b_base.safetensors',
                'qwen_image_vae.safetensors',
                'anima-turbo-lora-v0.2.safetensors',
                'anima-highres-aesthetic-boost.safetensors',
            ):
                self.assertIn(expected, req_names)

    def _run_sync_code(self, ns: dict, payload: dict) -> dict:
        encoded = base64.b64encode(json.dumps(payload).encode()).decode()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            exec(SYNC_CODE.replace('PAYLOAD', repr(encoded)), ns)
        lines = [line[len('DRAWING_RESULT:'):] for line in buf.getvalue().splitlines() if line.startswith('DRAWING_RESULT:')]
        self.assertTrue(lines, f'Missing DRAWING_RESULT line in stdout: {buf.getvalue()!r}')
        return json.loads(lines[-1])

    def test_sync_code_subprocess_isolation_idempotent_start_and_cancel_resume(self):
        data = bytes(((i * 97 + 31) & 0xFF) for i in range(256 * 1024))
        expected_md5 = hashlib.md5(data).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = {'lock': threading.Lock(), 'requests': [], 'completed_ranges': []}
            srv = _ThreadingHTTPServer(('127.0.0.1', 0), _make_range_handler(data, state))
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                ns = {}
                target = root / 'models' / 'diffusion_models' / 'isolated_sub.safetensors'
                base_payload = {
                    'path': str(target),
                    'relative': 'diffusion_models/isolated_sub.safetensors',
                    'file_id': 'drive-sub-1',
                    'download_url': f'http://127.0.0.1:{port}/dl',
                    'size': len(data),
                    'modified_at': '2026-12-04T00:00:00Z',
                    'md5': expected_md5,
                    'token': 'tok-sub-secret',
                    'concurrency': 3,
                    'min_parallel_bytes': 64 * 1024,
                    'segment_bytes': 64 * 1024,
                    'expires_at': time.time() + 60,
                }
                s1 = self._run_sync_code(ns, {**base_payload, 'action': 'start', 'job_id': 'job-sub-1'})
                self.assertIn('pid', s1)
                self.assertNotEqual(s1['pid'], os.getpid())

                # Re-issuing start while alive must idempotently reattach to same job_id & pid
                s_dup = self._run_sync_code(ns, {**base_payload, 'action': 'start', 'job_id': 'job-sub-dup'})
                self.assertEqual(s_dup['job_id'], s1['job_id'])
                self.assertEqual(s_dup['pid'], s1['pid'])

                final = s_dup
                deadline = time.monotonic() + 15
                while final['stage'] in ('preparing', 'downloading', 'verifying') and time.monotonic() < deadline:
                    time.sleep(0.05)
                    final = self._run_sync_code(ns, {
                        'action': 'poll',
                        'path': str(target),
                        'job_id': s1['job_id'],
                        'expires_at': time.time() + 60,
                    })
                self.assertEqual(final['stage'], 'ready')
                self.assertEqual(target.read_bytes(), data)
                self.assertTrue(target.with_name(target.name + '.drive.json').exists())

                # Phase 2: cancel in-flight subprocess keeps .part + .part.json and resumes to ready
                target2 = root / 'models' / 'diffusion_models' / 'isolated_cancel_resume.safetensors'
                release_gate = threading.Event()
                first_chunk_seen = threading.Event()

                class GatedRangeHandler(srv.RequestHandlerClass):
                    def do_GET(self):
                        range_hdr = self.headers.get('Range') or ''
                        if range_hdr.startswith('bytes=0-'):
                            super().do_GET()
                            return
                        first_chunk_seen.set()
                        release_gate.wait(timeout=5)
                        super().do_GET()

                srv.RequestHandlerClass = GatedRangeHandler
                payload2 = {
                    **base_payload,
                    'path': str(target2),
                    'relative': 'diffusion_models/isolated_cancel_resume.safetensors',
                    'file_id': 'drive-sub-2',
                    'concurrency': 2,
                    'action': 'start',
                    'job_id': 'job-sub-cancel',
                    'expires_at': time.time() + 60,
                }
                s_c = self._run_sync_code(ns, payload2)
                self.assertTrue(first_chunk_seen.wait(timeout=5))
                self._run_sync_code(ns, {
                    'action': 'cancel',
                    'path': str(target2),
                    'job_id': s_c['job_id'],
                    'expires_at': time.time() + 60,
                })
                release_gate.set()
                cancel_deadline = time.monotonic() + 10
                while s_c['stage'] not in ('cancelled', 'error', 'ready') and time.monotonic() < cancel_deadline:
                    time.sleep(0.05)
                    s_c = self._run_sync_code(ns, {
                        'action': 'poll',
                        'path': str(target2),
                        'job_id': s_c['job_id'],
                        'expires_at': time.time() + 60,
                    })
                self.assertEqual(s_c['stage'], 'cancelled')
                self.assertTrue(target2.with_name(target2.name + '.part').exists())
                self.assertTrue(target2.with_name(target2.name + '.part.json').exists())

                resumed = self._run_sync_code(ns, {
                    **base_payload,
                    'path': str(target2),
                    'relative': 'diffusion_models/isolated_cancel_resume.safetensors',
                    'file_id': 'drive-sub-2',
                    'action': 'start',
                    'job_id': 'job-sub-resume',
                    'expires_at': time.time() + 60,
                })
                res_deadline = time.monotonic() + 15
                while resumed['stage'] in ('preparing', 'downloading', 'verifying') and time.monotonic() < res_deadline:
                    time.sleep(0.05)
                    resumed = self._run_sync_code(ns, {
                        'action': 'poll',
                        'path': str(target2),
                        'job_id': resumed['job_id'],
                        'expires_at': time.time() + 60,
                    })
                self.assertEqual(resumed['stage'], 'ready')
                self.assertEqual(target2.read_bytes(), data)
            finally:
                srv.shutdown()
                srv.server_close()

    async def test_comfy_sync_model_retries_transient_start_timeouts(self):
        start_calls = 0

        class StartTimeoutRuntime:
            def __init__(self):
                self.handle = {'endpoint': 'ep-start-retry'}

            async def execute(self, source, timeout=120, **kwargs):
                nonlocal start_calls
                b64_match = re.findall(r"'([A-Za-z0-9+/=]{16,})'", source)
                req = json.loads(base64.b64decode(b64_match[-1]))
                if req['action'] == 'start':
                    start_calls += 1
                    if start_calls <= 2:
                        raise TimeoutError('control channel busy during start')
                    return {
                        'stdout': 'DRAWING_RESULT:' + json.dumps({
                            'job_id': req['job_id'],
                            'stage': 'downloading',
                            'filename': 'big.safetensors',
                            'downloaded_bytes': 100,
                            'total_bytes': 1000,
                            'download_progress': 0.1,
                            'error': None,
                        })
                    }
                if req['action'] == 'poll':
                    return {
                        'stdout': 'DRAWING_RESULT:' + json.dumps({
                            'job_id': req['job_id'],
                            'stage': 'ready',
                            'filename': 'big.safetensors',
                            'downloaded_bytes': 1000,
                            'total_bytes': 1000,
                            'download_progress': 1.0,
                            'error': None,
                            'result': {'path': 'checkpoints/big.safetensors', 'cached': False},
                        })
                    }
                return {'stdout': 'DRAWING_RESULT:{}'}

        class FakeDrive:
            async def metadata(self, fid):
                return {'size': '1000', 'modifiedTime': 't1', 'md5Checksum': 'abc'}

            async def access_token(self):
                return 'tok'

        comfy = Comfy(StartTimeoutRuntime())
        comfy.sync_poll_interval = 0.001
        comfy.sync_start_max_timeouts = 4
        res = await comfy.sync_model(
            {'id': 'driveid999', 'drive_file_id': 'driveid999', 'filename': 'big.safetensors', 'kind': 'checkpoints'},
            FakeDrive(),
        )
        self.assertEqual(res['path'], 'checkpoints/big.safetensors')
        self.assertEqual(start_calls, 3)
