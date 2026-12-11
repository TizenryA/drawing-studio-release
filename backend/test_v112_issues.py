import asyncio
import base64
import hashlib
import importlib
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from backend import llm_runtime as llm_mod
from backend import main
from backend.auth import LOGIN_RATE_LIMIT_MAX_FAILURES, Auth, digest, password_hash, password_hash_async
from backend.cu_accounting import CuLedger
from backend.database import Database
from backend.drive import Drive
from backend.llm_runtime import (
    HTTP_PROXY_CODE,
    LlmRuntime,
    STREAM_PROXY_CODE,
    _StreamBody,
    _encode_proxy_payload,
    _pack,
    _unpack,
)
from backend.runtime import AdapterError


REPO_ROOT = Path(__file__).resolve().parent.parent


class _DummyDb:
    def __init__(self):
        self.tables = {'models': {}, 'model_download_jobs': {}, 'settings': {'main': {'id': 'main'}}}

    def get(self, table, key):
        return dict(self.tables.get(table, {}).get(key, {})) or None

    def save(self, table, row):
        tbl = self.tables.setdefault(table, {})
        key = row.get('id')
        cur = dict(tbl.get(key, {}))
        cur.update(row)
        tbl[key] = cur
        return cur

    def list(self, table):
        return [dict(v) for v in self.tables.get(table, {}).values()]

    def delete(self, table, key):
        return self.tables.get(table, {}).pop(key, None) is not None


class _FakeKernelWs:
    """Simulated Jupyter /channels WS handling execute_request frames."""

    def __init__(self, handler, *, fail_on_send=False):
        self._handler = handler
        self._fail_on_send = fail_on_send
        self._queue: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.close_code = None

    async def send(self, raw_bytes):
        if self._fail_on_send:
            raise OSError('broken pipe before send')
        msg = _unpack(raw_bytes)
        msgid = msg['header']['msg_id']
        code = (msg.get('content') or {}).get('code', '')
        frames = await self._handler(msgid, code)
        for frame in frames:
            await self._queue.put(frame)

    def __aiter__(self):
        return self

    async def __anext__(self):
        frame = await self._queue.get()
        if frame is None:
            self.closed = True
            self.close_code = 1000
            raise StopAsyncIteration
        return _pack(frame)

    async def close(self):
        self.closed = True
        self.close_code = 1000
        await self._queue.put(None)


def _make_fake_http_client(rt):
    class _FakeHttpClient:
        is_closed = False

        async def post(self, url, **kw):
            if url.endswith('/api/kernels'):
                return httpx.Response(201, json={'id': 'kid-1'})
            return httpx.Response(200)

        async def get(self, url, **kw):
            return httpx.Response(200, json={'id': 'kid-1'})

        async def delete(self, url, **kw):
            return httpx.Response(200)

        async def aclose(self):
            pass

    rt._proxy_http_client = _FakeHttpClient()
    rt._proxy_http_loop = asyncio.get_running_loop()


