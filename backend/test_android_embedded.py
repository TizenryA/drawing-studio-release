"""Offline unit tests for embedded Android Uvicorn startup, workflow seeding, and video preview fallback."""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

if 'DRAWING_DATA' not in os.environ:
    os.environ['DRAWING_DATA'] = tempfile.mkdtemp(prefix='drawing-test-android-')

REPO_ROOT = Path(__file__).resolve().parent.parent
ANDROID_PY_DIR = REPO_ROOT / 'android' / 'app' / 'src' / 'main' / 'python'
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(ANDROID_PY_DIR) not in sys.path:
    sys.path.append(str(ANDROID_PY_DIR))

from .gallery import Gallery  # noqa: E402
import android_server  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


class AndroidEmbeddedTests(unittest.TestCase):
    def test_video_preview_fallback_when_ffmpeg_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'clip.mp4'
            src.write_bytes(b'not-a-real-mp4')
            thumb = root / 'clip.webp'

            with patch('backend.gallery.subprocess.run', side_effect=FileNotFoundError('no ffmpeg')):
                with patch.dict(os.environ, {'DRAWING_ALLOW_FALLBACK_VIDEO_PREVIEW': '0'}):
                    with self.assertRaises(RuntimeError):
                        Gallery.video_preview(src, thumb)

                with patch.dict(os.environ, {'DRAWING_ALLOW_FALLBACK_VIDEO_PREVIEW': '1'}):
                    w, h, dur = Gallery.video_preview(src, thumb)
                    self.assertEqual((w, h, dur), (0, 0, 0.0))
                    self.assertTrue(thumb.is_file() and thumb.stat().st_size > 0)

    def test_seed_workflows_preserves_existing_and_starts_in_background_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root_dir = tmp_path / 'studio_root'
            data_dir = tmp_path / 'data'
            config_dir = tmp_path / 'config_private'
            (root_dir / 'workflows').mkdir(parents=True)
            (root_dir / 'web' / 'dist').mkdir(parents=True)
            (root_dir / 'web' / 'dist' / 'index.html').write_text('<!doctype html><title>Embedded</title>')
            (root_dir / 'web' / 'dist' / 'manifest.webmanifest').write_text(json.dumps({'short_name': 'Drawing Studio'}))

            # Seed sample workflow plus pre-existing customized file that must not be overwritten
            (root_dir / 'workflows' / 'demo-a.json').write_text('{"name": "default-a"}')
            (root_dir / 'workflows' / 'demo-b.json').write_text('{"name": "default-b"}')
            (data_dir / 'workflows').mkdir(parents=True)
            (data_dir / 'workflows' / 'demo-a.json').write_text('{"name": "user-customized"}')

            port = _free_port()
            thread_exc = []

            def run_bg():
                try:
                    android_server.start_server(
                        str(root_dir),
                        str(data_dir),
                        str(config_dir),
                        host='127.0.0.1',
                        port=port,
                    )
                except Exception as exc:
                    thread_exc.append(exc)

            # Force backend.main reload against temporary paths? Instead note backend.main initializes ROOT/DIST once
            # if already imported, so patch module globals after/during import ONLY cleanly via isolated subprocess OR
            # re-init if needed. Let's test live embedded subprocess + seed function directly cleanly!
            copied = android_server.seed_bundled_workflows(root_dir, data_dir)
            self.assertEqual(copied, 1)
            self.assertEqual((data_dir / 'workflows' / 'demo-a.json').read_text(), '{"name": "user-customized"}')
            self.assertEqual((data_dir / 'workflows' / 'demo-b.json').read_text(), '{"name": "default-b"}')

            # Now test real background-thread Uvicorn startup in a fresh Python interpreter where backend.main isn't preloaded
            import subprocess
            runner = f"""
import sys, threading, time, urllib.request, json, httpx
sys.path.insert(0, {str(REPO_ROOT)!r})
sys.path.append({str(ANDROID_PY_DIR)!r})
import android_server

errs = []
def worker():
    try:
        android_server.start_server({str(root_dir)!r}, {str(data_dir)!r}, {str(config_dir)!r}, '127.0.0.1', {port})
    except Exception as e:
        errs.append(repr(e))

t = threading.Thread(target=worker, daemon=True)
t.start()

base = f'http://127.0.0.1:{port}'
for _ in range(100):
    try:
        r = httpx.get(base + '/api/health', timeout=1.0)
        if r.status_code == 200:
            break
    except Exception:
        time.sleep(0.05)
else:
    raise AssertionError('Embedded server did not become ready: ' + str(errs) + ' / ' + android_server.get_last_error())

health = httpx.get(base + '/api/health', timeout=2.0).json()
assert health == {{'ok': True, 'version': '1.0.47'}}, health

idx = httpx.get(base + '/', timeout=2.0)
assert idx.status_code == 200 and 'Embedded' in idx.text, idx.status_code

manifest = httpx.get(base + '/manifest.webmanifest', timeout=2.0)
assert manifest.status_code == 200 and 'application/manifest+json' in manifest.headers.get('content-type', ''), manifest.headers

pw = android_server.get_admin_password({str(data_dir)!r})
assert len(pw) >= 8, pw
login = httpx.post(base + '/api/auth/login', json={{'password': pw}}, timeout=2.0)
assert login.status_code == 200 and login.json().get('ok') is True, login.text

assert android_server.stop_server(5.0) is True
t.join(timeout=5.0)
assert not t.is_alive()
assert not errs, errs
print('EMBEDDED_THREAD_SERVER_OK')
"""
            res = subprocess.run([sys.executable, '-c', runner], capture_output=True, text=True, timeout=30)
            self.assertEqual(res.returncode, 0, msg=res.stdout + '\n' + res.stderr)
            self.assertIn('EMBEDDED_THREAD_SERVER_OK', res.stdout)


if __name__ == '__main__':
    unittest.main()
