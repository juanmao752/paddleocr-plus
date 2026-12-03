#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PaddleOCR-VL command-line tool (Windows / macOS / Linux).

It sends PDF/image files to the PaddleOCR-VL API and writes Markdown results
next to the original files.
"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
from datetime import datetime
import mimetypes
import re
import shutil
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


TOOL_DIR = Path(__file__).resolve().parent
CONFIG_FILE = TOOL_DIR / "config.json"
CONFIG_EXAMPLE_FILE = TOOL_DIR / "config.example.json"
LOG_DIR = TOOL_DIR / "logs"

SUPPORTED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".jpe", ".jfif",
    ".bmp", ".dib",
    ".tif", ".tiff",
    ".webp", ".heic", ".heif", ".avif",
    ".gif", ".ico", ".svg",
    ".pdf",
}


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


API_PARAMS = {
    "useDocOrientationClassify": False,
    "useDocUnwarping": False,
    "useChartRecognition": False,
    "visualize": False,
}

REQUEST_TIMEOUT = 300
POLL_INTERVAL_SECONDS = 5
MAX_POLL_SECONDS = 1800
DEFAULT_ASYNC_MODEL = "PaddleOCR-VL-1.5"
DEFAULT_CONCURRENCY = 2

# 匹配 Markdown 里的 <img ...> 标签：图片落盘失败时降级为占位文字，--no-images 时整体剥离
IMG_TAG_RE = re.compile(r"<img\b[^>]*?/?>", re.IGNORECASE)


def setup_logger() -> logging.Logger:
    LOG_DIR.mkdir(exist_ok=True)
    log_file = LOG_DIR / f"paddleocr_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    logger = logging.getLogger("paddleocr")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    return logger


logger = setup_logger()


def load_config() -> Dict[str, str]:
    if not CONFIG_FILE.exists() and CONFIG_EXAMPLE_FILE.exists():
        shutil.copy2(CONFIG_EXAMPLE_FILE, CONFIG_FILE)

    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"配置文件不存在: {CONFIG_FILE}")

    with CONFIG_FILE.open("r", encoding="utf-8") as f:
        config = json.load(f)

    api_url = config.get("api_url")
    token = config.get("token")
    if not api_url or not token:
        raise ValueError(
            "config.json 中缺少 api_url 或 token。\n"
            "首次使用请先到 https://aistudio.baidu.com/paddleocr 申请免费的 API key，"
            "把 key 发给 Agent，由 Agent 将其填入本 skill 目录下 config.json 的 \"token\" 字段。"
        )

    return config


