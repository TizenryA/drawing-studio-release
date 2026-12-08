#!/usr/bin/env python3
"""Drawing Studio Universal Drive Model Downloader CLI (image + video + LLM, stdlib-only)."""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deploy_llm import StudioClient  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='Drawing Studio v1.1.0 模型直传 Google Drive 命令行工具（支持生图 / 视频 / SeedVR2 / LLM）',
    )
    p.add_argument('--base-url', default=os.environ.get('DRAWING_URL', 'http://127.0.0.1:8790'), help='Drawing Studio 服务地址')
    p.add_argument('--api-key', default=os.environ.get('DRAWING_API_KEY', ''), help='Bearer API Key (或设 DRAWING_API_KEY)')
    p.add_argument('--password', default=os.environ.get('DRAWING_PASSWORD', ''), help='管理员密码 Cookie 登录 (或设 DRAWING_PASSWORD)')

    p.add_argument('--list-catalog', action='store_true', help='列出所有官方收录模型、一键套装及 Drive 入库状态')
    p.add_argument('--pack', help='下载官方套装 ID（如 moss-sft / h3-int8 / seedvr2-balanced / qwen4-l4-ninfer / essay-humanizer-v2）')
    p.add_argument('--workflow', help='下载指定工作流当前缺失的所有模型（workflow_id）')
    p.add_argument('--catalog', help='按逗号分隔的目录模型 ID 批量下载')
    p.add_argument('--url', help='自定义 HuggingFace / Civitai / HTTPS 直链')
    p.add_argument('--hf', help='自定义 HF 文件：<owner/repo>:<repo_path>（可选追加 @revision）')
    p.add_argument('--kind', help='目标 Drive 子目录（如 diffusion_models / loras / text_encoders / vae / seedvr2 / llm）')
    p.add_argument('--filename', help='保存文件名（含扩展名）')
    p.add_argument('--mode', choices=['auto', 'server', 'colab'], default='auto', help='传输模式：auto / server（零盘直传 0 CU） / colab（机房极速）')
    p.add_argument('--hf-mirror', action='store_true', help='使用 hf-mirror.com 镜像加速下载')
    p.add_argument('--hf-token', default=os.environ.get('HF_TOKEN', ''), help='Hugging Face Token（仅当次生效，不落盘）')
    p.add_argument('--civitai-token', default=os.environ.get('CIVITAI_TOKEN', ''), help='Civitai Token（仅当次生效，不落盘）')
    p.add_argument('--no-gpu-cache', action='store_true', help='Colab 模式下仅传至 Drive，不同时写入 ComfyUI 目录')
    p.add_argument('--wait', action='store_true', help='持续打印进度并等待所有加入队列的任务完成')
    return p


def _fmt_mb(n: int | float) -> str:
    return f'{(float(n or 0) / (1024 * 1024)):.1f} MB'


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    client = StudioClient(args.base_url, api_key=args.api_key, password=args.password)

    try:
        client.login_if_needed()

        if args.list_catalog:
            _, cat = client.request('GET', '/api/models/catalog')
            print('=== 官方一键套装 (Packs) ===')
            for p in cat.get('packs') or []:
                print(f"  {p['id']:<22} [{p['category']:<5}] 缺 {p.get('missing_count', 0)}/{len(p.get('model_ids', []))} ({p.get('total_gb', 0)} GB) - {p['name']}")
            print('\n=== 收录模型目录 (Models) ===')
            for m in cat.get('models') or []:
                mark = '已入库' if m.get('installed') else '未下载'
                print(f"  {m['id']:<34} [{mark}] {m['kind']:<18} {m.get('approx_gb', 0):<5}GB  {m['filename']}")
            return 0

        body: dict = {
            'mode': args.mode,
            'use_hf_mirror': bool(args.hf_mirror),
            'also_cache_gpu': not bool(args.no_gpu_cache),
        }
        if args.hf_token:
            body['hf_token'] = args.hf_token
        if args.civitai_token:
            body['civitai_token'] = args.civitai_token
        if args.pack:
            body['pack_id'] = args.pack
        if args.workflow:
            body['workflow_id'] = args.workflow
        if args.catalog:
            body['catalog_ids'] = [x.strip() for x in args.catalog.split(',') if x.strip()]
        if args.url:
            body['url'] = args.url
        if args.hf:
            raw_hf = args.hf.strip()
            if ':' not in raw_hf:
                print('[Error] --hf 格式应为 owner/repo:path/to/file.safetensors[@rev]', file=sys.stderr)
                return 2
            repo_part, path_part = raw_hf.split(':', 1)
            rev = 'main'
            if '@' in path_part:
                path_part, rev = path_part.rsplit('@', 1)
            body['repo_id'] = repo_part.strip()
            body['repo_path'] = path_part.strip()
            body['revision'] = rev.strip()
        if args.kind:
            body['kind'] = args.kind
        if args.filename:
            body['filename'] = args.filename

        if not any(body.get(k) for k in ('pack_id', 'workflow_id', 'catalog_ids', 'url', 'repo_id')):
            parser.print_help()
            return 0

        _, res = client.request('POST', '/api/models/downloads', json_body=body)
        jobs = res.get('jobs') or []
        manual = res.get('manual') or []
        for j in jobs:
            print(f"[Enqueued] {j['id']} | {j['mode']} | {j['kind']}/{j['filename']}")
        for m in manual:
            print(f"[Manual] {m['kind']}/{m['filename']}: {m.get('hint')}")

        if not args.wait or not jobs:
            return 0

        target_ids = {j['id'] for j in jobs}
        while True:
            _, dl = client.request('GET', '/api/models/downloads')
            cur = [j for j in (dl.get('jobs') or []) if j.get('id') in target_ids]
            active = [j for j in cur if j.get('status') in {'queued', 'probing', 'downloading', 'uploading'}]
            lines = []
            for j in cur:
                spd = f"{(j.get('speed_bps', 0) / (1024 * 1024)):.1f} MB/s" if j.get('speed_bps') else ''
                lines.append(
                    f"  {j['filename']} [{j['status']}] {j.get('progress', 0):.1f}% "
                    f"({_fmt_mb(j.get('downloaded_bytes', 0))}/{_fmt_mb(j.get('total_bytes', 0))}) {spd}"
                )
            print('\n'.join(lines), flush=True)
            if not active:
                failed = [j for j in cur if j.get('status') == 'error']
                if failed:
                    for fj in failed:
                        print(f"[ERROR] {fj['filename']}: {fj.get('error')}", file=sys.stderr)
                    return 1
                print('[DONE] 所有下载任务已进入 Google Drive 索引。')
                return 0
            time.sleep(2.5)
    except Exception as exc:
        print(f'[Error] {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
