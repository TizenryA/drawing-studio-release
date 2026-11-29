"""Offline unit tests for native Colab auto-queue capacity retry, GPU fallback, and assignment reconciliation."""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

if 'DRAWING_DATA' not in os.environ:
    os.environ['DRAWING_DATA'] = tempfile.mkdtemp(prefix='drawing-test-cap-')

from . import main
from .auth import Auth, digest
from .database import Database
from .drive import Drive
from .oauth_flow import OAuthFlowManager
from .runtime import Runtime, TunnelRequestError, normalize_start_policy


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


class CapacityRetryTests(unittest.IsolatedAsyncioTestCase):
    def _make_runtime(self, root: Path, *, eligible_gpus=None):
        cred = _write_colab_cred(root)
        events = []
        rt = Runtime(lambda: {'colab_credentials_file': str(cred), 'mode': 'temporary'}, lambda ev, payload: events.append((ev, dict(payload))))
        rt.path = root / 'runtime.json'
        rt._min_retry_interval = 0.0
        rt._jitter_fn = lambda a, b: 0.0
        sleeps = []

        async def fast_sleep(sec):
            sleeps.append(sec)
            await asyncio.sleep(0)

        rt._sleep = fast_sleep
        eligible = eligible_gpus if eligible_gpus is not None else ['G4', 'H100', 'A100', 'L4', 'T4']
        return rt, events, sleeps, eligible

    def _wire_success_exec(self, rt: Runtime, gpu_name: str = 'NVIDIA L4'):
        async def fake_execute(code, timeout=120, *, activity=True, interrupt_on_timeout=True):
            if 'DRAWING_READY:' in code:
                return {'stdout': 'DRAWING_READY:' + json.dumps({'comfy': True, 'gpu': gpu_name}) + '\n', 'executionError': None}
            return {'stdout': 'OK\n', 'executionError': None}

        rt.execute = fake_execute

    async def test_1_single_gpu_pins_same_card_across_capacity_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, events, sleeps, eligible = self._make_runtime(Path(tmp))
            self._wire_success_exec(rt, 'NVIDIA G4')
            attempted = []
            live = []
            outcomes = [
                TunnelRequestError('no gpus', status_code=503, kind='capacity'),
                {'outcome': 'OUTCOME_QUOTA_DENIED_REQUESTED_VARIANTS'},
                'ok',
            ]

            async def fake_tun(method, path, params=None, headers=None):
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 100.0, 'consumptionRateHourly': 5.0, 'assignmentsCount': 0, 'eligibleGpus': eligible}
                if path == '/tun/m/assignments':
                    return list(live)
                if path == '/tun/m/assign':
                    if method == 'GET':
                        attempted.append((params or {}).get('accelerator'))
                        return {'token': f'tok-{len(attempted)}'}
                    nxt = outcomes.pop(0)
                    if isinstance(nxt, Exception):
                        raise nxt
                    if nxt != 'ok':
                        return nxt
                    row = {
                        'endpoint': 'ep-g4-ok',
                        'runtimeProxyInfo': {'url': 'https://proxy.example', 'token': 'ptok', 'tokenExpiresInSeconds': 3600},
                    }
                    live.append(row)
                    return row
                raise AssertionError(f'Unexpected {method} {path}')

            rt._tun = fake_tun
            res = await rt.start(
                gpu='G4',
                mode='temporary',
                gpu_strategy='single',
                auto_retry=True,
                max_retries=5,
                retry_interval=2.0,
            )
            self.assertEqual(res['state'], 'ready')
            self.assertEqual(res['endpoint'], 'ep-g4-ok')
            self.assertEqual(attempted, ['G4', 'G4', 'G4'])
            self.assertEqual(len(sleeps), 2)
            self.assertTrue(any(isinstance(p, dict) and p.get('state') == 'waiting_for_capacity' for _, p in events))

    async def test_2_fallback_rotates_and_filters_by_min_vram(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, _, _, eligible = self._make_runtime(Path(tmp))
            self._wire_success_exec(rt, 'NVIDIA A100')
            attempted = []
            live = []

            async def fake_tun(method, path, params=None, headers=None):
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 50.0, 'consumptionRateHourly': 4.0, 'assignmentsCount': 0, 'eligibleGpus': eligible}
                if path == '/tun/m/assignments':
                    return list(live)
                if path == '/tun/m/assign':
                    if method == 'GET':
                        acc = (params or {}).get('accelerator')
                        attempted.append(acc)
                        return {'token': f'tok-{len(attempted)}'}
                    if len(attempted) < 3:
                        raise TunnelRequestError('busy', status_code=503, kind='capacity')
                    row = {
                        'endpoint': 'ep-a100-ok',
                        'runtimeProxyInfo': {'url': 'https://proxy.example', 'token': 'ptok', 'tokenExpiresInSeconds': 3600},
                    }
                    live.append(row)
                    return row
                raise AssertionError(f'Unexpected {method} {path}')

            rt._tun = fake_tun
            res = await rt.start(
                gpu='G4',
                mode='temporary',
                gpu_strategy='fallback',
                fallback_gpus=['G4', 'A100', 'L4', 'T4'],
                min_vram_gb=40,
                auto_retry=True,
                max_retries=5,
                retry_interval=1.0,
            )
            self.assertEqual(res['state'], 'ready')
            # L4 (24GB) and T4 (16GB) filtered out; G4 (96GB) -> A100 (40GB) -> G4 (96GB)
            self.assertEqual(attempted, ['G4', 'A100', 'G4'])
            self.assertEqual(res['candidate_gpus'], ['G4', 'A100'])

    async def test_3_post_timeout_reconciles_and_adopts_remote_instance_without_double_alloc(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, _, sleeps, eligible = self._make_runtime(Path(tmp))
            self._wire_success_exec(rt, 'NVIDIA G4')
            assign_posts = 0
            live = []

            async def fake_tun(method, path, params=None, headers=None):
                nonlocal assign_posts
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 80.0, 'consumptionRateHourly': 4.0, 'assignmentsCount': 0, 'eligibleGpus': eligible}
                if path == '/tun/m/assignments':
                    return list(live)
                if path == '/tun/m/assign':
                    if method == 'GET':
                        return {'token': 'tok-1'}
                    assign_posts += 1
                    # Simulate Colab actually creating the instance before the HTTP client timed out
                    live.append({
                        'endpoint': 'ep-orphan-adopted',
                        'runtimeProxyInfo': {'url': 'https://proxy.adopted', 'token': 'ptok-adopted', 'tokenExpiresInSeconds': 3600},
                    })
                    raise TunnelRequestError('network timeout', kind='network')
                raise AssertionError(f'Unexpected {method} {path}')

            rt._tun = fake_tun
            res = await rt.start(gpu='G4', auto_retry=True, max_retries=5, retry_interval=5.0)
            self.assertEqual(res['state'], 'ready')
            self.assertEqual(res['endpoint'], 'ep-orphan-adopted')
            self.assertEqual(assign_posts, 1)
            self.assertEqual(sleeps, [])

    async def test_4_reconcile_failure_after_post_stays_allocation_unknown_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, _, sleeps, eligible = self._make_runtime(Path(tmp))
            assign_posts = 0
            assignments_calls = 0

            async def fake_tun(method, path, params=None, headers=None):
                nonlocal assign_posts, assignments_calls
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 80.0, 'consumptionRateHourly': 4.0, 'assignmentsCount': 0, 'eligibleGpus': eligible}
                if path == '/tun/m/assignments':
                    assignments_calls += 1
                    if assignments_calls == 1:
                        return []
                    raise TunnelRequestError('assignments unreachable', kind='network')
                if path == '/tun/m/assign':
                    if method == 'GET':
                        return {'token': 'tok-1'}
                    assign_posts += 1
                    raise TunnelRequestError('timeout', kind='network')
                raise AssertionError(f'Unexpected {method} {path}')

            rt._tun = fake_tun
            with self.assertRaises(TunnelRequestError):
                await rt.start(gpu='G4', auto_retry=True, max_retries=5, retry_interval=5.0)
            self.assertEqual(assign_posts, 1)
            self.assertEqual(sleeps, [])
            self.assertEqual(rt.handle['state'], 'allocation_unknown')

    async def test_5_hard_errors_abort_immediately_without_retrying(self):
        for status, err_payload in (
            (403, 'forbidden'),
            (429, 'too many requests'),
            (200, {'outcome': 'OUTCOME_DENYLISTED'}),
            (200, {'outcome': 'OUTCOME_QUOTA_EXCEEDED_USAGE_TIME'}),
        ):
            with self.subTest(status=status, err_payload=err_payload), tempfile.TemporaryDirectory() as tmp:
                rt, _, sleeps, eligible = self._make_runtime(Path(tmp))
                post_count = 0

                async def fake_tun(method, path, params=None, headers=None):
                    nonlocal post_count
                    if path == '/tun/m/ccu-info':
                        return {'currentBalance': 10.0, 'consumptionRateHourly': 2.0, 'assignmentsCount': 0, 'eligibleGpus': eligible}
                    if path == '/tun/m/assignments':
                        return []
                    if path == '/tun/m/assign':
                        if method == 'GET':
                            return {'token': 'tok-1'}
                        post_count += 1
                        if status != 200:
                            from .runtime import _classify_http_error
                            raise _classify_http_error(status, str(err_payload))
                        return err_payload
                    raise AssertionError(f'Unexpected {method} {path}')

                rt._tun = fake_tun
                with self.assertRaises(TunnelRequestError):
                    await rt.start(gpu='G4', auto_retry=True, max_retries=5, retry_interval=5.0)
                self.assertEqual(post_count, 1)
                self.assertEqual(sleeps, [])
                self.assertEqual(rt.handle['state'], 'error')

    async def test_6_cancel_during_waiting_for_capacity_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, _, _, eligible = self._make_runtime(Path(tmp))
            waiting_entered = asyncio.Event()

            async def slow_sleep(sec):
                waiting_entered.set()
                await asyncio.sleep(60)

            rt._sleep = slow_sleep

            async def fake_tun(method, path, params=None, headers=None):
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 50.0, 'consumptionRateHourly': 4.0, 'assignmentsCount': 0, 'eligibleGpus': eligible}
                if path == '/tun/m/assignments':
                    return []
                if path == '/tun/m/assign':
                    if method == 'GET':
                        return {'token': 'tok-1'}
                    raise TunnelRequestError('busy', status_code=503, kind='capacity')
                raise AssertionError(f'Unexpected {method} {path}')

            rt._tun = fake_tun
            task = asyncio.create_task(rt.start(gpu='G4', auto_retry=True, max_retries=10, retry_interval=30.0))
            await asyncio.wait_for(waiting_entered.wait(), timeout=2.0)
            self.assertEqual(rt.handle['state'], 'waiting_for_capacity')
            stopped = await rt.stop(reason='用户停止抢卡', trigger='manual')
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(stopped['state'], 'off')
            self.assertEqual(stopped['stop_reason'], '用户停止抢卡')
            self.assertTrue(len(stopped['logs']) >= 2)

    async def test_7_exhausted_retries_and_disabled_default_enter_clean_error(self):
        # Default auto_retry disabled -> single attempt, enters 'error' (not allocation_unknown)
        with tempfile.TemporaryDirectory() as tmp:
            rt, _, sleeps, eligible = self._make_runtime(Path(tmp))
            posts = 0

            async def fake_tun(method, path, params=None, headers=None):
                nonlocal posts
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 50.0, 'consumptionRateHourly': 4.0, 'assignmentsCount': 0, 'eligibleGpus': eligible}
                if path == '/tun/m/assignments':
                    return []
                if path == '/tun/m/assign':
                    if method == 'GET':
                        return {'token': 'tok-1'}
                    posts += 1
                    raise TunnelRequestError('no runtimes', status_code=503, kind='capacity')
                raise AssertionError(f'Unexpected {method} {path}')

            rt._tun = fake_tun
            with self.assertRaises(TunnelRequestError):
                await rt.start(gpu='G4')
            self.assertEqual(posts, 1)
            self.assertEqual(sleeps, [])
            self.assertEqual(rt.handle['state'], 'error')

        # Retries exhausted -> max_retries + 1 attempts, enters clean 'error'
        with tempfile.TemporaryDirectory() as tmp:
            rt, _, sleeps, eligible = self._make_runtime(Path(tmp))
            posts = 0

            async def fake_tun2(method, path, params=None, headers=None):
                nonlocal posts
                if path == '/tun/m/ccu-info':
                    return {'currentBalance': 50.0, 'consumptionRateHourly': 4.0, 'assignmentsCount': 0, 'eligibleGpus': eligible}
                if path == '/tun/m/assignments':
                    return []
                if path == '/tun/m/assign':
                    if method == 'GET':
                        return {'token': 'tok-1'}
                    posts += 1
                    raise TunnelRequestError('no runtimes', status_code=503, kind='capacity')
                raise AssertionError(f'Unexpected {method} {path}')

            rt._tun = fake_tun2
            with self.assertRaises(TunnelRequestError):
                await rt.start(gpu='G4', auto_retry=True, max_retries=2, retry_interval=1.0)
            self.assertEqual(posts, 3)
            self.assertEqual(len(sleeps), 2)
            self.assertEqual(rt.handle['state'], 'error')

    async def test_8_idle_watchdog_ignores_waiting_and_account_switch_blocks_while_waiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = Database(root / 'studio.sqlite3')
            db.save('settings', {'id': 'main', 'password_hash': 'x:y', 'active_colab_account': 'default'})
            rt, _, _, _ = self._make_runtime(root)
            rt.handle = {'state': 'waiting_for_capacity', 'gpu': 'G4', 'colab_account': 'default', 'mode': 'temporary', 'started_at': 100.0}
            rt._status_checked = 1e18
            rt._quota_checked = 1e18
            dr = Drive(lambda: db.get('settings', 'main') or {})
            mgr = OAuthFlowManager(rt, dr)

            old_db, old_rt, old_dr, old_mgr, old_auth = main.db, main.runtime, main.drive, main.oauth_flows, main.auth
            main.db, main.runtime, main.drive, main.oauth_flows = db, rt, dr, mgr
            main.auth = Auth(db)
            token_val = 'tok-wait-check'
            main.auth.sessions[digest(token_val)] = time.time() + 3600
            try:
                stopped = await main.idle_watchdog_tick(now=999999.0)
                self.assertFalse(stopped)
                self.assertEqual(rt.handle['state'], 'waiting_for_capacity')

                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://draw.example.com') as client:
                    r = await client.post(
                        '/api/oauth/colab/active',
                        json={'account_id': 'account2'},
                        cookies={'drawing_session': token_val},
                    )
                self.assertEqual(r.status_code, 409)
            finally:
                main.db, main.runtime, main.drive, main.oauth_flows, main.auth = old_db, old_rt, old_dr, old_mgr, old_auth

    def test_9_normalize_start_policy_clamps_and_env_defaults(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('DRAWING_CAPACITY_MAX_RETRIES', None)
            os.environ.pop('DRAWING_CAPACITY_RETRY_INTERVAL', None)
            p_default = normalize_start_policy('G4')
            self.assertFalse(p_default['auto_retry'])
            self.assertEqual(p_default['retry_max'], 0)
            self.assertEqual(p_default['retry_interval'], 30.0)
            self.assertEqual(p_default['candidate_gpus'], ['G4'])

            p_auto = normalize_start_policy('A100', gpu_strategy='fallback', auto_retry=True, retry_interval=3.0)
            self.assertTrue(p_auto['auto_retry'])
            self.assertEqual(p_auto['retry_max'], 20)
            self.assertEqual(p_auto['retry_interval'], 15.0)
            self.assertEqual(p_auto['candidate_gpus'][0], 'A100')
            self.assertIn('G4', p_auto['candidate_gpus'])

            # Explicit auto_retry=False overrides residual max_retries from UI state
            p_off = normalize_start_policy('G4', auto_retry=False, max_retries=20)
            self.assertFalse(p_off['auto_retry'])
            self.assertEqual(p_off['retry_max'], 0)


if __name__ == '__main__':
    unittest.main()
