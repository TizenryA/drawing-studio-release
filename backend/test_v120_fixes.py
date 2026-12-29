"""v1.2.0 regression tests: Issue #27 Colab PUT _MvBody fix, HTML/Civitai login guard, and 100% workflow catalog coverage."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

try:
    import requests
except ImportError:
    requests = None

ROOT_DIR = Path(__file__).resolve().parent.parent
if 'DRAWING_DATA' not in os.environ:
    os.environ['DRAWING_DATA'] = tempfile.mkdtemp(prefix='drawing-test-v120-')

from . import main  # noqa: E402
from .drive import KINDS  # noqa: E402
from .model_catalog import CATALOG_MODELS, lookup_catalog_model, resolve_workflow_downloads  # noqa: E402
from .model_downloader import (  # noqa: E402
    COLAB_WORKER_SCRIPT,
    DriveModelDownloader,
    _html_or_login_error_message,
)


class _HtmlLoginHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def do_HEAD(self):  # noqa: N802
        if self.path == '/civitai-dl':
            self.send_response(307)
            self.send_header('Location', '/login?reason=download-auth')
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', '64')
        self.end_headers()

    def do_GET(self):  # noqa: N802
        if self.path == '/civitai-dl':
            self.send_response(307)
            self.send_header('Location', '/login?reason=download-auth')
            self.end_headers()
            return
        body = b'<html><body>Sign in required</body></html>'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _StrictMockDrive:
    def __init__(self):
        self.upload_sessions = 0
        self.uploaded_bytes = 0

    def is_configured(self):
        return True

    async def access_token(self):
        return 'tok-drive-ephemeral'

    async def folders(self):
        return {k: f'folder-{k}' for k in KINDS}

    async def find_in_folder(self, parent_id: str, name: str):
        return []

    async def create_resumable_session(self, parent_id: str, name: str, *, total_size: int | None = None, mime: str = 'application/octet-stream'):
        self.upload_sessions += 1
        return 'https://www.googleapis.com/upload/drive/v3/files?upload_id=s1'

    async def upload_chunk(self, upload_url: str, data: bytes, *, content_range: str, mime: str):
        self.uploaded_bytes += len(data)
        return SimpleNamespace(status_code=200, headers={}, json=lambda: {'id': 'bad', 'name': 'bad', 'size': str(len(data))})


class Issue27AndV120Tests(unittest.IsolatedAsyncioTestCase):
    def test_colab_worker_mvbody_sets_content_length_without_chunked(self):
        ns = {'slice_size': 256 * 1024, 'urlsplit': __import__('urllib.parse').parse.urlsplit}
        snippet_start = COLAB_WORKER_SCRIPT.index('class _MvBody:')
        snippet_end = COLAB_WORKER_SCRIPT.index('\ndef main():')
        exec(COLAB_WORKER_SCRIPT[snippet_start:snippet_end], ns)
        MvBody = ns['_MvBody']
        payload = os.urandom(600 * 1024 + 37)
        mv = memoryview(bytearray(payload))
        body = MvBody(mv, len(payload))
        self.assertEqual(len(body), len(payload))
        rebuilt_direct = b''.join(body)
        self.assertEqual(hashlib.sha256(rebuilt_direct).hexdigest(), hashlib.sha256(payload).hexdigest())
        if requests is not None:
            prep = requests.Request(
                'PUT',
                'https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable',
                data=body,
                headers={'Content-Type': 'application/octet-stream', 'Content-Range': f'bytes 0-{len(payload)-1}/{len(payload)}', 'Content-Length': str(len(payload))},
            ).prepare()
            headers_lower = {k.lower(): v for k, v in prep.headers.items()}
            self.assertEqual(headers_lower.get('content-length'), str(len(payload)))
            self.assertNotIn('transfer-encoding', headers_lower)
            rebuilt = b''.join(prep.body)
            self.assertEqual(hashlib.sha256(rebuilt).hexdigest(), hashlib.sha256(payload).hexdigest())
        mv.release()

    def test_html_or_login_error_message_classification(self):
        msg_civ = _html_or_login_error_message(
            'https://civitai.com/api/download/models/3415950',
            'https://auth.civitai.com/login?reason=download-auth',
            'text/html; charset=utf-8',
        )
        self.assertIsNotNone(msg_civ)
        self.assertIn('Civitai API Token', msg_civ)
        # Also catch Colab inline copy
        ns = {'urlsplit': __import__('urllib.parse').parse.urlsplit}
        s0 = COLAB_WORKER_SCRIPT.index('def _html_or_login_err(')
        s1 = COLAB_WORKER_SCRIPT.index('\ndef main():')
        exec(COLAB_WORKER_SCRIPT[s0:s1], ns)
        self.assertIn('Civitai API Token', ns['_html_or_login_err'](
            'https://civitai.com/api/download/models/3415950',
            'https://auth.civitai.com/login',
            'text/html',
        ))
        self.assertIsNone(ns['_html_or_login_err'](
            'https://huggingface.co/foo/bar/resolve/main/a.safetensors',
            'https://cas-bridge.xethub.hf.co/obj/123',
            'application/octet-stream',
        ))

    async def test_server_downloader_rejects_html_login_with_zero_drive_bytes(self):
        srv = ThreadingHTTPServer(('127.0.0.1', 0), _HtmlLoginHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                db = main.Database(root / 'studio.sqlite3')
                drive = _StrictMockDrive()
                dl = DriveModelDownloader(
                    db, drive, lambda: None, lambda: None,
                    lambda *a: None, root, allow_private_urls=True,
                )
                res = await dl.enqueue({
                    'url': f'http://127.0.0.1:{port}/civitai-dl',
                    'kind': 'loras',
                    'filename': 'should_not_upload.safetensors',
                    'mode': 'server',
                })
                jid = res['jobs'][0]['id']
                for _ in range(100):
                    cur = dl.get_job(jid)
                    if cur['status'] in {'completed', 'error', 'cancelled'}:
                        break
                    await asyncio.sleep(0.05)
                cur = dl.get_job(jid)
                self.assertEqual(cur['status'], 'error', cur)
                self.assertIn('HTML', cur['error'])
                self.assertEqual(drive.uploaded_bytes, 0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_civitai_token_flags_and_all_50_workflows_covered(self):
        gated_ids = [
            'lora-moss-oblivion-cgi',
            'lora-moss-3d-character',
            'lora-moss-wangzhe-25d',
            'lora-moss-hsr-evernight',
            'lora-moss-hsr-silver-wolf',
            'lora-moss-blender3d-v2',
            'lora-illustrious-hsr-official',
            'lora-anima-hsr-cg',
        ]
        for cid in gated_ids:
            m = lookup_catalog_model(cid)
            self.assertIsNotNone(m, cid)
            self.assertTrue(m.get('requires_token'), f'{cid} must require token')
        evernight = lookup_catalog_model('lora-moss-hsr-evernight')
        self.assertIn('fileId=3329684', evernight['url'])
        self.assertFalse(lookup_catalog_model('lora-anima-hsr-3d').get('requires_token'))
        self.assertEqual(len(CATALOG_MODELS), 92)

        wf_paths = sorted((ROOT_DIR / 'workflows').glob('*.json'))
        self.assertEqual(len(wf_paths), 50)
        missing_report = {}
        for wp in wf_paths:
            wf = json.loads(wp.read_text(encoding='utf-8'))
            res = resolve_workflow_downloads(wf, [])
            if res['manual']:
                missing_report[wp.name] = [x['filename'] for x in res['manual']]
        self.assertEqual(missing_report, {}, f'Workflows still have manual/missing models: {missing_report}')


if __name__ == '__main__':
    unittest.main()
