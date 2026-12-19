#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Thin cross-platform wrapper for the bundled PaddleOCR-VL OCR program.

它本身不做 OCR：统计文件、调用 bundled 主程序、透传进度、汇总成功/失败数。
Windows / macOS / Linux 共用同一套调用方式，不写入任何绝对路径。
"""

import sys

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# 本文件与主程序均使用 PEP 604 注解（如 `int | None`），运行时求值需要 3.10+。
# 该检查必须在后续 def 求值之前执行，否则会先抛 TypeError。
if sys.version_info < (3, 10):
    sys.exit(
        "错误：本脚本需要 Python 3.10 或更高版本，当前为 %d.%d.%d。请升级 Python 后重试。"
        % sys.version_info[:3]
    )

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Iterable


SKILL_ROOT = Path(__file__).resolve().parent.parent
TOOL_SCRIPT = SKILL_ROOT / "paddleocr_ocr.py"
CONFIG_FILE = SKILL_ROOT / "config.json"
CONFIG_EXAMPLE_FILE = SKILL_ROOT / "config.example.json"

SUPPORTED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".jpe", ".jfif",
    ".bmp", ".dib",
    ".tif", ".tiff",
    ".webp", ".heic", ".heif", ".avif",
    ".gif", ".ico", ".svg",
    ".pdf",
}
SUMMARY_RE = re.compile(r"处理完成: 成功 (\d+) 个，失败 (\d+) 个")
DETAIL_SUMMARY_RE = re.compile(
    r"处理完成: 成功 (\d+) 个，失败 (\d+) 个（提交成功 (\d+) 个，产出有效 (\d+) 个，空输出/无效 (\d+) 个）"
)
# 主程序每篇文档输出一行图片落盘统计，多文件时需累加
IMAGE_SUMMARY_RE = re.compile(r"图片落盘: 成功 (\d+) 张，缺失 (\d+) 张")
TOKEN_ENV_VAR = "PADDLEOCR_API_TOKEN"
HIGH_CONCURRENCY_WARN_THRESHOLD = 10


def is_eligible_file(path: Path) -> bool:
    return (
        path.is_file()
        and path.suffix.lower() in SUPPORTED_EXTENSIONS
        # 只排除 OCR 自己的输出（xxx_ocr.*），不误伤 my_ocr_report.pdf 这类源文件
        and not path.stem.endswith("_ocr")
    )


def is_in_output_image_dir(path: Path, root: Path) -> bool:
    """判断 path 是否落在本工具生成的 <源文件名>_imgs/ 目录里。

    图片默认落在源文件同级目录，重跑时若扫描父目录，上一轮的印章/图表会被当成
    新的输入图片再次提交，越跑任务越多。这里只看相对 root 的中间层级，
    因此显式传入 imgs 目录内的文件仍可正常处理。
    """
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    return any(part.endswith("_imgs") for part in parts[:-1])


def collect_files(paths: Iterable[str], recursive: bool) -> tuple[list[Path], list[Path]]:
    files: list[Path] = []
    missing: list[Path] = []

    for raw_path in paths:
        path = Path(raw_path).expanduser().resolve()
        if path.is_file():
            if is_eligible_file(path):
                files.append(path)
        elif path.is_dir():
            iterator = path.rglob("*") if recursive else path.glob("*")
            files.extend(
                item for item in iterator
                if is_eligible_file(item) and not is_in_output_image_dir(item, path)
            )
        else:
            missing.append(path)

    seen = set()
    unique_files = []
    for file_path in files:
        if file_path in seen:
            continue
        seen.add(file_path)
        unique_files.append(file_path)

    return unique_files, missing


def check_api_token() -> bool:
    """确认环境变量或 config.json 中已有非空 token；缺失时打印首次配置指引并返回 False。"""
    if os.environ.get(TOKEN_ENV_VAR, "").strip():
        print(f"Token 来源：环境变量 {TOKEN_ENV_VAR}")
        return True

    if not CONFIG_FILE.exists() and CONFIG_EXAMPLE_FILE.exists():
        shutil.copy2(CONFIG_EXAMPLE_FILE, CONFIG_FILE)

    if not CONFIG_FILE.exists():
        print(f"错误：缺少配置文件 {CONFIG_FILE}")
        print(f"请设置环境变量 {TOKEN_ENV_VAR}，或在 skill 根目录保留 config.json（含 api_url 与 token 字段）。")
        return False

    try:
        config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        print(f"错误：config.json 读取或解析失败：{e}")
        return False

    if not str(config.get("token", "")).strip():
        print("=" * 60)
        print("首次使用：需要先配置 PaddleOCR API Key")
        print("=" * 60)
        print("1. 打开 https://aistudio.baidu.com/paddleocr 并登录百度账号；")
        print("2. 在「令牌」页 https://aistudio.baidu.com/account/accessToken 创建并复制 Token；")
        print(f"3. 推荐方式：设置环境变量 {TOKEN_ENV_VAR}=<你的Token>；")
        print(f"   或将其填入 {CONFIG_FILE} 的 \"token\" 字段（保留双引号，api_url 保持不变）；")
        print("4. 在 WorkBuddy 中也可以直接把 Key 发给 Agent，由它代填。")
        print("")
        print("该接口有免费额度；如遇限流或队列满，可降 --concurrency 至 1 或切换 config.json 中的 model（1.5 ↔ 1.8）。")
        return False

    print("Token 来源：config.json")
    return True


def run_tool(
    paths: list[str],
    concurrency: int,
    recursive: bool,
    download_images: bool = True,
) -> tuple[int, dict[str, int] | None, int, int]:
    cmd = [
        sys.executable,
        str(TOOL_SCRIPT),
        *paths,
        "--concurrency",
        str(concurrency),
    ]
    if not recursive:
        cmd.append("--no-recursive")
    if not download_images:
        cmd.append("--no-images")

    # 主程序在导入时即创建 logs/ 目录。若 PYTHONPATH 指向沙箱 shim
    # （WorkBuddy 会注入），其 Path.mkdir 包装无视 exist_ok=True 并抛 FileExistsError。
    # 主程序只用标准库、不依赖 PYTHONPATH，故对子进程清空该项，
    # 从而三平台调用方式一致，无需 `env -u PYTHONPATH`。
    child_env = os.environ.copy()
    child_env.pop("PYTHONPATH", None)
    # 固定子进程输出为 UTF-8，避免 Windows 上按 cp936 解码导致中文乱码。
    child_env["PYTHONIOENCODING"] = "utf-8"

    process = subprocess.Popen(
        cmd,
        cwd=TOOL_SCRIPT.parent,
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    summary: dict[str, int] | None = None
    images_saved = 0
    images_missing = 0
    assert process.stdout is not None
    for line in process.stdout:
        print(line, end="")
        detail_match = DETAIL_SUMMARY_RE.search(line)
        if detail_match:
            summary = {
                "success": int(detail_match.group(1)),
                "failed": int(detail_match.group(2)),
                "submitted": int(detail_match.group(3)),
                "valid_output": int(detail_match.group(4)),
                "empty_output": int(detail_match.group(5)),
            }
            continue
        match = SUMMARY_RE.search(line)
        if match:
            summary = {
                "success": int(match.group(1)),
                "failed": int(match.group(2)),
            }
            continue
        image_match = IMAGE_SUMMARY_RE.search(line)
        if image_match:
            images_saved += int(image_match.group(1))
            images_missing += int(image_match.group(2))

    return process.wait(), summary, images_saved, images_missing


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the bundled PaddleOCR-VL program with status summaries."
    )
    parser.add_argument("paths", nargs="+", help="Files or folders to OCR")
    parser.add_argument("--concurrency", type=int, default=2, help="Concurrent files, default 2")
    parser.add_argument("--no-recursive", action="store_true", help="Do not recurse into folders")
    parser.add_argument("--dry-run", action="store_true", help="Only count eligible files")
    parser.add_argument(
        "--no-images",
        action="store_true",
        help="Do not download images; strip <img> tags from the Markdown",
    )
    args = parser.parse_args()

    if not TOOL_SCRIPT.exists():
        print(f"错误：找不到 PaddleOCR 主程序：{TOOL_SCRIPT}")
        return 1

    recursive = not args.no_recursive
    concurrency = max(1, args.concurrency)
    files, missing = collect_files(args.paths, recursive)

    print("=" * 60)
    print("PaddleOCR 任务准备")
    print("=" * 60)
    print(f"识别到可处理文件：{len(files)} 个")
    print(f"并发数：{concurrency}")
    if concurrency >= HIGH_CONCURRENCY_WARN_THRESHOLD:
        print(
            f"警告：并发数 {concurrency} >= {HIGH_CONCURRENCY_WARN_THRESHOLD}，"
            "可能触发限流或排队失败（PaddleOCR Issue #16864 实测 15 并发报错）；推荐 --concurrency 1 或 2。"
        )
    if missing:
        print(f"不存在的路径：{len(missing)} 个")
        for path in missing:
            print(f"  - {path}")

    if args.dry_run:
        print("dry-run：未调用 OCR。")
        return 0 if files and not missing else 1

    if not files:
        print("没有可处理文件，已停止。")
        return 1

    # 真实调用前才校验 token：--dry-run 只统计文件，不需要 Key。
    if not check_api_token():
        return 1

    download_images = not args.no_images
    code, summary, images_saved, images_missing = run_tool(
        args.paths, concurrency, recursive, download_images
    )

    print("=" * 60)
    print("PaddleOCR 任务结束")
    print("=" * 60)
    if summary is None:
        print("未能从主程序日志中读取成功/失败数量。")
        print(f"主程序退出码：{code}")
    elif "submitted" in summary:
        print(f"提交成功：{summary['submitted']} 个")
        print(f"产出有效：{summary['valid_output']} 个")
        print(f"空输出/无效：{summary['empty_output']} 个（已计入失败）")
        print(f"识别失败：{summary['failed']} 个")
    else:
        print(f"识别成功：{summary['success']} 个")
        print(f"识别失败：{summary['failed']} 个")
    print("输出位置：每个源文件旁边的 *_ocr.md")
    if images_saved or images_missing:
        print(f"图片落盘：成功 {images_saved} 张，缺失 {images_missing} 张")
        if images_missing:
            print("  缺失的图片已在 Markdown 中替换为 [图片缺失: 文件名] 占位，不会出现裂图。")
        if images_saved:
            print("  图片目录与 md 同级，形如 <源文件名>_imgs/，转发时需与 md 一并提供。")

    return code


if __name__ == "__main__":
    raise SystemExit(main())
