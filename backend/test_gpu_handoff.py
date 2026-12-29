"""Offline unit tests for Drawing <-> LLM same-GPU handoff, fault injection, and ownership invariants."""
import asyncio
import atexit
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if 'DRAWING_DATA' not in os.environ:
    _TEST_DATA_DIR = tempfile.mkdtemp(prefix='drawing-test-handoff-')
    os.environ['DRAWING_DATA'] = _TEST_DATA_DIR
    atexit.register(shutil.rmtree, _TEST_DATA_DIR, True)

from . import main
from .cu_accounting import CuLedger
from .database import Database
from .llm_runtime import LlmRuntime
from .runtime import AdapterError, Runtime, normalize_handoff_gpu


def _write_colab_cred(path: Path, name: str = 'colab.json') -> Path:
    target = path / name
    target.write_text(json.dumps({
        'client_id': 'cid-test',
        'client_secret': 'sec-test',
        'refresh_token': '1//ref-test',
        'access_token': 'ya29.tok-test',
        'expires_at': 9999999999,
    }))
    return target


def _make_ready_handle(scope: str, *, gpu: str = 'L4', endpoint: str = 'm-s-handoff-1') -> dict:
    now = time.time()
    base = {
        'state': 'ready',
        'gpu': gpu,
        'actual_gpu': f'NVIDIA {gpu}',
        'mode': 'temporary',
        'colab_account': 'default',
        'high_ram': False,
        'endpoint': endpoint,
        'proxy_url': f'https://{endpoint}.example.com',
        'proxy_token': 'tok-live-123',
        'proxy_expires_at': now + 3600,
        'assign_params': {'variant': 'GPU', 'accelerator': gpu},
        'request_id': 'req-1',
        'session_start_balance': 100.0,
        'started_at': now - 600,
        'ready_at': now - 500,
        'last_activity': now - 10,
        'error': None,
        'logs': [],
    }
    if scope == 'llm':
        base.update({
            'engine': 'llama_cpp',
            'model_alias': 'qwen3.8-27b-uncensored',
            'repo_id': 'example/repo',
            'filename': 'model.gguf',
        })
    return base


