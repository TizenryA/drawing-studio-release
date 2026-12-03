"""Executed inside the Colab Jupyter kernel for LLM serving (llama-server, loopback only)."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

LLM_ROOT = Path('/content/DrawingStudioLLM')
BIN_DIR = LLM_ROOT / 'bin'
MODELS_DIR = LLM_ROOT / 'models'
STATE_FILE = LLM_ROOT / 'process.json'
LOG_FILE = LLM_ROOT / 'llama-server.log'
LLM_PORT = 18080
PINNED_LLAMA_TAG = 'b12948'

REPO_ID_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')


def validate_hf_repo_id(repo_id: str) -> str:
    value = str(repo_id or '').strip()
    if not value or '..' in value or not REPO_ID_RE.fullmatch(value):
        raise ValueError(f'无效的 Hugging Face 仓库名：{repo_id}')
    return value


def validate_safe_relpath(filename: str) -> str:
    raw = str(filename or '').strip()
    if not raw or raw.startswith(('/', '\\')) or '\\' in raw:
        raise ValueError(f'无效的模型文件名：{filename}')
    if any(ord(ch) < 32 for ch in raw):
        raise ValueError(f'模型文件名包含非法字符：{filename}')
    parts = [p for p in raw.split('/') if p != '']
    if not parts or any(p in {'.', '..'} for p in parts):
        raise ValueError(f'模型文件名不能包含路径穿越：{filename}')
    return '/'.join(parts)


def build_server_argv(binary: str | Path, model_path: str | Path, config: dict | None = None, mmproj_path: str | Path | None = None) -> list[str]:
    cfg = config if isinstance(config, dict) else {}
    alias = str(cfg.get('model_alias') or 'qwen3.8-27b-uncensored').strip() or 'qwen3.8-27b-uncensored'
    gpu_layers = str(cfg.get('gpu_layers') if cfg.get('gpu_layers') is not None else 999).strip()
    ctx_size = max(512, int(cfg.get('ctx_size') or 32768))
    parallel = max(1, min(16, int(cfg.get('parallel') or 2)))
    kv_type = str(cfg.get('kv_cache_type') or 'q8_0').strip() or 'q8_0'
    if kv_type not in {'f16', 'q8_0', 'q4_0'}:
        kv_type = 'q8_0'

    argv = [
        str(binary),
        '--host', '127.0.0.1',
        '--port', str(LLM_PORT),
        '--model', str(model_path),
        '--alias', alias,
        '--n-gpu-layers', gpu_layers,
        '--ctx-size', str(ctx_size),
        '--parallel', str(parallel),
        '--flash-attn', 'on',
        '--cache-type-k', kv_type,
        '--cache-type-v', kv_type,
        '--jinja',
    ]
    if cfg.get('enable_thinking') is False:
        argv.extend(['--reasoning-budget', '0'])
    if mmproj_path:
        argv.extend(['--mmproj', str(mmproj_path)])
    return argv


def _runtime_env() -> dict[str, str]:
    env = os.environ.copy()
    paths = [str(BIN_DIR), '/usr/local/cuda/lib64', '/usr/local/cuda-12.8/lib64', '/usr/lib/x86_64-linux-gnu']
    if env.get('LD_LIBRARY_PATH'):
        paths.append(env['LD_LIBRARY_PATH'])
    env['LD_LIBRARY_PATH'] = ':'.join(p for p in paths if p)
    return env


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _kill_pid(pid: int):
    if not pid or not _alive(pid):
        return
    try:
        cmd = Path(f'/proc/{pid}/cmdline').read_bytes()
    except OSError:
        return
    if b'llama-server' not in cmd:
        raise RuntimeError('llama-server PID身份不符，拒绝终止未知进程')
    os.killpg(pid, signal.SIGTERM)
    for _ in range(40):
        if not _alive(pid):
            break
        time.sleep(0.25)
    if _alive(pid):
        os.killpg(pid, signal.SIGKILL)


def _stop():
    if not STATE_FILE.exists():
        return
    try:
        state = json.loads(STATE_FILE.read_text())
    except Exception:
        return
    pid = state.get('pid')
    if isinstance(pid, int):
        _kill_pid(pid)


def _has_nvidia_gpu() -> bool:
    if not shutil.which('nvidia-smi'):
        return False
    try:
        res = subprocess.run(['nvidia-smi', '-L'], capture_output=True, text=True, timeout=10)
        return res.returncode == 0 and 'GPU ' in (res.stdout or '')
    except Exception:
        return False


def _binary_ok(binary: Path) -> bool:
    if not binary.is_file():
        return False
    env = _runtime_env()
    try:
        res = subprocess.run([str(binary), '--version'], env=env, capture_output=True, text=True, timeout=15)
        if res.returncode != 0:
            return False
        if _has_nvidia_gpu():
            if _needs_cudart(binary):
                return False
            devs = subprocess.run([str(binary), '--list-devices'], env=env, capture_output=True, text=True, timeout=20)
            out = (devs.stdout or '') + '\n' + (devs.stderr or '')
            if devs.returncode != 0 or 'CUDA' not in out:
                return False
        return True
    except Exception:
        return False


def _download_file(url: str, dest: Path):
    import requests
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + '.part')
    with requests.get(url, stream=True, timeout=(30, 300), allow_redirects=True) as r:
        r.raise_for_status()
        with part.open('wb') as f:
            for chunk in r.iter_content(4 * 1024 * 1024):
                if chunk:
                    f.write(chunk)
    part.replace(dest)


def _extract_flat(archive: Path, dest_dir: Path):
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, 'r:gz') as tf:
        for member in tf.getmembers():
            if not (member.isfile() or member.issym()):
                continue
            name = Path(member.name).name
            if not name or name in {'.', '..'}:
                continue
            target = dest_dir / name
            if member.issym():
                if target.exists() or target.is_symlink():
                    target.unlink()
                link_target = Path(member.linkname).name if not member.linkname.startswith('/') else member.linkname
                target.symlink_to(link_target)
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            if target.exists() or target.is_symlink():
                target.unlink()
            with src, target.open('wb') as out:
                shutil.copyfileobj(src, out)
            if member.mode & 0o111 or name == 'llama-server' or '.so' in name:
                target.chmod(0o755)


def _select_release_assets() -> tuple[str, str, str | None]:
    import requests
    try:
        r = requests.get('https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10', timeout=20)
        if r.status_code == 200:
            for rel in r.json():
                tag = str(rel.get('tag_name') or '')
                if not tag.startswith('b'):
                    continue
                assets = {a.get('name', ''): a.get('browser_download_url', '') for a in (rel.get('assets') or [])}
                main_name = f'llama-{tag}-bin-ubuntu-cuda-12.8-x64.tar.gz'
                cudart_name = f'cudart-llama-{tag}-bin-ubuntu-cuda-12.8-x64.tar.gz'
                if assets.get(main_name):
                    return tag, assets[main_name], assets.get(cudart_name)
    except Exception as exc:
        print(f'Drawing Studio LLM: GitHub 最新版本查询失败，使用保底版本 {PINNED_LLAMA_TAG} ({exc})', flush=True)
    return (
        PINNED_LLAMA_TAG,
        f'https://github.com/ggml-org/llama.cpp/releases/download/{PINNED_LLAMA_TAG}/llama-{PINNED_LLAMA_TAG}-bin-ubuntu-cuda-12.8-x64.tar.gz',
        f'https://github.com/ggml-org/llama.cpp/releases/download/{PINNED_LLAMA_TAG}/cudart-llama-{PINNED_LLAMA_TAG}-bin-ubuntu-cuda-12.8-x64.tar.gz',
    )


def _needs_cudart(binary: Path) -> bool:
    targets = [binary]
    seen = {str(binary)}
    for candidate in sorted(binary.parent.glob('libggml-cuda*.so*')):
        key = str(candidate)
        if key not in seen and candidate.exists():
            seen.add(key)
            targets.append(candidate)
    if str(binary.parent / 'libggml-cuda.so') not in seen and (binary.parent / 'libggml-cuda.so').exists():
        targets.append(binary.parent / 'libggml-cuda.so')

    env = _runtime_env()
    for target in targets:
        try:
            res = subprocess.run(['ldd', str(target)], env=env, capture_output=True, text=True, timeout=15)
            out = (res.stdout or '') + '\n' + (res.stderr or '')
            if 'not found' in out:
                return True
        except Exception:
            continue
    return False


def _build_from_source(binary: Path):
    src_dir = LLM_ROOT / 'llama.cpp'
    if not (src_dir / '.git').exists():
        subprocess.run(['git', 'clone', '--depth', '1', 'https://github.com/ggml-org/llama.cpp.git', str(src_dir)], check=True)
    else:
        subprocess.run(['git', 'fetch', '--depth', '1', 'origin', 'master'], cwd=src_dir, check=True)
        subprocess.run(['git', 'checkout', '--detach', 'FETCH_HEAD'], cwd=src_dir, check=True)
    build_dir = src_dir / 'build'
    subprocess.run([
        'cmake', '-B', str(build_dir),
        '-DGGML_CUDA=ON',
        '-DCMAKE_CUDA_ARCHITECTURES=75;80;89;90',
        '-DLLAMA_BUILD_TESTS=OFF',
        '-DLLAMA_BUILD_EXAMPLES=OFF',
        '-DLLAMA_BUILD_SERVER=ON',
    ], cwd=src_dir, check=True)
    jobs = str(max(1, os.cpu_count() or 2))
    subprocess.run(['cmake', '--build', str(build_dir), '--target', 'llama-server', '-j', jobs], cwd=src_dir, check=True)
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    built_bin = next((p for p in build_dir.rglob('llama-server') if p.is_file()), None)
    if not built_bin:
        raise RuntimeError('源码编译后未找到 llama-server 二进制')
    shutil.copy2(built_bin, binary)
    binary.chmod(0o755)
    for so in build_dir.rglob('*.so*'):
        if so.is_file() or so.is_symlink():
            dst = BIN_DIR / so.name
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            if so.is_symlink():
                dst.symlink_to(os.readlink(so))
            else:
                shutil.copy2(so, dst)


def ensure_llama_server() -> Path:
    print('LLM_STAGE:binary', flush=True)
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    binary = BIN_DIR / 'llama-server'
    if _binary_ok(binary):
        print('Drawing Studio LLM: 复用已安装的 llama-server', flush=True)
        return binary

    tag, main_url, cudart_url = _select_release_assets()
    tmp_dir = LLM_ROOT / 'tmp'
    tmp_dir.mkdir(parents=True, exist_ok=True)
    main_tgz = tmp_dir / f'llama-{tag}.tar.gz'
    try:
        if binary.is_file() and (BIN_DIR / 'libggml-cuda.so').is_file() and _needs_cudart(binary) and cudart_url:
            print(f'Drawing Studio LLM: 检测到 libggml-cuda 缺失 CUDA 运行库，补齐 {tag} cudart...', flush=True)
            cudart_tgz = tmp_dir / f'cudart-{tag}.tar.gz'
            _download_file(cudart_url, cudart_tgz)
            _extract_flat(cudart_tgz, BIN_DIR)
            cudart_tgz.unlink(missing_ok=True)
            if _binary_ok(binary):
                print('Drawing Studio LLM: 已补齐 CUDA 12.8 运行库，llama-server GPU 后端就绪', flush=True)
                return binary

        print(f'Drawing Studio LLM: 下载 llama.cpp {tag} CUDA 12.8 预编译包...', flush=True)
        _download_file(main_url, main_tgz)
        _extract_flat(main_tgz, BIN_DIR)
        if _needs_cudart(binary) and cudart_url:
            print('Drawing Studio LLM: 检测到缺失 CUDA 运行库，补齐 cudart...', flush=True)
            cudart_tgz = tmp_dir / f'cudart-{tag}.tar.gz'
            _download_file(cudart_url, cudart_tgz)
            _extract_flat(cudart_tgz, BIN_DIR)
            cudart_tgz.unlink(missing_ok=True)
        main_tgz.unlink(missing_ok=True)
        if _binary_ok(binary):
            print(f'Drawing Studio LLM: llama-server ({tag}) 就绪', flush=True)
            return binary
    except Exception as exc:
        print(f'Drawing Studio LLM: 预编译包准备失败，切换源码编译（{exc}）', flush=True)

    _build_from_source(binary)
    if not _binary_ok(binary):
        raise RuntimeError('llama-server 安装及 CUDA GPU 自检失败')
    return binary


def ensure_model(repo_id: str, filename: str, mmproj_filename: str | None = None, hf_token: str | None = None) -> tuple[Path, Path | None]:
    print('LLM_STAGE:model', flush=True)
    repo = validate_hf_repo_id(repo_id)
    rel_model = validate_safe_relpath(filename)
    rel_mmproj = validate_safe_relpath(mmproj_filename) if (mmproj_filename and str(mmproj_filename).strip()) else None

    try:
        import huggingface_hub  # noqa: F401
    except ImportError:
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-q', 'huggingface_hub'], check=True)
    try:
        import hf_transfer  # noqa: F401
        os.environ['HF_HUB_ENABLE_HF_TRANSFER'] = '1'
    except ImportError:
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-q', 'hf_transfer'], check=False)
        try:
            import hf_transfer  # noqa: F401
            os.environ['HF_HUB_ENABLE_HF_TRANSFER'] = '1'
        except ImportError:
            pass

    from huggingface_hub import hf_hub_download

    slug = repo.replace('/', '__')
    local_dir = MODELS_DIR / slug
    local_dir.mkdir(parents=True, exist_ok=True)
    token = str(hf_token).strip() if hf_token else None

    print(f'Drawing Studio LLM: 拉取模型 {repo}/{rel_model} ...', flush=True)
    model_path = Path(hf_hub_download(repo_id=repo, filename=rel_model, local_dir=str(local_dir), token=token))
    mmproj_path = None
    if rel_mmproj:
        print(f'Drawing Studio LLM: 拉取视觉投影权重 {repo}/{rel_mmproj} ...', flush=True)
        mmproj_path = Path(hf_hub_download(repo_id=repo, filename=rel_mmproj, local_dir=str(local_dir), token=token))
    return model_path, mmproj_path


def _server_health(timeout: float = 2.0) -> tuple[int, dict | None]:
    import requests
    try:
        r = requests.get(f'http://127.0.0.1:{LLM_PORT}/health', timeout=timeout)
        body = None
        try:
            body = r.json()
        except Exception:
            pass
        return r.status_code, body
    except Exception:
        return 0, None


def _start(argv: list[str], *, alias: str, model_path: Path):
    import requests
    LLM_ROOT.mkdir(parents=True, exist_ok=True)
    print('LLM_STAGE:starting', flush=True)
    log_fp = open(LOG_FILE, 'wb', buffering=0)
    proc = subprocess.Popen(argv, cwd=str(LLM_ROOT), env=_runtime_env(), stdout=log_fp, stderr=log_fp, start_new_session=True)
    log_fp.close()

    STATE_FILE.write_text(json.dumps({
        'pid': proc.pid,
        'port': LLM_PORT,
        'alias': alias,
        'model_path': str(model_path),
        'started_at': time.time(),
    }))
    STATE_FILE.chmod(0o600)

    deadline = time.monotonic() + 360.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = LOG_FILE.read_text(errors='replace')[-12000:] if LOG_FILE.is_file() else ''
            print(tail, flush=True)
            raise RuntimeError(f'llama-server 进程提前退出（exit={proc.returncode}）')
        code, _ = _server_health(timeout=3.0)
        if code == 200:
            gpu_name = subprocess.getoutput('nvidia-smi --query-gpu=name --format=csv,noheader').strip()
            mem = subprocess.getoutput('nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits').strip()
            models_list = []
            try:
                mr = requests.get(f'http://127.0.0.1:{LLM_PORT}/v1/models', timeout=5)
                if mr.status_code == 200:
                    models_list = [m.get('id') for m in (mr.json().get('data') or []) if m.get('id')]
            except Exception:
                pass
            info = {
                'ok': True,
                'port': LLM_PORT,
                'pid': proc.pid,
                'gpu': gpu_name,
                'memory': mem,
                'model_alias': alias,
                'models': models_list,
            }
            print('LLM_READY:' + json.dumps(info, ensure_ascii=False), flush=True)
            return info
        time.sleep(1.5)

    tail = LOG_FILE.read_text(errors='replace')[-12000:] if LOG_FILE.is_file() else ''
    print(tail, flush=True)
    raise RuntimeError(f'llama-server 启动超时（360s）；日志 {LOG_FILE}')


def bootstrap_llm(config: dict | None = None):
    cfg = config if isinstance(config, dict) else {}
    LLM_ROOT.mkdir(parents=True, exist_ok=True)
    binary = ensure_llama_server()
    mmproj = cfg.get('mmproj_filename') if cfg.get('enable_vision') else None
    model_path, mmproj_path = ensure_model(
        cfg.get('repo_id', ''),
        cfg.get('filename', ''),
        mmproj_filename=mmproj,
        hf_token=cfg.get('hf_token'),
    )
    _stop()
    argv = build_server_argv(binary, model_path, cfg, mmproj_path=mmproj_path)
    alias = str(cfg.get('model_alias') or 'qwen3.8-27b-uncensored').strip() or 'qwen3.8-27b-uncensored'
    return _start(argv, alias=alias, model_path=model_path)


def restart_llm(config: dict | None = None):
    return bootstrap_llm(config)


def read_server_log(lines: int = 120) -> str:
    if not LOG_FILE.is_file():
        return ''
    text = LOG_FILE.read_text(errors='replace').splitlines()
    return '\n'.join(text[-max(1, min(1000, int(lines))):])