class Issue17FixesTests(unittest.TestCase):
    def test_windows_missing_wnohang_reaps_zombie_cleanly(self):
        boot = importlib.import_module('colab.bootstrap')
        llm_boot = importlib.import_module('colab.llm_bootstrap')
        real_open = open

        class _FakeProcFile:
            def __init__(self, body):
                self._lines = body.splitlines(keepends=True)

            def __enter__(self):
                return iter(self._lines)

            def __exit__(self, *a):
                return False

        def make_open(status_body):
            def _open(path, *a, **kw):
                if str(path) == '/proc/9001/status':
                    return _FakeProcFile(status_body)
                return real_open(path, *a, **kw)

            return _open

        for mod in (boot, llm_boot):
            wait_calls = []

            class _WinOs:
                def __init__(self, real_mod):
                    self._real = real_mod

                def kill(self, pid, sig):
                    return None

                def waitpid(self, pid, flags):
                    wait_calls.append((pid, flags))
                    return (pid, 0)

            win_os = _WinOs(os)
            self.assertFalse(hasattr(win_os, 'WNOHANG'))
            with (
                patch.object(mod, 'os', win_os),
                patch('builtins.open', make_open('Name:\tpython3\nState:\tZ (zombie)\n')),
            ):
                self.assertFalse(mod._alive(9001))
            self.assertEqual(wait_calls, [(9001, 1)])

    def test_cu_ledger_start_session_ignores_unbound_peer_and_handles_non_numeric_balance(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = CuLedger(Path(tmp) / 'cu_ledger.json')
            # Pre-seed an unbound pending session on llm (no endpoint) sharing default account
            ledger.start_session('llm', account_id='acc1', gpu='L4', start_balance=50.0, started_at=100.0)
            self.assertIsNone(ledger.data['scopes']['llm']['active_session']['endpoint'])

            # Starting image session on same account must NOT treat unbound llm session as active peer
            ledger.start_session('image', account_id='acc1', gpu='G4', start_balance=42.5, started_at=110.0)
            self.assertEqual(ledger.data['accounts']['acc1']['last_balance'], 42.5)

            # Non-numeric start_balance falls back safely via _finite without ValueError
            ledger.start_session('image', account_id='acc1', gpu='G4', endpoint='ep-img', start_balance='not-a-number', started_at=120.0)
            self.assertIsNone(ledger.data['accounts']['acc1']['last_balance'])

            # Bind endpoint on image, then verify bound peer prevents clobbering last_balance
            ledger.data['accounts']['acc1']['last_balance'] = 41.0
            ledger.start_session('llm', account_id='acc1', gpu='L4', endpoint='ep-llm', start_balance=39.0, started_at=130.0)
            self.assertEqual(ledger.data['accounts']['acc1']['last_balance'], 41.0)


class Issue18OpenAiCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_responses_models_metadata_and_payload_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = main.Database(root / 'studio.sqlite3')
            db.save('settings', {'id': 'main', 'password_hash': password_hash('pw-test')})
            auth_obj = Auth(db)
            api_key = auth_obj.key('issue18')['key']
            ledger = CuLedger(root / 'cu_ledger.json')
            llm_rt = LlmRuntime(lambda: db.get('settings', 'main'), cu_ledger=ledger, scope='llm', data_dir=root)
            llm_rt.update_config({
                'preset_id': 'qwen4-35b-a3b-l4-ninfer',
                'engine': 'ninfer',
                'model_alias': 'qwen4-35b-a3b-uncensored',
                'enable_thinking': True,
                'enable_vision': True,
                'ctx_size': 262144,
            })
            llm_rt.handle = {
                'state': 'ready',
                'engine': 'ninfer',
                'endpoint': 'ep-llm',
                'model_alias': 'qwen4-35b-a3b-uncensored',
                'loaded_models': ['qwen4-35b-a3b-uncensored'],
            }
            llm_rt._status_checked = 1e12

            captured_calls = []

            async def fake_proxy_http(method, path, *, payload=None, query=None, headers=None, timeout=300.0):
                captured_calls.append((method, path, payload))
                if path == '/v1/models':
                    return 200, {'content-type': 'application/json'}, json.dumps({
                        'object': 'list',
                        'data': [{'id': 'qwen4-35b-a3b-uncensored', 'object': 'model', 'owned_by': 'ninfer'}],
                    }).encode()
                return 200, {'content-type': 'application/json'}, json.dumps({'id': 'resp_1', 'status': 'completed'}).encode()

            async def fake_open_stream(method, path, *, payload=None, headers=None, timeout=600.0):
                captured_calls.append(('STREAM:' + method, path, payload))

                async def _gen():
                    yield b'event: response.completed\ndata: {"type":"response.completed"}\n\n'

                return 200, 'text/event-stream', _gen()

            llm_rt.proxy_http = fake_proxy_http
            llm_rt.open_stream = fake_open_stream

            with (
                patch.object(main, 'db', db),
                patch.object(main, 'auth', auth_obj),
                patch.object(main, 'llm_runtime', llm_rt),
                patch.object(main, 'cu_ledger', ledger),
                patch.object(main, 'oauth_flows', None),
            ):
                headers = {'Authorization': f'Bearer {api_key}'}
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
                    # 1) /v1/models & /api/llm/v1/models/{id} metadata enrichment + 404 model_not_found
                    r_models = await client.get('/v1/models', headers=headers)
                    self.assertEqual(r_models.status_code, 200)
                    item = next(m for m in r_models.json()['data'] if m['id'] == 'qwen4-35b-a3b-uncensored')
                    self.assertTrue(item['capabilities']['vision'])
                    self.assertTrue(item['capabilities']['reasoning'])
                    self.assertEqual(item['supported_reasoning_efforts'], ['off', 'low', 'high'])
                    self.assertIn('reasoning', item['supported_parameters'])
                    self.assertEqual(item['defaults']['ctx_size'], 262144)

                    r_detail = await client.get('/api/llm/v1/models/qwen4-35b-a3b-uncensored', headers=headers)
                    self.assertEqual(r_detail.status_code, 200)
                    self.assertEqual(r_detail.json()['id'], 'qwen4-35b-a3b-uncensored')

                    r_miss = await client.get('/v1/models/missing-model-xyz', headers=headers)
                    self.assertEqual(r_miss.status_code, 404)
                    self.assertEqual(r_miss.json()['error']['code'], 'model_not_found')

                    # 2) /v1/responses sanitization on ninfer: single-model rewrite, Qwen4 medium->high, strip summary + placeholder
                    captured_calls.clear()
                    r_resp = await client.post('/v1/responses', headers=headers, json={
                        'model': 'gpt-5-placeholder',
                        'reasoning': {'effort': 'medium', 'summary': 'auto'},
                        'input': [
                            {'type': 'reasoning', 'summary': [{'type': 'summary_text', 'text': 'Reasoning summary is not supported.'}]},
                            {'type': 'reasoning', 'content': 'valid thought step'},
                            {'role': 'user', 'content': 'hello'},
                        ],
                    })
                    self.assertEqual(r_resp.status_code, 200)
                    _, fwd_path, fwd_body = captured_calls[-1]
                    self.assertEqual(fwd_path, '/v1/responses')
                    self.assertEqual(fwd_body['model'], 'qwen4-35b-a3b-uncensored')
                    self.assertEqual(fwd_body['reasoning'], {'effort': 'high'})
                    self.assertNotIn('summary', fwd_body['reasoning'])
                    self.assertEqual(len(fwd_body['input']), 2)
                    self.assertEqual(fwd_body['input'][0]['content'], [{'type': 'reasoning_text', 'text': 'valid thought step'}])
                    self.assertEqual(fwd_body['input'][0]['summary'], [])

                    # 3) /api/llm/v1/responses/input_tokens + streaming responses
                    r_tok = await client.post('/api/llm/v1/responses/input_tokens', headers=headers, json={'model': '', 'input': []})
                    self.assertEqual(r_tok.status_code, 200)
                    self.assertEqual(captured_calls[-1][1], '/v1/responses/input_tokens')
                    self.assertEqual(captured_calls[-1][2]['model'], 'qwen4-35b-a3b-uncensored')

                    r_stream = await client.post('/api/llm/v1/responses', headers=headers, json={'model': 'x', 'input': 'hi', 'stream': True})
                    self.assertEqual(r_stream.status_code, 200)
                    self.assertIn('response.completed', r_stream.text)

                    # 4) enable_thinking=False forces non-off reasoning_effort to 'off'
                    llm_rt.update_config({'preset_id': 'essay-humanizer-v2-4b-grpo-q8', 'engine': 'llama_cpp', 'enable_thinking': False})
                    r_m2 = await client.get('/api/llm/v1/models', headers=headers)
                    m2 = r_m2.json()['data'][0]
                    self.assertEqual(m2['supported_reasoning_efforts'], ['off'])
                    await client.post('/v1/chat/completions', headers=headers, json={'model': '', 'reasoning_effort': 'high', 'messages': []})
                    self.assertEqual(captured_calls[-1][2]['reasoning_effort'], 'off')


class Issue19TransportHardeningTests(unittest.IsolatedAsyncioTestCase):
    def test_encode_payload_zlib_and_remote_template_exec(self):
        small_spec = {'method': 'GET', 'path': '/v1/models', 'params': None, 'json': None, 'headers': {}, 'timeout': 20.0}
        raw_small, z_small = _encode_proxy_payload(small_spec)
        self.assertFalse(z_small)
        self.assertIn(b'/v1/models', raw_small)

        big_spec = {
            'method': 'POST',
            'path': '/v1/chat/completions',
            'params': None,
            'json': {'messages': [{'role': 'user', 'content': 'A' * 16000}]},
            'headers': {},
            'timeout': 60.0,
        }
        raw_big, z_big = _encode_proxy_payload(big_spec)
        self.assertTrue(z_big)
        self.assertLess(len(raw_big), 2000)

        # Verify remote HTTP_PROXY_CODE reads staged file, decompresses zlib, and unlinks temp file in finally
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / 'staged.bin'
            stage.write_bytes(raw_big)

            seen_req = {}

            class _FakeResp:
                status_code = 200
                headers = {'content-type': 'application/json'}
                content = b'{"ok":true}'

            fake_requests = types.SimpleNamespace(
                request=lambda *a, **kw: (seen_req.update({'args': a, 'kw': kw}) or _FakeResp())
            )
            ns = {'PAYLOAD': None, 'PAYLOAD_ZLIB': True, 'PAYLOAD_PATH': str(stage)}
            with patch.dict(sys.modules, {'requests': fake_requests}):
                exec(compile(HTTP_PROXY_CODE, '<http_proxy>', 'exec'), ns)
            self.assertFalse(stage.exists())
            self.assertEqual(seen_req['kw']['json']['messages'][0]['content'], 'A' * 16000)

    async def test_chunked_staging_cleanup_sse_keepalive_and_streambody_aclose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rt = LlmRuntime(lambda: {}, scope='llm', data_dir=root)
            rt.handle = {
                'state': 'ready', 'engine': 'ninfer', 'endpoint': 'ep-1',
                'proxy_url': 'https://proxy', 'proxy_token': 'ptok', 'proxy_expires_at': 9999999999,
            }
            _make_fake_http_client(rt)

            # 1) Chunked remote staging (> threshold) + unlink check + pre-send error cleanup
            recorded_codes = []

            async def fake_cell_handler(msgid, code):
                recorded_codes.append(code)
                if 'LLM_HTTP:' in code:
                    resp_json = json.dumps({'status': 200, 'headers': {}, 'body': base64.b64encode(b'{"staged":1}').decode('ascii')})
                    return [
                        {'parent_header': {'msg_id': msgid}, 'header': {'msg_type': 'stream'}, 'content': {'name': 'stdout', 'text': f'LLM_HTTP:{resp_json}\n'}},
                        {'parent_header': {'msg_id': msgid}, 'header': {'msg_type': 'execute_reply'}, 'content': {'status': 'ok'}},
                        {'parent_header': {'msg_id': msgid}, 'header': {'msg_type': 'status'}, 'content': {'execution_state': 'idle'}},
                    ]
                return [
                    {'parent_header': {'msg_id': msgid}, 'header': {'msg_type': 'execute_reply'}, 'content': {'status': 'ok'}},
                    {'parent_header': {'msg_id': msgid}, 'header': {'msg_type': 'status'}, 'content': {'execution_state': 'idle'}},
                ]

            ws_stage = _FakeKernelWs(fake_cell_handler)

            class _CM:
                def __init__(self, ws_obj):
                    self._ws = ws_obj

                async def __aenter__(self):
                    return self._ws

                async def __aexit__(self, *a):
                    return False

            with (
                patch.object(llm_mod, 'REMOTE_PAYLOAD_THRESHOLD_BYTES', 80),
                patch.object(llm_mod, 'REMOTE_PAYLOAD_CHUNK_BYTES', 40),
                patch('backend.llm_runtime.connect', lambda *a, **k: _CM(ws_stage)),
            ):
                status, _, body = await rt.proxy_http('POST', '/v1/chat/completions', payload={'text': 'B' * 300})
            self.assertEqual((status, body), (200, b'{"staged":1}'))
            # Multiple stage cells ('wb' + 'ab') before main PAYLOAD_PATH execution cell
            stage_cells = [c for c in recorded_codes if '/tmp/ds_llm_payload_' in c and 'PAYLOAD_PATH' not in c]
            main_cells = [c for c in recorded_codes if 'PAYLOAD_PATH = ' in c and 'PAYLOAD = None' in c]
            self.assertGreaterEqual(len(stage_cells), 2)
            self.assertIn("'wb'", stage_cells[0])
            self.assertIn("'ab'", stage_cells[1])
            self.assertEqual(len(main_cells), 1)

            # Staging failure cleans up temporary remote file
            cleaned = []
            rt._proxy_idle.clear()
            call_count = 0

            async def failing_run_cell(slot, url, token, code, *, timeout):
                nonlocal call_count
                call_count += 1
                if '_os.unlink(' in code:
                    cleaned.append(code)
                    return {'stdout': '', 'stderr': '', 'executionError': None}
                if call_count == 1:
                    return {'stdout': '', 'stderr': '', 'executionError': None}
                return {'stdout': '', 'stderr': '', 'executionError': {'name': 'OSError', 'value': 'disk full'}}

            with (
                patch.object(llm_mod, 'REMOTE_PAYLOAD_THRESHOLD_BYTES', 80),
                patch.object(llm_mod, 'REMOTE_PAYLOAD_CHUNK_BYTES', 40),
                patch.object(rt, '_run_proxy_cell_slot', side_effect=failing_run_cell),
                patch.object(rt, '_acquire_proxy_slot', return_value={'kid': 'k1', 'ws': None, 'ws_cm': None}),
                patch.object(rt, '_release_proxy_slot', return_value=None),
            ):
                with self.assertRaises(AdapterError):
                    await rt._prepare_proxy_code({'kid': 'k1'}, 'https://proxy', 'ptok', b'X' * 120, False, HTTP_PROXY_CODE)
            self.assertEqual(len(cleaned), 1)
            self.assertIn('_os.unlink(', cleaned[0])

            # 2) Bounded queue + SSE keep-alive heartbeat + early aclose() cancellation before __anext__()
            async def slow_stream_handler(msgid, code):
                # Emit head immediately, delay data slightly so keep-alive fires first
                asyncio.create_task(_emit_later(msgid))
                return [
                    {'parent_header': {'msg_id': msgid}, 'header': {'msg_type': 'stream'}, 'content': {'name': 'stdout', 'text': 'LLM_HEAD:{"status": 200, "content_type": "text/event-stream"}\n'}},
                ]

            ws_slow = _FakeKernelWs(slow_stream_handler)

            async def _emit_later(msgid):
                await asyncio.sleep(0.14)
                chunk_b64 = base64.b64encode(b'data: ok\n\n').decode('ascii')
                await ws_slow._queue.put({
                    'parent_header': {'msg_id': msgid},
                    'header': {'msg_type': 'stream'},
                    'content': {'name': 'stdout', 'text': f'LLM_DATA:{chunk_b64}\nLLM_END\n'},
                })
                await ws_slow._queue.put({'parent_header': {'msg_id': msgid}, 'header': {'msg_type': 'execute_reply'}, 'content': {'status': 'ok'}})
                await ws_slow._queue.put({'parent_header': {'msg_id': msgid}, 'header': {'msg_type': 'status'}, 'content': {'execution_state': 'idle'}})

            rt._proxy_idle.clear()
            with (
                patch.object(llm_mod, 'SSE_KEEPALIVE_INTERVAL', 0.04),
                patch('backend.llm_runtime.connect', lambda *a, **k: _CM(ws_slow)),
            ):
                sc, _, stream_body = await rt.open_stream('POST', '/v1/responses', payload={'stream': True})
                self.assertEqual(sc, 200)
                self.assertIsInstance(stream_body, _StreamBody)
                chunks = [c async for c in stream_body]
            self.assertIn(b': keep-alive\n\n', chunks)
            self.assertIn(b'data: ok\n\n', chunks)

            # 3) _StreamBody.aclose() cancels pump_task even BEFORE calling __anext__()
            never_ends = asyncio.Event()
            pump_cancelled = False

            async def hanging_pump():
                nonlocal pump_cancelled
                try:
                    await never_ends.wait()
                except asyncio.CancelledError:
                    pump_cancelled = True
                    raise

            q = asyncio.Queue(maxsize=2)
            q.put_nowait(b'a')
            q.put_nowait(b'b')
            pump = asyncio.create_task(hanging_pump())
            await asyncio.sleep(0)
            sb = _StreamBody(q, pump, content_type='text/event-stream')
            await sb.aclose()
            self.assertTrue(pump_cancelled)
            self.assertTrue(pump.done())

            await rt._close_proxy_pool()


class Issue20FoundationTests(unittest.IsolatedAsyncioTestCase):
    async def test_auth_session_persistence_async_scrypt_and_429_retry_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'studio.sqlite3'
            db1 = Database(db_path)
            db1.save('settings', {'id': 'main', 'password_hash': await password_hash_async('secret-1')})
            # Seed an expired session directly in DB to verify pruning on startup
            db1.save('sessions', {'id': 'expired-hash', 'expires_at': time.time() - 10})

            auth1 = Auth(db1)
            self.assertNotIn('expired-hash', auth1.sessions)
            self.assertIsNone(db1.get('sessions', 'expired-hash'))

            token = await auth1.login_async('secret-1', client_ip='1.2.3.4')
            self.assertTrue(auth1.has_session_token(token))

            # New Auth instance (simulating server restart) restores valid persisted session
            db2 = Database(db_path)
            auth2 = Auth(db2)
            self.assertTrue(auth2.has_session_token(token))

            # Logout / revoke clears memory and DB
            auth2.revoke_session(token)
            self.assertFalse(auth2.has_session_token(token))
            self.assertEqual(db2.list('sessions'), [])

            # invalidate_sessions clears all persisted sessions
            tok2 = await auth2.login_async('secret-1', client_ip='1.2.3.4')
            self.assertEqual(len(db2.list('sessions')), 1)
            auth2.invalidate_sessions()
            self.assertEqual(db2.list('sessions'), [])
            self.assertFalse(auth2.has_session_token(tok2))

            # HTTP 429 login rate limit includes Retry-After header
            with (
                patch.object(main, 'db', db2),
                patch.object(main, 'auth', auth2),
            ):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://test') as client:
                    for _ in range(LOGIN_RATE_LIMIT_MAX_FAILURES):
                        r_fail = await client.post('/api/auth/login', json={'password': 'bad'})
                        self.assertEqual(r_fail.status_code, 401)
                    r_limit = await client.post('/api/auth/login', json={'password': 'bad'})
                    self.assertEqual(r_limit.status_code, 429)
                    self.assertIn('retry-after', r_limit.headers)
                    self.assertGreaterEqual(int(r_limit.headers['retry-after']), 1)

    async def test_drive_pool_reuse_and_download_offset_precheck(self):
        payload = b'XYZ' * 2048
        expected_md5 = hashlib.md5(payload).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = _DummyDb()
            drive = Drive(lambda: db.get('settings', 'main'))

            async def fake_token(force=False, account_id=None):
                return 'tok-drive'

            drive.oauth.token = fake_token

            # 1) Pool reuse & aclose()
            created_clients = []
            orig_cls = httpx.AsyncClient

            class _CountingRealClient(orig_cls):
                def __init__(self, *a, **kw):
                    super().__init__(*a, **kw)
                    created_clients.append(self)

                async def request(self, method, url, **kw):
                    return httpx.Response(200, json={'id': 'f1'})

            with patch('backend.drive.httpx.AsyncClient', _CountingRealClient):
                c1 = drive._get_client('api')
                c2 = drive._get_client('api')
                c3 = drive._get_client('download')
                self.assertIs(c1, c2)
                self.assertIsNot(c1, c3)
                await drive._request('GET', '/files/f1')
                await drive._request('GET', '/files/f1')
                self.assertEqual(len(created_clients), 2)
                await drive.aclose()
                self.assertTrue(all(c.is_closed for c in created_clients))

            # 2) offset == expected with matching MD5 -> 0 HTTP stream requests
            async def fake_metadata(ident):
                return {
                    'id': ident,
                    'name': 'm.bin',
                    'size': str(len(payload)),
                    'modifiedTime': '2026-12-10T00:00:00Z',
                    'md5Checksum': expected_md5,
                }

            drive.metadata = fake_metadata
            stream_calls = []

            class _StreamClient:
                is_closed = False

                def __init__(self, *a, **kw):
                    pass

                def stream(self, method, url, params=None, headers=None):
                    stream_calls.append(dict(headers or {}))

                    class _Resp:
                        status_code = 200
                        headers = {}

                        async def __aenter__(self):
                            return self

                        async def __aexit__(self, *a):
                            return False

                        async def aiter_bytes(self, n):
                            yield payload

                    return _Resp()

                async def aclose(self):
                    pass

            dest_exact = root / 'exact.bin'
            part_exact = root / 'exact.bin.part'
            part_exact.write_bytes(payload)
            (root / 'exact.bin.part.json').write_text(json.dumps({
                'id': 'fid-exact', 'size': str(len(payload)),
                'modifiedTime': '2026-12-10T00:00:00Z', 'md5Checksum': expected_md5,
            }), encoding='utf-8')

            with patch('backend.drive.httpx.AsyncClient', _StreamClient):
                out_exact = await drive.download('fid-exact', dest_exact)
            self.assertEqual(out_exact, str(dest_exact))
            self.assertEqual(dest_exact.read_bytes(), payload)
            self.assertEqual(stream_calls, [])

            # 3) offset > expected deletes oversized .part and sends 1 GET without Range (0 wasted 416)
            dest_over = root / 'over.bin'
            part_over = root / 'over.bin.part'
            part_over.write_bytes(payload + b'EXTRA-BYTES')
            (root / 'over.bin.part.json').write_text(json.dumps({
                'id': 'fid-over', 'size': str(len(payload)),
                'modifiedTime': '2026-12-10T00:00:00Z', 'md5Checksum': expected_md5,
            }), encoding='utf-8')

            with patch('backend.drive.httpx.AsyncClient', _StreamClient):
                out_over = await drive.download('fid-over', dest_over)
            self.assertEqual(out_over, str(dest_over))
            self.assertEqual(dest_over.read_bytes(), payload)
            self.assertEqual(len(stream_calls), 1)
            self.assertNotIn('Range', stream_calls[0])

    def test_windows_ps1_encoding_noproxy_merge_and_foreground_process(self):
        ps1_path = REPO_ROOT / 'ops' / 'start-windows.ps1'
        raw = ps1_path.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
        self.assertEqual(raw.count(b'\n'), raw.count(b'\r\n'))
        text = raw.decode('utf-8-sig')
        self.assertNotIn('Start-Job', text)
        self.assertIn('Start-Process -FilePath $VenvPython', text)
        self.assertIn('WaitForExit', text)
        self.assertIn('$ServerProc.Kill()', text)
        self.assertIn('mergedNoProxy', text)
        self.assertIn('$env:NO_PROXY', text)


if __name__ == '__main__':
    unittest.main()
