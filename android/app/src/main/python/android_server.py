"""Embedded Uvicorn/FastAPI runner for the standalone Android Chaquopy APK."""
from __future__ import annotations

import asyncio
import io
import os
import shutil
import threading
import time
import traceback
from pathlib import Path

_LOCK = threading.Lock()
_STATE = 'idle'
_LAST_ERROR = ''
_SERVER = None
_HOST = '127.0.0.1'
_PORT = 8790


def _install_android_media_hooks():
    """Register MediaMetadataRetriever hooks when running inside Android/Chaquopy."""
    try:
        from java import jclass  # type: ignore
        MediaMetadataRetriever = jclass('android.media.MediaMetadataRetriever')
        CompressFormat = jclass('android.graphics.Bitmap$CompressFormat')
        ByteArrayOutputStream = jclass('java.io.ByteArrayOutputStream')
        MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH  # sanity check
    except Exception:
        return False

    from PIL import Image
    from backend.gallery import Gallery

    def _probe_and_bitmap(source: Path, time_us: int):
        ret = MediaMetadataRetriever()
        try:
            ret.setDataSource(str(source))
            w_s = ret.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)
            h_s = ret.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)
            d_s = ret.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)
            bmp = ret.getFrameAtTime(int(time_us), MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
            if bmp is None:
                bmp = ret.getFrameAtTime(-1)
            raw = None
            if bmp is not None:
                baos = ByteArrayOutputStream()
                bmp.compress(CompressFormat.PNG, 100, baos)
                raw = bytes(baos.toByteArray())
                bmp.recycle()
            width = int(w_s or 0)
            height = int(h_s or 0)
            dur = float(d_s or 0.0) / 1000.0
            return width, height, dur, raw
        finally:
            try:
                ret.release()
            except Exception:
                pass

    def _video_preview(source, tmp_path):
        width, height, dur, raw = _probe_and_bitmap(Path(source), 0)
        if not raw:
            return None
        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert('RGB')
            im.thumbnail((512, 768))
            im.save(tmp_path, format='WEBP', quality=85)
        return width, height, dur

    def _extract_frame(source, destination, position='last'):
        ret = MediaMetadataRetriever()
        time_us = 0
        try:
            ret.setDataSource(str(source))
            d_ms = int(float(ret.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION) or '0'))
            if position == 'last' and d_ms > 50:
                time_us = max(0, (d_ms - 40) * 1000)
        except Exception:
            pass
        finally:
            try:
                ret.release()
            except Exception:
                pass
        _, _, _, raw = _probe_and_bitmap(Path(source), time_us)
        if not raw:
            return False
        Path(destination).write_bytes(raw)
        return True

    Gallery._android_video_preview_hook = staticmethod(_video_preview)
    Gallery._android_extract_frame_hook = staticmethod(_extract_frame)
    return True


def seed_bundled_workflows(root_dir: Path, data_dir: Path) -> int:
    """Copy bundled workflows/*.json into DATA/workflows on first boot without overwriting user edits."""
    src_dir = root_dir / 'workflows'
    if not src_dir.is_dir():
        return 0
    dst_dir = data_dir / 'workflows'
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for item in sorted(src_dir.glob('*.json')):
        target = dst_dir / item.name
        if not target.exists():
            shutil.copy2(item, target)
            copied += 1
    version = '1.2.1'
    try:
        from backend.main import app as _app
        if getattr(_app, 'version', None):
            version = str(_app.version)
    except Exception:
        pass
    stamp = data_dir / f'.workflows-seeded-{version}'
    stamp.write_text(f'{version}\n', encoding='utf-8')
    return copied


def start_server(
    root_dir: str,
    data_dir: str,
    config_dir: str,
    host: str = '127.0.0.1',
    port: int = 8790,
) -> dict:
    """Configure environment, start embedded Uvicorn/FastAPI, and block until server exits."""
    global _STATE, _LAST_ERROR, _SERVER, _HOST, _PORT

    root = Path(root_dir)
    data = Path(data_dir)
    config = Path(config_dir)
    data.mkdir(parents=True, exist_ok=True)
    config.mkdir(parents=True, exist_ok=True)
    try:
        config.chmod(0o700)
    except OSError:
        pass

    with _LOCK:
        _STATE = 'starting'
        _LAST_ERROR = ''
        _HOST = str(host or '127.0.0.1')
        _PORT = int(port or 8790)

    os.environ['DRAWING_ROOT'] = str(root)
    os.environ['DRAWING_WEB_DIST'] = str(root / 'web' / 'dist')
    os.environ['DRAWING_DATA'] = str(data)
    os.environ['DRAWING_COLAB_CREDENTIALS'] = str(config / 'colab.json')
    os.environ['DRAWING_DRIVE_CREDENTIALS'] = str(config / 'drive.json')
    os.environ['DRAWING_ALLOW_FALLBACK_VIDEO_PREVIEW'] = '1'
    os.environ['PYTHONUNBUFFERED'] = '1'

    seed_bundled_workflows(root, data)

    try:
        import uvicorn
        from backend import main as studio_main

        _install_android_media_hooks()

        class AndroidUvicornServer(uvicorn.Server):
            def install_signal_handlers(self):
                # Background thread inside Android Service cannot register POSIX signal handlers
                return

        cfg = uvicorn.Config(
            studio_main.app,
            host=_HOST,
            port=_PORT,
            proxy_headers=True,
            log_level='warning',
            access_log=False,
        )
        server = AndroidUvicornServer(cfg)
        with _LOCK:
            _SERVER = server
            _STATE = 'running'

        asyncio.run(server.serve())

        with _LOCK:
            _SERVER = None
            if _STATE != 'error':
                _STATE = 'stopped'
        return {'ok': True, 'state': _STATE}
    except Exception:
        err = traceback.format_exc()
        with _LOCK:
            _SERVER = None
            _STATE = 'error'
            _LAST_ERROR = err
        raise


def stop_server(timeout_seconds: float = 5.0) -> bool:
    """Signal embedded Uvicorn server to exit cleanly."""
    with _LOCK:
        srv = _SERVER
    if srv is None:
        return True
    srv.should_exit = True
    deadline = time.monotonic() + max(0.5, float(timeout_seconds))
    while time.monotonic() < deadline:
        with _LOCK:
            if _SERVER is None:
                return True
        time.sleep(0.05)
    return _SERVER is None


def get_status() -> str:
    with _LOCK:
        return _STATE


def get_last_error() -> str:
    with _LOCK:
        return _LAST_ERROR


def get_admin_password(data_dir: str) -> str:
    pw_file = Path(data_dir) / 'admin-password'
    if pw_file.is_file():
        return pw_file.read_text(encoding='utf-8', errors='ignore').strip()
    return ''