class PaddleOCRProcessor:
    def __init__(self, config: Dict[str, str]):
        self.api_url = config["api_url"]
        self.token = config["token"]
        self.model = config.get("model") or DEFAULT_ASYNC_MODEL
        # 由 --no-images 控制：False 时不下载图片，并移除正文中的图片标签
        self.download_images = True
        logger.info("初始化处理器，API: %s", self.api_url)

    @staticmethod
    def is_supported_file(file_path: Path) -> bool:
        return file_path.suffix.lower() in SUPPORTED_EXTENSIONS

    @staticmethod
    def get_file_type(file_path: Path) -> int:
        return 0 if file_path.suffix.lower() == ".pdf" else 1

    @staticmethod
    def encode_file_to_base64(file_path: Path) -> str:
        with file_path.open("rb") as f:
            return base64.b64encode(f.read()).decode("ascii")

    def call_api(self, payload: Dict) -> Optional[Dict]:
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            self.api_url,
            data=body,
            headers={
                "Authorization": f"token {self.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as e:
            logger.error("HTTP错误: %s", e.code)
            try:
                logger.error(e.read().decode("utf-8", errors="replace"))
            except Exception:
                pass
            return None
        except URLError as e:
            logger.error("网络请求失败: %s", e.reason)
            return None
        except TimeoutError:
            logger.error("请求超时")
            return None

        try:
            return json.loads(response_body)
        except json.JSONDecodeError:
            logger.error("API 返回内容不是有效 JSON")
            return None

    def is_async_jobs_api(self) -> bool:
        return "/api/v2/ocr/jobs" in self.api_url

    @staticmethod
    def build_multipart_form(fields: Dict[str, str], file_path: Path) -> tuple[bytes, str]:
        boundary = f"----PaddleOCRBoundary{int(time.time() * 1000)}"
        chunks: List[bytes] = []

        for name, value in fields.items():
            chunks.extend([
                f"--{boundary}\r\n".encode("utf-8"),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"),
                str(value).encode("utf-8"),
                b"\r\n",
            ])

        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        chunks.extend([
            f"--{boundary}\r\n".encode("utf-8"),
            f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'.encode("utf-8"),
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
            file_path.read_bytes(),
            b"\r\n",
            f"--{boundary}--\r\n".encode("utf-8"),
        ])

        return b"".join(chunks), boundary

    def open_json_request(
        self,
        url: str,
        method: str = "GET",
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Optional[Dict]:
        request = Request(url, data=body, headers=headers or {}, method=method)
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as e:
            logger.error("HTTP错误: %s", e.code)
            try:
                logger.error(e.read().decode("utf-8", errors="replace"))
            except Exception:
                pass
            return None
        except URLError as e:
            logger.error("网络请求失败: %s", e.reason)
            return None
        except TimeoutError:
            logger.error("请求超时")
            return None

        try:
            return json.loads(response_body)
        except json.JSONDecodeError:
            logger.error("API 返回内容不是有效 JSON")
            return None

    def submit_async_job(self, file_path: Path) -> Optional[str]:
        optional_payload = {
            "useDocOrientationClassify": False,
            "useDocUnwarping": False,
            "useChartRecognition": False,
        }
        fields = {
            "model": self.model,
            "optionalPayload": json.dumps(optional_payload),
        }
        body, boundary = self.build_multipart_form(fields, file_path)
        headers = {
            "Authorization": f"bearer {self.token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }

        logger.info("提交异步解析任务，模型: %s", self.model)
        response = self.open_json_request(self.api_url, method="POST", body=body, headers=headers)
        if not response:
            return None

        if response.get("code") != 0:
            logger.error("提交任务失败: %s", response.get("msg"))
            return None

        job_id = response.get("data", {}).get("jobId")
        if not job_id:
            logger.error("提交任务成功但未返回 jobId")
            return None

        logger.info("任务已提交: %s", job_id)
        return job_id

    def poll_async_job(self, job_id: str) -> Optional[Dict]:
        headers = {
            "Authorization": f"bearer {self.token}",
            "Content-Type": "application/json",
        }
        deadline = time.time() + MAX_POLL_SECONDS

        while time.time() < deadline:
            response = self.open_json_request(f"{self.api_url.rstrip('/')}/{job_id}", headers=headers)
            if not response:
                return None

            if response.get("code") != 0:
                logger.error("查询任务失败: %s", response.get("msg"))
                return None

            data = response.get("data", {})
            state = data.get("state")
            if state == "done":
                progress = data.get("extractProgress", {})
                logger.info("任务完成，已解析页数: %s", progress.get("extractedPages", "未知"))
                return data

            if state == "failed":
                logger.error("任务解析失败: %s", data.get("errorMsg"))
                return None

            progress = data.get("extractProgress", {})
            total_pages = progress.get("totalPages")
            extracted_pages = progress.get("extractedPages")
            if total_pages or extracted_pages:
                logger.info("任务%s，进度: %s/%s 页", state, extracted_pages or 0, total_pages or "?")
            else:
                logger.info("任务%s，等待结果...", state)
            time.sleep(POLL_INTERVAL_SECONDS)

        logger.error("等待任务结果超时")
        return None

    def download_text(self, url: str) -> Optional[str]:
        try:
            with urlopen(url, timeout=REQUEST_TIMEOUT) as response:
                return response.read().decode("utf-8")
        except Exception as e:
            logger.error("下载结果失败: %s", e)
            return None

    def download_bytes(self, url: str) -> Optional[bytes]:
        """下载图片等二进制资源；失败返回 None，由调用方汇总计数。"""
        try:
            with urlopen(url, timeout=REQUEST_TIMEOUT) as response:
                return response.read()
        except Exception as e:
            logger.debug("下载资源失败 %s: %s", url, e)
            return None

    def async_data_to_result(self, data: Dict) -> Optional[Dict]:
        """解析异步任务结果。

        优先取 jsonUrl：只有 jsonl 里的 layoutParsingResults[].markdown 同时带有
        text 与 images（图片相对路径 -> 可下载 URL），markdownUrl 指向的则是纯文本
        Markdown，正文里的 <img src="imgs/..."> 会全部变成死链。
        """
        result_url = data.get("resultUrl", {})
        json_url = result_url.get("jsonUrl")

        if json_url:
            jsonl_text = self.download_text(json_url)
            if jsonl_text is not None:
                layout_results = []
                for line in jsonl_text.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        line_result = json.loads(line).get("result", {})
                    except json.JSONDecodeError:
                        logger.warning("跳过无法解析的 JSONL 行")
                        continue
                    layout_results.extend(line_result.get("layoutParsingResults", []))

                if layout_results:
                    return {"result": {"layoutParsingResults": layout_results}}
                logger.warning("jsonl 中没有 layoutParsingResults，退回 markdownUrl")

        markdown_url = result_url.get("markdownUrl")
        if markdown_url:
            markdown_text = self.download_text(markdown_url)
            if markdown_text is not None:
                logger.warning("仅取得纯文本 Markdown，本次结果不含图片，正文图片引用将被移除")
                return {"result": {"layoutParsingResults": [{"markdown": {"text": markdown_text}}]}}

        logger.error("任务完成但没有可用的 jsonUrl 或 markdownUrl")
        return None

    def process_async_file(self, file_path: Path) -> Optional[Dict]:
        job_id = self.submit_async_job(file_path)
        if not job_id:
            return None

        data = self.poll_async_job(job_id)
        if not data:
            return None

        return self.async_data_to_result(data)

    def process_file(self, file_path: Path) -> Optional[Dict]:
        if not file_path.exists():
            logger.error("文件不存在: %s", file_path)
            return None

        if not file_path.is_file():
            logger.warning("不是文件，跳过: %s", file_path)
            return None

        if not self.is_supported_file(file_path):
            logger.warning("不支持的格式: %s", file_path.name)
            return None

        if file_path.stem.endswith("_ocr"):
            logger.info("跳过已处理的文件: %s", file_path.name)
            return None

        file_size_kb = file_path.stat().st_size / 1024
        logger.info("处理: %s (%.1f KB)", file_path.name, file_size_kb)

        if self.is_async_jobs_api():
            return self.process_async_file(file_path)

        try:
            file_data = self.encode_file_to_base64(file_path)
        except Exception as e:
            logger.error("文件编码失败: %s", e)
            return None

        payload = {
            "file": file_data,
            "fileType": self.get_file_type(file_path),
            **API_PARAMS,
        }

        logger.info("发送API请求...")
        result = self.call_api(payload)
        if not result:
            return None

        if result.get("errorCode") != 0:
            logger.error("API错误: %s", result.get("errorMsg"))
            return None

        layout_results = result.get("result", {}).get("layoutParsingResults", [])
        logger.info("成功处理 %s 页", len(layout_results))
        return result

    def save_markdown(
        self,
        result: Dict,
        output_path: Path,
        image_dir_name: Optional[str] = None,
        download_images: bool = True,
    ) -> None:
        """写出 Markdown，并把 markdown.images 中的图片落盘到同目录下的图片子目录。"""
        layout_results = result.get("result", {}).get("layoutParsingResults", [])
        all_markdown: List[str] = []
        images: Dict[str, str] = {}

        for i, page_result in enumerate(layout_results, 1):
            markdown_node = page_result.get("markdown", {}) or {}
            markdown_text = markdown_node.get("text", "")
            page_images = markdown_node.get("images") or {}
            if isinstance(page_images, dict):
                images.update({
                    key: value for key, value in page_images.items()
                    if isinstance(key, str) and isinstance(value, str)
                })
            if len(layout_results) > 1:
                all_markdown.append(f"\n\n---\n\n## 第 {i} 页\n\n{markdown_text}")
            else:
                all_markdown.append(markdown_text)

        text = "".join(all_markdown)
        dir_name = image_dir_name or f"{output_path.stem}_imgs"

        if not images:
            # 例如走上了纯文本 markdownUrl 分支：正文里的 <img> 必然指向不存在的文件，
            # 直接剥离，避免下游转 Word/PDF 时出现裂图。
            found = len(IMG_TAG_RE.findall(text))
            if found:
                text = IMG_TAG_RE.sub("", text)
                logger.warning("结果不含图片映射，已移除 %s 处无法解析的图片引用", found)
        elif not download_images:
            found = len(IMG_TAG_RE.findall(text))
            text = IMG_TAG_RE.sub("", text)
            logger.info("已按 --no-images 移除 %s 处图片引用", found)
        else:
            text = self._materialize_images(text, images, output_path.parent, dir_name)

        output_path.write_text(text, encoding="utf-8")
        logger.info("已保存: %s", output_path)

    def _materialize_images(
        self,
        text: str,
        images: Dict[str, str],
        output_dir: Path,
        dir_name: str,
    ) -> str:
        """按 images 的 key 下载图片到 output_dir/dir_name，并改写正文中的相对路径。

        下载失败的图片，其 <img> 标签整体替换为 [图片缺失: 文件名] 占位文字，
        保证转换后是一行可读提示而不是裂图。
        """
        img_root = output_dir / dir_name
        saved: List[str] = []
        missing: List[str] = []

        for rel_path, url in images.items():
            filename = Path(rel_path).name
            if not filename:
                missing.append(rel_path)
                continue
            data = self.download_bytes(url)
            if data is None:
                missing.append(rel_path)
                continue
            img_root.mkdir(parents=True, exist_ok=True)
            (img_root / filename).write_bytes(data)
            saved.append(rel_path)

        for rel_path in saved:
            filename = Path(rel_path).name
            text = text.replace(f'src="{rel_path}"', f'src="{dir_name}/{filename}"')

        for rel_path in missing:
            filename = Path(rel_path).name or rel_path
            pattern = re.compile(
                r'<img\b[^>]*?\bsrc="' + re.escape(rel_path) + r'"[^>]*?/?>',
                re.IGNORECASE,
            )
            text = pattern.sub(f"[图片缺失: {filename}]", text)

        logger.info(
            "图片落盘: 成功 %s 张，缺失 %s 张 -> %s",
            len(saved),
            len(missing),
            str(img_root) if saved else "（无图片写入，未创建目录）",
        )
        return text

    def process_and_save(self, file_path: Path, output_suffix: str = "_ocr") -> bool:
        result = self.process_file(file_path)
        if result is None:
            return False

        output_path = file_path.parent / f"{file_path.stem}{output_suffix}.md"
        self.save_markdown(
            result,
            output_path,
            image_dir_name=f"{file_path.stem}_imgs",
            download_images=self.download_images,
        )
        return True

    def collect_files(self, directory: Path, recursive: bool) -> List[Path]:
        iterator = directory.rglob("*") if recursive else directory.glob("*")
        return [
            item for item in iterator
            if item.is_file()
            and self.is_supported_file(item)
            and not item.stem.endswith("_ocr")
            and not is_in_output_image_dir(item, directory)
        ]

    def process_files(self, files: List[Path], concurrency: int = DEFAULT_CONCURRENCY) -> Dict[str, int]:
        stats = {"success": 0, "failed": 0, "skipped": 0}
        if not files:
            logger.info("未找到可处理的文件")
            return stats

        worker_count = max(1, min(concurrency, len(files)))
        logger.info("找到 %s 个文件，并发数: %s", len(files), worker_count)

        if worker_count == 1:
            for i, file_path in enumerate(files, 1):
                logger.info("[%s/%s] 处理: %s", i, len(files), file_path)
                if self.process_and_save(file_path):
                    stats["success"] += 1
                else:
                    stats["failed"] += 1
            return stats

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = {
                executor.submit(self.process_and_save, file_path): file_path
                for file_path in files
            }
            for i, future in enumerate(as_completed(futures), 1):
                file_path = futures[future]
                try:
                    success = future.result()
                except Exception as e:
                    logger.exception("处理异常: %s (%s)", file_path, e)
                    success = False

                if success:
                    stats["success"] += 1
                    logger.info("[%s/%s] 完成: %s", i, len(files), file_path)
                else:
                    stats["failed"] += 1
                    logger.error("[%s/%s] 失败: %s", i, len(files), file_path)

        return stats

    def process_directory(
        self,
        directory: Path,
        recursive: bool = True,
        concurrency: int = DEFAULT_CONCURRENCY,
    ) -> Dict[str, int]:
        if not directory.exists() or not directory.is_dir():
            logger.error("无效的目录: %s", directory)
            return {"success": 0, "failed": 0, "skipped": 0}

        files = self.collect_files(directory, recursive)
        return self.process_files(files, concurrency=concurrency)


def collect_targets(
    processor: PaddleOCRProcessor,
    raw_paths: List[str],
    recursive: bool,
) -> tuple[List[Path], int]:
    files: List[Path] = []
    failed = 0

    for raw_path in raw_paths:
        target = Path(raw_path).expanduser().resolve()
        if target.is_file():
            if processor.is_supported_file(target) and not target.stem.endswith("_ocr"):
                files.append(target)
            else:
                logger.warning("跳过不支持或已处理的文件: %s", target)
        elif target.is_dir():
            files.extend(processor.collect_files(target, recursive))
        else:
            logger.error("路径不存在: %s", target)
            failed += 1

    seen = set()
    unique_files = []
    for file_path in files:
        if file_path in seen:
            continue
        seen.add(file_path)
        unique_files.append(file_path)

    return unique_files, failed


def process_path(
    processor: PaddleOCRProcessor,
    target: Path,
    recursive: bool,
    concurrency: int,
) -> bool:
    if target.is_file():
        return processor.process_and_save(target)

    if target.is_dir():
        stats = processor.process_directory(target, recursive=recursive, concurrency=concurrency)
        total = stats["success"] + stats["failed"]
        logger.info("处理完成: 成功 %s 个，失败 %s 个", stats["success"], stats["failed"])
        return total > 0 and stats["failed"] == 0

    logger.error("路径不存在: %s", target)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="PaddleOCR-VL 文档处理工具（Windows / macOS / Linux）")
    parser.add_argument("paths", nargs="+", help="文件或文件夹路径")
    parser.add_argument("--no-recursive", action="store_true", help="不递归处理子目录")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help=f"同时处理的文件数，默认 {DEFAULT_CONCURRENCY}",
    )
    parser.add_argument(
        "--no-images",
        action="store_true",
        help="不下载图片，并移除 Markdown 中的图片标签",
    )
    args = parser.parse_args()

    try:
        config = load_config()
    except Exception as e:
        logger.error("%s", e)
        return 1

    processor = PaddleOCRProcessor(config)
    processor.download_images = not args.no_images
    recursive = not args.no_recursive
    concurrency = max(1, args.concurrency)

    files, pre_failed = collect_targets(processor, args.paths, recursive)
    stats = processor.process_files(files, concurrency=concurrency)
    stats["failed"] += pre_failed

    total = stats["success"] + stats["failed"]
    logger.info("处理完成: 成功 %s 个，失败 %s 个", stats["success"], stats["failed"])

    return 0 if total > 0 and stats["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