class GpuHandoffTests(unittest.IsolatedAsyncioTestCase):
    def _build_pair(self, tmp: str):
        base = Path(tmp)
        cred = _write_colab_cred(base)
        ledger = CuLedger(base / 'cu_ledger.json')
        events: list[tuple[str, dict]] = []

        def emit(ev, payload=None):
            events.append((ev, dict(payload) if isinstance(payload, dict) else {}))

        settings_fn = lambda: {
            'mode': 'temporary',
            'comfy_workers': 1,
            'colab_credentials_path': str(cred),
            'active_colab_account': 'default',
        }
        img_rt = Runtime(
            settings_fn,
            emit,
            cu_ledger=ledger,
            scope='image',
        )
        img_rt.path = base / 'runtime.json'
        img_rt.handle = {'state': 'off'}
        llm_rt = LlmRuntime(
            settings_fn,
            emit,
            cu_ledger=ledger,
            scope='llm',
            data_dir=base,
        )
        return img_rt, llm_rt, ledger, events

    def assert_single_owner(self, img_rt: Runtime, llm_rt: LlmRuntime, endpoint: str):
        owners = [
            name for name, rt in (('image', img_rt), ('llm', llm_rt))
            if rt.handle.get('endpoint') == endpoint
        ]
        self.assertEqual(len(owners), 1, f'Expected exactly one owner of {endpoint}, got {owners}')

    def test_normalize_handoff_gpu_rules(self):
        # Observed actual_gpu takes precedence over requested gpu tier.
        self.assertEqual(normalize_handoff_gpu({'gpu': 'G4', 'actual_gpu': 'NVIDIA L4'}), 'L4')
        self.assertEqual(normalize_handoff_gpu({'gpu': '', 'actual_gpu': 'NVIDIA A100-SXM4-80GB'}), 'A100_80GB')
        self.assertEqual(normalize_handoff_gpu({'gpu': '', 'actual_gpu': 'NVIDIA A100-SXM4-40GB'}), 'A100')
        self.assertEqual(normalize_handoff_gpu({'gpu': '', 'actual_gpu': 'NVIDIA RTX PRO 6000 Blackwell'}), 'G4')
        self.assertEqual(normalize_handoff_gpu({'gpu': 'l4'}), 'L4')
        with self.assertRaises(AdapterError):
            normalize_handoff_gpu({'gpu': '', 'actual_gpu': 'Unknown Custom Accelerator'})

    async def test_image_to_llm_handoff_preserves_saved_gpu_refreshed_conn_and_cu(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, ledger, _ = self._build_pair(tmp)
            llm_rt.update_config({'gpu': 'G4', 'gpu_strategy': 'fallback'})

            img_rt.handle = _make_ready_handle('image', gpu='L4', endpoint='m-s-l4-1')
            img_rt._save()
            ledger.start_session('image', account_id='default', gpu='L4', endpoint='m-s-l4-1', started_at=1000.0, start_balance=100.0)
            ledger.record_sample(
                'default',
                balance=95.0,
                consumption_rate=5.0,
                assignments_count=1,
                active_runtimes=[{'scope': 'image', 'account_id': 'default', 'gpu': 'L4', 'endpoint': 'm-s-l4-1', 'active': True}],
                now=4600.0,
            )

            seen_states_before_execute = []

            async def fake_img_execute(code, timeout=120, **kwargs):
                seen_states_before_execute.append(img_rt.handle.get('state'))
                # Simulate proxy token & kernel refresh during execute() (M09).
                img_rt._save(proxy_token='tok-refreshed-999', kernel_id='kern-new-1')
                return {'stdout': 'HANDOFF_COMFY_STOPPED:{"ok": true, "remaining_pids": [], "gpu_apps": [], "smi_rc": 0}\n', 'stderr': '', 'executionError': None}

            async def fail_if_unassign(*args, **kwargs):
                raise AssertionError('unassign must never be called during handoff')

            img_rt.execute = fake_img_execute
            img_rt._tun = fail_if_unassign
            img_rt._tun_call = fail_if_unassign

            llm_rt.validate_adopt_target(img_rt.handle, {'model_alias': 'custom-l4-alias'})
            handoff = await img_rt.detach_for_handoff(target_label='LLM')
            self.assertEqual(seen_states_before_execute, ['stopping'])
            self.assertEqual(img_rt.handle.get('state'), 'off')
            self.assertEqual(img_rt.handle.get('stop_trigger'), 'handoff')
            self.assertEqual(handoff['proxy_token'], 'tok-refreshed-999')
            self.assertEqual(handoff['kernel_id'], 'kern-new-1')
            self.assertEqual(handoff['handoff_balance'], 95.0)

            accepted = llm_rt.reserve_adopt(handoff, {'model_alias': 'custom-l4-alias'})
            self.assert_single_owner(img_rt, llm_rt, 'm-s-l4-1')
            self.assertEqual(accepted['state'], 'bootstrapping')
            self.assertEqual(accepted['gpu'], 'L4')
            self.assertEqual(llm_rt.handle['proxy_token'], 'tok-refreshed-999')
            self.assertEqual(llm_rt.handle['adopted_config']['gpu'], 'L4')
            self.assertEqual(llm_rt.handle['adopted_config']['model_alias'], 'custom-l4-alias')
            # Persisted LLM config must remain completely untouched (M07/M08).
            self.assertEqual(llm_rt._config['gpu'], 'G4')
            self.assertEqual(llm_rt._config['gpu_strategy'], 'fallback')
            # CU ledger starts from handoff balance (95.0), avoiding double counting.
            llm_sess = ledger.data['scopes']['llm']['active_session']
            self.assertEqual(llm_sess['start_balance'], 95.0)
            self.assertEqual(ledger.data['accounts']['default']['last_balance'], 95.0)

    async def test_llm_to_image_handoff_defaults_to_temporary_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, ledger, _ = self._build_pair(tmp)
            img_rt.settings = lambda: {}
            llm_rt.handle = _make_ready_handle('llm', gpu='L4', endpoint='m-s-llm-1')
            llm_rt._save()
            ledger.start_session('llm', account_id='default', gpu='L4', endpoint='m-s-llm-1', started_at=1000.0, start_balance=80.0)

            seen_states = []

            async def fake_llm_execute(code, timeout=120, **kwargs):
                seen_states.append(llm_rt.handle.get('state'))
                return {'stdout': 'HANDOFF_LLM_STOPPED:{"ok": true, "remaining_pids": [], "gpu_apps": [], "smi_rc": 0}\n', 'stderr': '', 'executionError': None}

            llm_rt.execute = fake_llm_execute
            img_rt.validate_adopt_target(llm_rt.handle, mode=None)
            handoff = await llm_rt.detach_for_handoff(target_label='绘画')
            self.assertEqual(seen_states, ['stopping'])
            self.assertEqual(llm_rt.handle.get('state'), 'off')

            handoff['mode'] = None
            accepted = img_rt.reserve_adopt(handoff, mode=None)
            self.assert_single_owner(img_rt, llm_rt, 'm-s-llm-1')
            self.assertEqual(accepted['mode'], 'temporary')
            self.assertEqual(accepted['state'], 'bootstrapping')

    async def test_target_validation_failure_leaves_source_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, _, _ = self._build_pair(tmp)
            img_rt.handle = _make_ready_handle('image', gpu='L4', endpoint='m-s-l4-keep')
            img_rt._save()

            execute_called = False

            async def should_not_run(*args, **kwargs):
                nonlocal execute_called
                execute_called = True
                return {'stdout': '', 'stderr': '', 'executionError': None}

            img_rt.execute = should_not_run
            with self.assertRaises((AdapterError, ValueError)):
                llm_rt.validate_adopt_target(img_rt.handle, {'engine': 'ninfer', 'preset_id': 'qwen4_35b_a3b_ninfer_g4'})
            self.assertFalse(execute_called)
            self.assertEqual(img_rt.handle.get('state'), 'ready')
            self.assert_single_owner(img_rt, llm_rt, 'm-s-l4-keep')

    async def test_b04_m04_vram_busy_or_smi_error_aborts_and_enters_error_never_fake_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, _, _ = self._build_pair(tmp)
            img_rt.handle = _make_ready_handle('image', gpu='L4', endpoint='m-s-busy-vram')
            img_rt._save()

            # Case 1: nvidia-smi reports non-zero returncode (M04) -> must fail and enter 'error' (B04).
            async def fake_smi_failed(code, timeout=120, **kwargs):
                return {'stdout': 'HANDOFF_COMFY_STOPPED:{"ok": false, "remaining_pids": [], "gpu_apps": [], "smi_rc": 1, "smi_err": "NVML error"}\n', 'stderr': '', 'executionError': None}

            img_rt.execute = fake_smi_failed
            with self.assertRaises(AdapterError):
                await img_rt.detach_for_handoff(target_label='LLM')
            self.assertEqual(img_rt.handle.get('state'), 'error')
            self.assertIsNone(img_rt.handle.get('ready_at'))
            self.assert_single_owner(img_rt, llm_rt, 'm-s-busy-vram')

    async def test_b03_cancel_during_detach_transitions_to_error_not_stuck_stopping(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, _, _ = self._build_pair(tmp)
            img_rt.handle = _make_ready_handle('image', gpu='L4', endpoint='m-s-cancel')
            img_rt._save()

            entered = asyncio.Event()

            async def hanging_execute(code, timeout=120, **kwargs):
                entered.set()
                await asyncio.sleep(60)

            img_rt.execute = hanging_execute
            task = asyncio.create_task(img_rt.detach_for_handoff(target_label='LLM'))
            await asyncio.wait_for(entered.wait(), timeout=5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

            # Must not remain stuck in 'stopping'; must retain endpoint in recoverable 'error' state.
            self.assertEqual(img_rt.handle.get('state'), 'error')
            self.assertIsNone(img_rt.handle.get('ready_at'))
            self.assert_single_owner(img_rt, llm_rt, 'm-s-cancel')

    async def test_b01_reserve_adopt_ledger_failure_prevents_dual_ownership(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, ledger, _ = self._build_pair(tmp)
            img_rt.handle = _make_ready_handle('image', gpu='L4', endpoint='m-s-b01')
            img_rt._save()
            ledger.start_session('image', account_id='default', gpu='L4', endpoint='m-s-b01', started_at=1000.0, start_balance=90.0)

            async def fake_img_stop(code, timeout=120, **kwargs):
                return {'stdout': 'HANDOFF_COMFY_STOPPED:{"ok": true, "remaining_pids": [], "gpu_apps": [], "smi_rc": 0}\n', 'stderr': '', 'executionError': None}

            img_rt.execute = fake_img_stop
            handoff = await img_rt.detach_for_handoff(target_label='LLM')

            # Inject failure inside target's cu_ledger.bind_endpoint AFTER target wrote handle/_save().
            orig_bind = ledger.bind_endpoint

            def fail_llm_bind(scope, *args, **kwargs):
                if scope == 'llm':
                    raise RuntimeError('disk full on ledger write')
                return orig_bind(scope, *args, **kwargs)

            with patch.object(ledger, 'bind_endpoint', side_effect=fail_llm_bind):
                with self.assertRaises(RuntimeError):
                    llm_rt.reserve_adopt(handoff, {})

            # Target MUST have rolled back its endpoint completely; only source holds endpoint after restore.
            self.assertIsNone(llm_rt.handle.get('endpoint'))
            self.assertEqual(llm_rt.handle.get('state'), 'off')
            img_rt.restore_from_handoff(handoff, '同卡移交失败，已保留原实例：disk full')
            self.assert_single_owner(img_rt, llm_rt, 'm-s-b01')
            self.assertEqual(img_rt.handle.get('state'), 'error')
            self.assertIsNone(img_rt.handle.get('ready_at'))
            self.assertIsNotNone(ledger.data['scopes']['image'].get('active_session'))

    async def test_b02_and_concurrency_route_guard_no_orphan_on_cache_reset_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, _, _ = self._build_pair(tmp)
            img_rt.handle = _make_ready_handle('image', gpu='L4', endpoint='m-s-lock-test')
            img_rt._save()

            entered_detach = asyncio.Event()
            release_detach = asyncio.Event()

            async def slow_execute(code, timeout=120, **kwargs):
                entered_detach.set()
                await release_detach.wait()
                return {'stdout': 'HANDOFF_COMFY_STOPPED:{"ok": true, "remaining_pids": [], "gpu_apps": [], "smi_rc": 0}\n', 'stderr': '', 'executionError': None}

            async def noop_bootstrap(handoff):
                return llm_rt._public()

            img_rt.execute = slow_execute
            llm_rt.adopt_bootstrap = noop_bootstrap

            db = Database(Path(tmp) / 'studio.db')
            db.save('settings', {'id': 'main', 'password_hash': main.password_hash('pw-test')})
            auth_obj = main.Auth(db)
            api_key = auth_obj.key('test-handoff')['key']
            headers = {'Authorization': f'Bearer {api_key}'}

            transport = httpx.ASGITransport(app=main.app)
            with patch.object(main, 'db', db), \
                 patch.object(main, 'auth', auth_obj), \
                 patch.object(main, 'runtime', img_rt), \
                 patch.object(main, 'llm_runtime', llm_rt), \
                 patch.object(main, '_get_llm_runtime', return_value=llm_rt), \
                 patch.object(main, '_has_active_gpu_work', return_value=False), \
                 patch.object(main, '_reset_gpu_model_states', side_effect=RuntimeError('db busy')), \
                 patch.object(main, '_invalidate_task_caches', return_value=None):
                async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
                    handoff_task = asyncio.create_task(
                        client.post('/api/llm/runtime/adopt-image', headers=headers, json={})
                    )
                    await asyncio.wait_for(entered_detach.wait(), timeout=5)

                    r_llm_start = await client.post('/api/llm/runtime/start', headers=headers, json={})
                    r_img_start = await client.post('/api/runtime/start', headers=headers, json={'gpu': 'L4'})
                    r_img_stop = await client.post('/api/runtime/stop', headers=headers)
                    self.assertEqual(r_llm_start.status_code, 409)
                    self.assertEqual(r_img_start.status_code, 409)
                    self.assertEqual(r_img_stop.status_code, 409)

                    release_detach.set()
                    r_handoff = await handoff_task
                    # Even when _reset_gpu_model_states raises, ownership must cleanly transfer to LLM (B02).
                    self.assertEqual(r_handoff.status_code, 202)
                    self.assertEqual(r_handoff.json()['endpoint'], 'm-s-lock-test')
                    self.assert_single_owner(img_rt, llm_rt, 'm-s-lock-test')

    async def test_stop_err_aborts_handoff_even_when_scans_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, _, _ = self._build_pair(tmp)
            img_rt.handle = _make_ready_handle('image', gpu='L4', endpoint='m-s-stoperr')
            img_rt._save()

            async def fake_stop_err(code, timeout=120, **kwargs):
                return {
                    'stdout': 'HANDOFF_COMFY_STOPPED:{"ok": false, "remaining_pids": [], "gpu_apps": [], "smi_rc": 0, "stop_err": "ComfyUI PID mismatch"}\n',
                    'stderr': '',
                    'executionError': None,
                }

            img_rt.execute = fake_stop_err
            with self.assertRaises(AdapterError) as ctx:
                await img_rt.detach_for_handoff(target_label='LLM')
            self.assertIn('ComfyUI PID mismatch', str(ctx.exception))
            self.assertEqual(img_rt.handle.get('state'), 'error')
            self.assertIsNone(img_rt.handle.get('ready_at'))
            self.assert_single_owner(img_rt, llm_rt, 'm-s-stoperr')

    async def test_bootstrap_event_callback_error_never_corrupts_ready_or_masks_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, _, _ = self._build_pair(tmp)

            def broken_emit(ev, payload=None):
                raise RuntimeError('sse listener crashed')

            llm_rt.emit = broken_emit
            handoff = _make_ready_handle('image', gpu='L4', endpoint='m-s-ev-ok')
            handoff['handoff_balance'] = 90.0
            llm_rt.reserve_adopt(handoff, {})

            async def fake_boot_ok(code, timeout=120, **kwargs):
                return {
                    'stdout': 'LLM_READY:{"engine": "llama_cpp", "gpu": "NVIDIA L4", "models": ["qwen3.8-27b-uncensored"], "memory": "1000, 24000"}\n',
                    'stderr': '',
                    'executionError': None,
                }

            llm_rt.execute = fake_boot_ok
            res = await llm_rt.adopt_bootstrap(handoff)
            self.assertEqual(res['state'], 'ready')
            self.assertIsNotNone(llm_rt.handle.get('ready_at'))

            # Also verify failure path preserves original AdapterError instead of masking with emit error.
            handoff2 = _make_ready_handle('image', gpu='L4', endpoint='m-s-ev-fail')
            handoff2['handoff_balance'] = 90.0
            llm_rt.handle = {'state': 'off'}
            llm_rt.reserve_adopt(handoff2, {})

            async def fake_boot_fail(code, timeout=120, **kwargs):
                return {'stdout': '', 'stderr': '', 'executionError': {'name': 'RuntimeError', 'value': 'oom'}}

            llm_rt.execute = fake_boot_fail
            with self.assertRaises(AdapterError) as ctx:
                await llm_rt.adopt_bootstrap(handoff2)
            self.assertIn('oom', str(ctx.exception))
            self.assertEqual(llm_rt.handle.get('state'), 'error')
            self.assertIsNone(llm_rt.handle.get('ready_at'))

    async def test_major3_cancel_during_quota_refresh_recovers_error_and_retains_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_rt, llm_rt, _, _ = self._build_pair(tmp)
            img_rt.handle = _make_ready_handle('image', gpu='L4', endpoint='m-s-cancel-quota')
            img_rt._save()

            async def fake_stop_ok(code, timeout=120, **kwargs):
                return {'stdout': 'HANDOFF_COMFY_STOPPED:{"ok": true, "remaining_pids": [], "gpu_apps": [], "smi_rc": 0}\n', 'stderr': '', 'executionError': None}

            entered_quota = asyncio.Event()

            async def hanging_quota(force=False):
                entered_quota.set()
                await asyncio.sleep(60)

            img_rt.execute = fake_stop_ok
            img_rt.quota = hanging_quota

            task = asyncio.create_task(img_rt.detach_for_handoff(target_label='LLM'))
            await asyncio.wait_for(entered_quota.wait(), timeout=5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

            self.assertEqual(img_rt.handle.get('state'), 'error')
            self.assertIsNone(img_rt.handle.get('ready_at'))
            self.assert_single_owner(img_rt, llm_rt, 'm-s-cancel-quota')


if __name__ == '__main__':
    unittest.main()
