#!/usr/bin/env python3
"""Drawing Studio LLM Deployment & Operations CLI (stdlib-only Python 3.10+)."""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = 'Mozilla/5.0 (DrawingStudio-CLI/1.1.2)'


class StudioClient:
    def __init__(self, base_url: str, *, api_key: str = '', password: str = ''):
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key.strip()
        self.password = password
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = {'User-Agent': UA, 'Accept': 'application/json'}
        if self.api_key:
            hdrs['Authorization'] = f'Bearer {self.api_key}'
        if extra:
            hdrs.update(extra)
        return hdrs

    def login_if_needed(self):
        if self.api_key or not self.password:
            return
        self.request('POST', '/api/auth/login', json_body={'password': self.password})

    def request(self, method: str, path: str, *, json_body: dict | None = None, timeout: float = 60.0):
        url = self.base_url + path
        data = None
        hdrs = self._headers()
        if json_body is not None:
            data = json.dumps(json_body).encode('utf-8')
            hdrs['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                ctype = resp.headers.get('content-type', '')
                if 'application/json' in ctype:
                    return resp.status, json.loads(raw.decode('utf-8'))
                return resp.status, raw.decode('utf-8', errors='replace')
        except urllib.error.HTTPError as exc:
            body = exc.read().decode('utf-8', errors='replace')
            try:
                detail = json.loads(body)
                msg = detail.get('detail') or detail.get('error', {}).get('message') or body
            except Exception:
                msg = body
            raise RuntimeError(f'HTTP {exc.code} {path}: {msg}') from None

    def stream_chat_smoke(self, model_alias: str, prompt: str = 'Reply with exactly: OK') -> dict:
        url = self.base_url + '/api/llm/v1/chat/completions'
        payload = {
            'model': model_alias,
            'messages': [{'role': 'user', 'content': prompt}],
            'max_tokens': 32,
            'temperature': 0.1,
            'stream': True,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            headers=self._headers({'Content-Type': 'application/json'}),
            method='POST',
        )
        t0 = time.monotonic()
        ttft = None
        chunks = 0
        text_parts = []
        with self.opener.open(req, timeout=180.0) as resp:
            for raw_line in resp:
                line = raw_line.decode('utf-8', errors='replace').strip()
                if not line.startswith('data:'):
                    continue
                body = line[5:].strip()
                if body == '[DONE]':
                    break
                try:
                    ev = json.loads(body)
                except Exception:
                    continue
                delta = ((ev.get('choices') or [{}])[0].get('delta') or {})
                tok = delta.get('content') or delta.get('reasoning_content') or ''
                if tok:
                    if ttft is None:
                        ttft = time.monotonic() - t0
                    chunks += 1
                    text_parts.append(delta.get('content') or '')
        total_s = time.monotonic() - t0
        return {
            'ttft_s': round(ttft or total_s, 3),
            'total_s': round(total_s, 3),
            'chunks': chunks,
            'output': ''.join(text_parts).strip(),
        }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='Drawing Studio v1.1.2 LLM 部署与运维命令行工具（支持 Qwen4 L4/G4 NInfer & Essay Humanizer v2.0）',
    )
    p.add_argument('--base-url', default=os.environ.get('DRAWING_URL', 'http://127.0.0.1:8790'), help='Drawing Studio 服务地址')
    p.add_argument('--api-key', default=os.environ.get('DRAWING_API_KEY', ''), help='Bearer API Key (或设 DRAWING_API_KEY)')
    p.add_argument('--password', default=os.environ.get('DRAWING_PASSWORD', ''), help='管理员密码 Cookie 登录 (或设 DRAWING_PASSWORD)')

    p.add_argument('--list-presets', action='store_true', help='列出所有内置 LLM 预设与引擎规格')
    p.add_argument('--status', action='store_true', help='查看当前大模型运行时状态与配额')
    p.add_argument('--logs', nargs='?', const=120, type=int, help='查看后端与服务日志（默认 120 行）')
    p.add_argument('--restart', action='store_true', help='不释放 GPU，原地重启推理服务')
    p.add_argument('--stop', action='store_true', help='停止并释放大模型 GPU（需同时传入 --confirm-stop）')
    p.add_argument('--confirm-stop', action='store_true', help='显式确认释放 GPU 运行时（防误操作安全锁）')
    p.add_argument('--smoke-test', action='store_true', help='对运行中的大模型执行 OpenAI 流式端到端冒烟测试')
    p.add_argument('--export-colab-script', metavar='PATH', help='导出当前/指定预设的自包含 Colab 启动脚本')

    p.add_argument('--preset', help='一键部署预设 ID（如 qwen4-35b-a3b-l4-ninfer / qwen4-35b-a3b-g4-ninfer / essay-humanizer-v2-4b-grpo-q8）')
    p.add_argument('--gpu', help='目标 GPU 型号（如 L4 / G4 / T4 / A100）')
    p.add_argument('--mode', choices=['temporary', 'persistent'], help='运行模式（temporary 自动休眠 / persistent 常驻）')
    p.add_argument('--account', help='指定 Colab 多账号 ID（如 account4）')
    p.add_argument('--ctx', type=int, help='上下文窗口 ctx_size（最高支持 524288）')
    p.add_argument('--parallel', type=int, help='并发路数 parallel（1-16）')
    p.add_argument('--kv', help='KV Cache 类型（llama.cpp: f16/q8_0/q4_0；NInfer: int8/fp8/nvfp4）')
    p.add_argument('--high-ram', action='store_true', help='为 A100/T4 启用高内存 (High-RAM) 形态')
    p.add_argument('--auto-retry', action='store_true', help='无空闲算力时开启后台自动排队抢卡')
    p.add_argument('--max-retries', type=int, default=60, help='抢卡最大重试次数（默认 60）')
    p.add_argument('--retry-interval', type=int, default=15, help='抢卡重试间隔秒数（最低 15s）')
    p.add_argument('--hf-mirror', action='store_true', help='强制通过 hf-mirror.com 拉取模型（HF-Mirror 加速）')
    p.add_argument('--hf-token', default=os.environ.get('HF_TOKEN', ''), help='Hugging Face 访问 Token')
    p.add_argument('--frp-server', help='可选：FRP 服务端 IP/域名')
    p.add_argument('--frp-port', type=int, default=7000, help='FRP 服务端端口（默认 7000）')
    p.add_argument('--frp-remote-port', type=int, default=7029, help='FRP 远端映射端口（默认 7029）')
    p.add_argument('--frp-token', default=os.environ.get('FRP_TOKEN', ''), help='FRP Token（建议通过环境变数 FRP_TOKEN 传入）')
    p.add_argument('--no-wait', action='store_true', help='发起部署后立即返回，不等待 ready')
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    client = StudioClient(args.base_url, api_key=args.api_key, password=args.password)

    try:
        client.login_if_needed()

        if args.list_presets:
            _, data = client.request('GET', '/api/llm/presets')
            presets = data.get('presets') or []
            print(f"{'ID':<36} {'Engine':<10} {'GPU':<5} {'Ctx':<7} {'GB':<6} Label")
            print('-' * 105)
            for item in presets:
                ctx = item.get('default_ctx_size') or 32768
                print(
                    f"{item['id']:<36} {item.get('engine', 'llama_cpp'):<10} "
                    f"{item.get('recommended_gpu', 'L4'):<5} {ctx:<7} {item.get('size_gb', 0):<6} {item.get('label', '')}"
                )
            return 0

        if args.export_colab_script:
            q = f'?preset_id={urllib.parse.quote(args.preset)}' if args.preset else ''
            _, data = client.request('GET', '/api/llm/deploy-script' + q)
            with open(args.export_colab_script, 'w', encoding='utf-8') as fp:
                fp.write(data.get('colab_script') or '')
            print(f"[OK] 已导出脚本至 {args.export_colab_script}")
            print(f"[CLI] {data.get('cli_command')}")
            return 0

        if args.status:
            _, st = client.request('GET', '/api/llm/runtime')
            print(json.dumps({k: v for k, v in st.items() if k != 'logs'}, ensure_ascii=False, indent=2))
            return 0

        if args.logs is not None:
            _, data = client.request('GET', f'/api/llm/runtime/logs?lines={int(args.logs)}')
            for item in (data.get('logs') or [])[-20:]:
                print(f"[{item.get('state', '')}] {item.get('message', '')}")
            if data.get('server_log'):
                print('\n--- server log ---\n' + data['server_log'])
            return 0

        if args.stop:
            if not args.confirm_stop:
                print('[拒绝] 安全锁：停止/释放 GPU 必须同时传入 --confirm-stop，避免误关运行中的实例。', file=sys.stderr)
                return 2
            _, st = client.request('POST', '/api/llm/runtime/stop', json_body={})
            print(f"[OK] LLM 运行时状态：{st.get('state')} ({st.get('stop_reason', '')})")
            return 0

        if args.restart:
            _, st = client.request('POST', '/api/llm/runtime/restart', json_body={}, timeout=660.0)
            print(f"[OK] 重启完成：state={st.get('state')} models={st.get('loaded_models')}")
            return 0

        if args.preset or args.gpu or args.ctx or args.mode:
            payload: dict = {}
            if args.preset:
                payload['preset_id'] = args.preset
            if args.gpu:
                payload['gpu'] = args.gpu.upper()
            if args.mode:
                payload['mode'] = args.mode
            if args.account:
                payload['account_id'] = args.account
            if args.ctx:
                payload['ctx_size'] = args.ctx
            if args.parallel:
                payload['parallel'] = args.parallel
            if args.kv:
                payload['kv_cache_type'] = args.kv
            if args.high_ram:
                payload['high_ram'] = True
            if args.auto_retry:
                payload['auto_retry'] = True
                payload['max_retries'] = args.max_retries
                payload['retry_interval'] = args.retry_interval
            if args.hf_mirror:
                payload['hf_endpoint'] = 'https://hf-mirror.com'
            if args.hf_token:
                payload['hf_token'] = args.hf_token
            if args.frp_server:
                payload['frp_enabled'] = True
                payload['frp_server_addr'] = args.frp_server
                payload['frp_server_port'] = args.frp_port
                payload['frp_remote_port'] = args.frp_remote_port
                if args.frp_token:
                    payload['frp_token'] = args.frp_token

            _, accepted = client.request('POST', '/api/llm/runtime/start', json_body=payload)
            print(f"[Accepted] 目标 GPU={accepted.get('gpu')} 预设={args.preset or accepted.get('config', {}).get('preset_id')} 账号={accepted.get('colab_account')}")
            if args.no_wait:
                return 0

            last_msg = ''
            while True:
                _, st = client.request('GET', '/api/llm/runtime')
                state = st.get('state')
                msg = st.get('message') or ''
                line = f"[{state}] {msg}"
                if line != last_msg:
                    print(line, flush=True)
                    last_msg = line
                if state == 'ready':
                    print(f"[READY] gpu={st.get('actual_gpu') or st.get('gpu')} models={st.get('loaded_models')}")
                    break
                if state in {'off', 'error', 'disconnected', 'allocation_unknown'}:
                    print(f"[FAILED] state={state} error={st.get('error')}", file=sys.stderr)
                    return 1
                time.sleep(5)

        if args.smoke_test:
            _, mods = client.request('GET', '/api/llm/v1/models')
            model_ids = [m.get('id') for m in (mods.get('data') or []) if m.get('id')]
            if not model_ids:
                print('[SMOKE] /api/llm/v1/models 返回空列表', file=sys.stderr)
                return 1
            print(f"[SMOKE] 已加载模型：{model_ids}")
            res = client.stream_chat_smoke(model_ids[0])
            print(f"[SMOKE PASS] TTFT={res['ttft_s']}s 总耗时={res['total_s']}s 分片={res['chunks']} 输出={res['output']!r}")
            return 0

        if not any([args.preset, args.gpu, args.ctx, args.mode, args.smoke_test]):
            parser.print_help()
        return 0
    except Exception as exc:
        print(f'[Error] {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
