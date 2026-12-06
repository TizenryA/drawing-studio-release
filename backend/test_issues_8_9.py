"""Regression tests for GitHub Issues #7 (follow-up), #8, and #9."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

if 'DRAWING_DATA' not in os.environ:
    os.environ['DRAWING_DATA'] = tempfile.mkdtemp(prefix='drawing-test-i89-')

from . import main
from .auth import Auth, digest
from .database import Database
from .drive import Drive
from .oauth_flow import OAuthFlowManager
from .runtime import HIGH_RAM_FIXED_GPUS, Runtime, TunnelRequestError, effective_gpu_vram_gb
from .test_issues_6_7 import WORKFLOWS_DIR, _write_colab_cred
from .workflows import WorkflowStore

REPO_ROOT = Path(__file__).resolve().parent.parent


class Issues8And9Tests(unittest.IsolatedAsyncioTestCase):
    async def test_high_ram_excludes_g4_h100_l4_and_a100_high_ram_80gb_fallback(self):
        self.assertTrue({'G4', 'L4', 'H100', 'V5E1', 'V6E1'}.issubset(HIGH_RAM_FIXED_GPUS))
        self.assertEqual(effective_gpu_vram_gb('A100', high_ram=True), 80)
        self.assertEqual(effective_gpu_vram_gb('A100', high_ram=False), 40)
        self.assertEqual(effective_gpu_vram_gb('G4', high_ram=False), 96)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cred = _write_colab_cred(root)
            seen_assign_params = []
            eligible = ['G4', 'H100', 'A100', 'L4', 'T4']

            rt = Runtime(lambda: {'colab_credentials_file': str(cred), 'mode': 'temporary'})
            rt.path = root / 'runtime.json'

            async def fake_execute(code, timeout=120, *, activity=True, interrupt_on_timeout=True):
                if 'DRAWING_READY:' in code:
                    return {'stdout': 'DRAWING_READY:' + json.dumps({'comfy': True, 'gpu': 'GPU'}) + '\n', 'executionError': None}
                return {'stdout': 'OK\n', 'executionError': None}

            async def fake_tun(method, path, params=None, headers=None, account_id=None):
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 50.0, 'consumptionRateHourly': 2.0, 'assignmentsCount': 0, 'eligibleGpus': list(eligible)}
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

            for fixed_gpu in ('G4', 'H100', 'L4'):
                rt.handle = {'state': 'off'}
                await rt.start(gpu=fixed_gpu, mode='temporary', high_ram=True)
                self.assertNotIn('shape', seen_assign_params[-1], f'{fixed_gpu} must not send shape=hm')

            rt.handle = {'state': 'off'}
            await rt.start(gpu='A100', mode='temporary', high_ram=True)
            self.assertEqual(seen_assign_params[-1].get('shape'), 'hm')

            # Fallback with min_vram_gb=80 and only A100 eligible: passes with high_ram=True, rejects with False
            eligible = ['A100']
            rt.handle = {'state': 'off'}
            await rt.start(
                gpu='G4',
                mode='temporary',
                gpu_strategy='fallback',
                fallback_gpus=['G4', 'A100'],
                min_vram_gb=80,
                high_ram=True,
            )
            self.assertEqual(seen_assign_params[-1].get('accelerator'), 'A100')
            self.assertEqual(seen_assign_params[-1].get('shape'), 'hm')

            rt.handle = {'state': 'off'}
            with self.assertRaises(TunnelRequestError) as ctx:
                await rt.start(
                    gpu='G4',
                    mode='temporary',
                    gpu_strategy='fallback',
                    fallback_gpus=['G4', 'A100'],
                    min_vram_gb=80,
                    high_ram=False,
                )
            self.assertIn('80', str(ctx.exception))

    async def test_api_runtime_start_fixed_gpu_preserves_saved_high_ram_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = Database(root / 'studio.sqlite3')
            db.save('settings', {'id': 'main', 'mode': 'temporary', 'high_ram': True})
            _write_colab_cred(root)
            rt = Runtime(lambda: db.get('settings', 'main') or {})
            rt.path = root / 'runtime.json'
            dr = Drive(lambda: {})
            mgr = OAuthFlowManager(rt, dr)

            async def fake_start(gpu='G4', mode='temporary', **kwargs):
                return None

            rt.start = fake_start

            old_db, old_rt, old_dr, old_mgr, old_auth = main.db, main.runtime, main.drive, main.oauth_flows, main.auth
            main.db, main.runtime, main.drive, main.oauth_flows = db, rt, dr, mgr
            main.auth = Auth(db)
            token_val = 'test-fixed-gpu-tok'
            main.auth.sessions[digest(token_val)] = time.time() + 3600
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://draw.example.com') as client:
                    resp = await client.post(
                        '/api/runtime/start',
                        json={'gpu': 'G4', 'mode': 'temporary', 'high_ram': False},
                        cookies={'drawing_session': token_val},
                    )
                    self.assertEqual(resp.status_code, 202)
                    await asyncio.sleep(0)
                    # Starting a fixed High-RAM GPU must not erase saved high_ram=True preference
                    self.assertEqual((db.get('settings', 'main') or {}).get('high_ram'), True)
            finally:
                main.db, main.runtime, main.drive, main.oauth_flows, main.auth = old_db, old_rt, old_dr, old_mgr, old_auth

    async def test_workflow_sync_bundled_incremental_preserves_user_edits_and_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = WorkflowStore(root)

            moss_custom = json.loads((WORKFLOWS_DIR / 'moss-base.json').read_text(encoding='utf-8'))
            moss_custom['name'] = 'User Custom MOSS'
            (store.directory / 'moss-base.json').write_text(json.dumps(moss_custom, ensure_ascii=False), encoding='utf-8')
            self.assertIsNone(store.get('anima-base'))

            res1 = store.sync_bundled(WORKFLOWS_DIR)
            self.assertIn('anima-base', res1['added'])
            self.assertIn('moss-base', res1['skipped'])
            self.assertEqual(res1['errors'], [])
            self.assertEqual(store.get('moss-base')['name'], 'User Custom MOSS')
            self.assertIsNotNone(store.get('anima-base'))

            # Second pass must be idempotent
            res2 = store.sync_bundled(WORKFLOWS_DIR)
            self.assertEqual(res2['added'], [])
            self.assertIn('anima-base', res2['skipped'])

            # Invalid JSON preset must be recorded in errors without crashing sync
            bad_src = root / 'bad_bundled'
            bad_src.mkdir()
            (bad_src / 'broken.json').write_text('{not valid json', encoding='utf-8')
            res_bad = store.sync_bundled(bad_src)
            self.assertEqual(res_bad['added'], [])
            self.assertEqual(len(res_bad['errors']), 1)
            self.assertEqual(res_bad['errors'][0]['file'], 'broken.json')

            # API endpoint POST /api/workflows/sync-defaults
            api_data = root / 'api_data'
            api_store = WorkflowStore(api_data)
            (api_store.directory / 'moss-base.json').write_text(json.dumps(moss_custom, ensure_ascii=False), encoding='utf-8')
            db = Database(api_data / 'studio.sqlite3')

            old_db, old_wf, old_auth, old_root = main.db, main.workflows, main.auth, main.ROOT
            main.db, main.workflows, main.ROOT = db, api_store, REPO_ROOT
            main.auth = Auth(db)
            token_val = 'test-wf-sync-tok'
            main.auth.sessions[digest(token_val)] = time.time() + 3600
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://draw.example.com') as client:
                    resp = await client.post('/api/workflows/sync-defaults', cookies={'drawing_session': token_val})
                    self.assertEqual(resp.status_code, 200)
                    payload = resp.json()
                    self.assertIn('anima-base', payload['added'])
                    self.assertIn('moss-base', payload['skipped'])
                    self.assertEqual(api_store.get('moss-base')['name'], 'User Custom MOSS')

                    resp2 = await client.post('/api/workflows/sync-defaults', cookies={'drawing_session': token_val})
                    self.assertEqual(resp2.status_code, 200)
                    self.assertEqual(resp2.json()['added'], [])
            finally:
                main.db, main.workflows, main.auth, main.ROOT = old_db, old_wf, old_auth, old_root

    def test_lifespan_auto_syncs_bundled_workflows_on_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / 'data'
            (data_dir / 'workflows').mkdir(parents=True)
            moss_custom = json.loads((WORKFLOWS_DIR / 'moss-base.json').read_text(encoding='utf-8'))
            moss_custom['name'] = 'Existing Customized MOSS'
            (data_dir / 'workflows' / 'moss-base.json').write_text(
                json.dumps(moss_custom, ensure_ascii=False), encoding='utf-8'
            )

            script = (
                'import asyncio, json\n'
                'from backend import main\n'
                'async def run():\n'
                '    async with main.lifespan(main.app):\n'
                '        return {\n'
                '            "anima": main.workflows.get("anima-base") is not None,\n'
                '            "moss_name": main.workflows.get("moss-base")["name"],\n'
                '        }\n'
                'print("LIFESPAN_CHECK:" + json.dumps(asyncio.run(run())))\n'
            )
            env = {**os.environ, 'DRAWING_ROOT': str(REPO_ROOT), 'DRAWING_DATA': str(data_dir)}
            proc = subprocess.run(
                [sys.executable, '-c', script],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            marker = [ln[len('LIFESPAN_CHECK:'):] for ln in proc.stdout.splitlines() if ln.startswith('LIFESPAN_CHECK:')]
            self.assertTrue(marker, f'Missing LIFESPAN_CHECK output: {proc.stdout!r}\n{proc.stderr!r}')
            result = json.loads(marker[-1])
            self.assertTrue(result['anima'])
            self.assertEqual(result['moss_name'], 'Existing Customized MOSS')

    def test_windows_launch_scripts_crlf_bom_and_ps51_compat(self):
        gitattr = (REPO_ROOT / '.gitattributes').read_text(encoding='utf-8')
        self.assertIn('*.bat text eol=crlf', gitattr)
        self.assertIn('*.ps1 text eol=crlf', gitattr)

        bat_bytes = (REPO_ROOT / 'ops' / 'start-windows.bat').read_bytes()
        self.assertFalse(bat_bytes.startswith(b'\xef\xbb\xbf'), '.bat must not have UTF-8 BOM')
        bat_crlf = bat_bytes.count(b'\r\n')
        self.assertGreaterEqual(bat_crlf, 12)
        self.assertEqual(bat_bytes.count(b'\n'), bat_crlf, 'start-windows.bat must have zero bare LF bytes')

        ps1_bytes = (REPO_ROOT / 'ops' / 'start-windows.ps1').read_bytes()
        self.assertTrue(ps1_bytes.startswith(b'\xef\xbb\xbf'), 'start-windows.ps1 must keep UTF-8 BOM for PowerShell 5.1')
        ps1_crlf = ps1_bytes.count(b'\r\n')
        self.assertGreaterEqual(ps1_crlf, 100)
        self.assertEqual(ps1_bytes.count(b'\n'), ps1_crlf, 'start-windows.ps1 must have zero bare LF bytes')

        ps1_text = ps1_bytes.decode('utf-8-sig')
        self.assertIn('$ErrorActionPreference = "Continue"', ps1_text)
        # Ensure Continue mode guards dependency probe, pip install, and uvicorn run
        dep_idx = ps1_text.index('import uvicorn, fastapi, httpx')
        pip_idx = ps1_text.index('-m pip install -r')
        uvi_idx = ps1_text.index('-m uvicorn backend.main:app')
        self.assertGreater(ps1_text.rindex('$ErrorActionPreference = "Continue"', 0, dep_idx), 0)
        self.assertGreater(ps1_text.rindex('$ErrorActionPreference = "Continue"', 0, pip_idx), dep_idx)
        self.assertGreater(ps1_text.rindex('$ErrorActionPreference = "Continue"', 0, uvi_idx), pip_idx)


if __name__ == '__main__':
    unittest.main()
