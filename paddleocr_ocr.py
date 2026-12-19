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
import os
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
DEFAULT_ASYNC_MODEL = "PaddleOCR-VL-1.8"
DEFAULT_CONCURRENCY = 2
HIGH_CONCURRENCY_WARN_THRESHOLD = 10
TOKEN_ENV_VAR = "PADDLEOCR_API_TOKEN"
SUBMIT_RETRY_DELAYS = (2, 4, 8, 16, 32)
POLL_MAX_TRANSIENT_ERRORS = 3
MIN_VALID_CONTENT_CHARS = 1

# 匹配 Markdown 里的 <img ...> 标签：图片落盘失败时降级为占位文字，--no-images 时整体剥离
IMG_TAG_RE = re.compile(r"<img\b[^>]*?/?>", re.IGNORECASE)
# 匹配本工具拼接多页时插入的分页标题，用于校验有效正文字符数
PAGE_HEADER_RE = re.compile(r"(?m)^\s*(?:---|##\s*第\s*\d+\s*页)\s*$")
QUOTA_MSG_KEYWORDS = (
    "每日",
    "单日",
    "配额",
    "页数上限",
    "最大页数",
    "超过上限",
    "已达上限",
    "daily",
    "quota",
    "maximum daily",
)


def extract_api_error(data: Optional[Dict]) -> tuple[Optional[int], str]:
    """同时兼容异步接口 (code/msg) 与同步接口 (errorCode/errorMsg) 的错误字段。"""
    if not isinstance(data, dict):
        return None, ""
    raw_code = data.get("code")
    if raw_code is None:
        raw_code = data.get("errorCode")
    api_code: Optional[int] = None
    if isinstance(raw_code, int):
        api_code = raw_code
    elif isinstance(raw_code, str) and raw_code.strip().lstrip("-").isdigit():
        api_code = int(raw_code.strip())
    msg = data.get("msg")
    if msg is None:
        msg = data.get("errorMsg")
    return api_code, str(msg or "").strip()


def classify_api_error(
    http_status: Optional[int],
    api_code: Optional[int],
    api_msg: str,
    model: str = DEFAULT_ASYNC_MODEL,
) -> tuple[str, bool, str]:
    """将 HTTP 状态码与业务错误码分类为 (category, retryable, readable_message)。"""
    msg_lower = api_msg.lower()
    is_quota_msg = any(kw in msg_lower for kw in QUOTA_MSG_KEYWORDS)
    detail = f"HTTP={http_status}, code={api_code}, msg={api_msg or '无'}"

    # 1. 配额超限：退避无效，必须先于 403/429 通用分支判断
    if api_code == 12001 or (
        api_code != 12002
        and (http_status == 429 or api_code == 429)
        and is_quota_msg
    ):
        return (
            "quota_exceeded",
            False,
            f"每日解析配额已超限（退避重试无效），建议切换模型（如 PaddleOCR-VL-1.5 / 1.8）或次日再试/申请提额 [{detail}]",
        )

    # 2. 提交队列已满（实测异步接口返回 HTTP 400 + code 10010；同步探测可能返回 HTTP 503 + errorCode 10010）
    if api_code == 10010 or "队列已满" in api_msg:
        return (
            "queue_full",
            True,
            f"模型 {model} 任务提交队列已满（服务端按模型分队列）；若重试仍满，请优先在 config.json 切换 model（如 PaddleOCR-VL-1.5 ↔ PaddleOCR-VL-1.8）或降低并发 [{detail}]",
        )

    # 3. 请求频率过高 / 限流
    if api_code == 12002 or http_status == 429 or api_code == 429:
        return (
            "rate_limited",
            True,
            f"触发请求频率限制（429）；建议将 --concurrency 降至 1～2；若持续失败请排查是否触及单日配额 [{detail}]",
        )

    # 4. 服务繁忙
    if http_status == 503 or api_code == 503:
        return (
            "service_busy",
            True,
            f"服务端当前请求过多/暂时繁忙（503），将自动退避重试 [{detail}]",
        )

    # 5. Token 鉴权失败（已在 12001 配额超限之后判断）
    if http_status in (401, 403) or api_code in (401, 403):
        return (
            "auth_error",
            False,
            f"Token 无效或鉴权失败，请检查环境变量 {TOKEN_ENV_VAR} 或 config.json 中的 token 与 api_url 是否匹配 [{detail}]",
        )

    # 6. 文件过大 / 页数超限
    if http_status == 413 or api_code in (413, 10003, 10006):
        return (
            "file_too_large",
            False,
            f"文件体积或页数超出接口限制（异步本地文件 ≤50MB、单文件建议/上限 ≤1000 页），请拆分或压缩后重试 [{detail}]",
        )

    # 7. 网关超时
    if http_status == 504 or api_code == 504:
        return (
            "gateway_timeout",
            False,
            f"网关超时（504），请稍后重试或拆分大文件 [{detail}]",
        )

    # 8. 模型参数错误
    if api_code == 10007:
        return (
            "invalid_model",
            False,
            f"模型参数错误，请检查 config.json 的 model 字段（当前: {model}） [{detail}]",
        )

    # 9. 其他请求参数或文件无效
    if http_status == 422 or api_code in (10001, 10002, 10004, 10005, 10008, 10009):
        return (
            "invalid_request",
            False,
            f"请求参数或输入文件无效，请检查文件是否为空、格式是否受支持或参数是否正确 [{detail}]",
        )

    # 10. 服务端内部错误
    if http_status == 500 or api_code == 500:
        return (
            "server_error",
            False,
            f"服务端内部错误（500），请稍后重试；若频繁出现请联系 PaddleOCR 官方人员 [{detail}]",
        )

    return (
        "unknown_error",
        False,
        f"接口请求失败 [{detail}]",
    )


def count_effective_chars(markdown_text: str) -> int:
    """去除分页标题与所有空白字符后的有效正文字符数。"""
    stripped = PAGE_HEADER_RE.sub("", markdown_text)
    return len("".join(stripped.split()))


def validate_markdown_output(output_path: Path, markdown_text: str) -> tuple[bool, int, int]:
    """校验生成的 Markdown 文件非空且包含有效正文字符。"""
    if not output_path.exists():
        return False, 0, 0
    file_bytes = output_path.stat().st_size
    effective_chars = count_effective_chars(markdown_text)
    is_valid = file_bytes > 0 and effective_chars >= MIN_VALID_CONTENT_CHARS
    return is_valid, file_bytes, effective_chars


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
    env_token = os.environ.get(TOKEN_ENV_VAR, "").strip()
    if env_token:
        config["token"] = env_token
        config["_token_source"] = f"env:{TOKEN_ENV_VAR}"
    else:
        config["_token_source"] = "config.json"

    token = str(config.get("token", "")).strip()
    if not api_url or not token:
        raise ValueError(
            "缺少 api_url 或 token。\n"
            f"请设置环境变量 {TOKEN_ENV_VAR}，或到 https://aistudio.baidu.com/paddleocr 申请免费的 API key，"
            "填入本 skill 目录下 config.json 的 \"token\" 字段。"
        )
    config["token"] = token

    return config


class PaddleOCRProcessor:
    def __init__(self, config: Dict[str, str]):
        self.api_url = config["api_url"]
        self.token = config["token"]
        self.token_source = config.get("_token_source", "config.json")
        self.model = str(config.get("model") or DEFAULT_ASYNC_MODEL).strip() or DEFAULT_ASYNC_MODEL
        self.retry_delays = SUBMIT_RETRY_DELAYS
        # 由 --no-images 控制：False 时不下载图片，并移除正文中的图片标签
        self.download_images = True
        logger.info(
            "初始化处理器，API: %s，模型: %s，Token来源: %s",
            self.api_url,
            self.model,
            self.token_source,
        )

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

    def _request_json(
        self,
        url: str,
        method: str = "GET",
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> tuple[Optional[int], Optional[Dict], Optional[str]]:
        """发送 HTTP 请求并返回 (http_status, json_body, raw_error_text)。

        与直接返回 None 不同，HTTPError 会保留状态码和解析后的 JSON 错误体，
        便于上层区分 10010 队列满、12001 配额超限、12002 限流等业务错误。
        """
        request = Request(url, data=body, headers=headers or {}, method=method)
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                status = getattr(response, "status", None)
                if status is None and hasattr(response, "getcode"):
                    status = response.getcode()
                response_body = response.read().decode("utf-8", errors="replace")
        except HTTPError as e:
            raw_text = ""
            try:
                raw_text = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            parsed: Optional[Dict] = None
            if raw_text:
                try:
                    candidate = json.loads(raw_text)
                    if isinstance(candidate, dict):
                        parsed = candidate
                except json.JSONDecodeError:
                    parsed = None
            return e.code, parsed, raw_text
        except URLError as e:
            return None, None, f"网络请求失败: {e.reason}"
        except TimeoutError:
            return None, None, "请求超时"

        try:
            parsed = json.loads(response_body)
        except json.JSONDecodeError:
            return status, None, "API 返回内容不是有效 JSON"
        if not isinstance(parsed, dict):
            return status, None, "API 返回内容不是 JSON 对象"
        return status, parsed, None

    def call_api(self, payload: Dict) -> Optional[Dict]:
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Authorization": f"token {self.token}",
            "Content-Type": "application/json",
        }
        max_retries = len(self.retry_delays)
        for attempt in range(max_retries + 1):
            status, response, raw_err = self._request_json(
                self.api_url,
                method="POST",
                body=body,
                headers=headers,
            )
            if response is not None:
                api_code, api_msg = extract_api_error(response)
                if (status is None or 200 <= status < 300) and api_code == 0:
                    return response
                _, retryable, readable = classify_api_error(status, api_code, api_msg, self.model)
                if retryable and attempt < max_retries:
                    delay = self.retry_delays[attempt]
                    logger.warning(
                        "同步请求遇到可重试错误（第 %s/%s 次重试，等待 %s 秒）: %s",
                        attempt + 1,
                        max_retries,
                        delay,
                        readable,
                    )
                    time.sleep(delay)
                    continue
                logger.error("%s", readable)
                return None

            _, retryable, readable = classify_api_error(status, None, raw_err or "", self.model)
            if retryable and attempt < max_retries:
                delay = self.retry_delays[attempt]
                logger.warning(
                    "同步请求遇到可重试错误（第 %s/%s 次重试，等待 %s 秒）: %s",
                    attempt + 1,
                    max_retries,
                    delay,
                    readable,
                )
                time.sleep(delay)
                continue
            logger.error("%s", readable if status is not None else (raw_err or readable))
            return None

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
        status, response, raw_err = self._request_json(url, method=method, body=body, headers=headers)
        if response is not None and (status is None or 200 <= status < 300):
            return response
        if status is not None:
            api_code, api_msg = extract_api_error(response)
            _, _, readable = classify_api_error(status, api_code, api_msg or (raw_err or ""), self.model)
            logger.error("%s", readable)
        else:
            logger.error("%s", raw_err or "请求失败")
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

        max_retries = len(self.retry_delays)
        for attempt in range(max_retries + 1):
            if attempt == 0:
                logger.info("提交异步解析任务，模型: %s", self.model)
            status, response, raw_err = self._request_json(
                self.api_url,
                method="POST",
                body=body,
                headers=headers,
            )
            if response is not None:
                api_code, api_msg = extract_api_error(response)
                if (status is None or 200 <= status < 300) and api_code == 0:
                    job_id = response.get("data", {}).get("jobId")
                    if not job_id:
                        logger.error("提交任务成功但未返回 jobId")
                        return None
                    logger.info("任务已提交: %s", job_id)
                    return job_id

                _, retryable, readable = classify_api_error(status, api_code, api_msg, self.model)
                if retryable and attempt < max_retries:
                    delay = self.retry_delays[attempt]
                    logger.warning(
                        "提交任务受阻（第 %s/%s 次重试，等待 %s 秒）: %s",
                        attempt + 1,
                        max_retries,
                        delay,
                        readable,
                    )
                    time.sleep(delay)
                    continue
                logger.error("提交任务失败: %s", readable)
                return None

            _, retryable, readable = classify_api_error(status, None, raw_err or "", self.model)
            if retryable and attempt < max_retries:
                delay = self.retry_delays[attempt]
                logger.warning(
                    "提交任务受阻（第 %s/%s 次重试，等待 %s 秒）: %s",
                    attempt + 1,
                    max_retries,
                    delay,
                    readable,
                )
                time.sleep(delay)
                continue
            logger.error("提交任务失败: %s", readable if status is not None else (raw_err or readable))
            return None

        return None

    def poll_async_job(self, job_id: str) -> Optional[Dict]:
        headers = {
            "Authorization": f"bearer {self.token}",
            "Content-Type": "application/json",
        }
        deadline = time.time() + MAX_POLL_SECONDS
        transient_errors = 0

        while time.time() < deadline:
            status, response, raw_err = self._request_json(
                f"{self.api_url.rstrip('/')}/{job_id}",
                headers=headers,
            )
            if response is None:
                is_transient = status in (429, 503, 504) or status is None
                if is_transient and transient_errors < POLL_MAX_TRANSIENT_ERRORS:
                    transient_errors += 1
                    logger.warning(
                        "轮询任务遇到瞬时异常（第 %s/%s 次重试，%s 秒后再查）: HTTP=%s %s",
                        transient_errors,
                        POLL_MAX_TRANSIENT_ERRORS,
                        POLL_INTERVAL_SECONDS,
                        status,
                        raw_err or "",
                    )
                    time.sleep(POLL_INTERVAL_SECONDS)
                    continue
                if status is not None:
                    _, _, readable = classify_api_error(status, None, raw_err or "", self.model)
                    logger.error("查询任务失败: %s", readable)
                else:
                    logger.error("查询任务失败: %s", raw_err or "网络异常")
                return None

            api_code, api_msg = extract_api_error(response)
            if (status is not None and not (200 <= status < 300)) or api_code != 0:
                category, retryable, readable = classify_api_error(status, api_code, api_msg, self.model)
                if (retryable or category == "gateway_timeout") and transient_errors < POLL_MAX_TRANSIENT_ERRORS:
                    transient_errors += 1
                    logger.warning(
                        "轮询任务遇到瞬时错误（第 %s/%s 次重试，%s 秒后再查）: %s",
                        transient_errors,
                        POLL_MAX_TRANSIENT_ERRORS,
                        POLL_INTERVAL_SECONDS,
                        readable,
                    )
                    time.sleep(POLL_INTERVAL_SECONDS)
                    continue
                logger.error("查询任务失败: %s", readable)
                return None

            transient_errors = 0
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

    def _process_async_file_with_status(self, file_path: Path) -> tuple[bool, Optional[Dict]]:
        job_id = self.submit_async_job(file_path)
        if not job_id:
            return False, None

        data = self.poll_async_job(job_id)
        if not data:
            return True, None

        return True, self.async_data_to_result(data)

    def process_async_file(self, file_path: Path) -> Optional[Dict]:
        _, result = self._process_async_file_with_status(file_path)
        return result

    def _process_file_with_status(self, file_path: Path) -> tuple[bool, Optional[Dict]]:
        if not file_path.exists():
            logger.error("文件不存在: %s", file_path)
            return False, None

        if not file_path.is_file():
            logger.warning("不是文件，跳过: %s", file_path)
            return False, None

        if not self.is_supported_file(file_path):
            logger.warning("不支持的格式: %s", file_path.name)
            return False, None

        if file_path.stem.endswith("_ocr"):
            logger.info("跳过已处理的文件: %s", file_path.name)
            return False, None

        file_size_kb = file_path.stat().st_size / 1024
        logger.info("处理: %s (%.1f KB)", file_path.name, file_size_kb)

        if self.is_async_jobs_api():
            return self._process_async_file_with_status(file_path)

        try:
            file_data = self.encode_file_to_base64(file_path)
        except Exception as e:
            logger.error("文件编码失败: %s", e)
            return False, None

        payload = {
            "file": file_data,
            "fileType": self.get_file_type(file_path),
            **API_PARAMS,
        }

        logger.info("发送API请求...")
        result = self.call_api(payload)
        if not result:
            return False, None

        api_code, api_msg = extract_api_error(result)
        if api_code != 0:
            logger.error("API错误: %s", api_msg)
            return False, None

        layout_results = result.get("result", {}).get("layoutParsingResults", [])
        logger.info("成功处理 %s 页", len(layout_results))
        return True, result

    def process_file(self, file_path: Path) -> Optional[Dict]:
        _, result = self._process_file_with_status(file_path)
        return result

    def save_markdown(
        self,
        result: Dict,
        output_path: Path,
        image_dir_name: Optional[str] = None,
        download_images: bool = True,
    ) -> tuple[bool, int, int]:
        """写出 Markdown，把 markdown.images 中的图片落盘，并校验输出非空且包含有效正文。"""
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
        is_valid, file_bytes, effective_chars = validate_markdown_output(output_path, text)
        if is_valid:
            logger.info("已保存: %s（%s 字节，有效字符 %s）", output_path, file_bytes, effective_chars)
        else:
            logger.error(
                "输出无效（空文件或无有效正文）: %s（%s 字节，有效字符 %s，阈值 >= %s），已计入失败",
                output_path,
                file_bytes,
                effective_chars,
                MIN_VALID_CONTENT_CHARS,
            )
        return is_valid, file_bytes, effective_chars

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

    def _process_one(self, file_path: Path, output_suffix: str = "_ocr") -> tuple[str, bool]:
        submitted, result = self._process_file_with_status(file_path)
        if result is None:
            return "failed", submitted

        output_path = file_path.parent / f"{file_path.stem}{output_suffix}.md"
        is_valid, _, _ = self.save_markdown(
            result,
            output_path,
            image_dir_name=f"{file_path.stem}_imgs",
            download_images=self.download_images,
        )
        if is_valid:
            return "valid", submitted
        return "empty_output", submitted

    def process_and_save(self, file_path: Path, output_suffix: str = "_ocr") -> bool:
        status, _ = self._process_one(file_path, output_suffix=output_suffix)
        return status == "valid"

    def collect_files(self, directory: Path, recursive: bool) -> List[Path]:
        iterator = directory.rglob("*") if recursive else directory.glob("*")
        return [
            item for item in iterator
            if item.is_file()
            and self.is_supported_file(item)
            and not item.stem.endswith("_ocr")
            and not is_in_output_image_dir(item, directory)
        ]

    @staticmethod
    def _record_outcome(stats: Dict[str, int], status: str, submitted: bool) -> None:
        if submitted:
            stats["submitted"] += 1
        if status == "valid":
            stats["valid_output"] += 1
            stats["success"] += 1
        elif status == "empty_output":
            stats["empty_output"] += 1
            stats["failed"] += 1
        else:
            stats["failed"] += 1

    def process_files(self, files: List[Path], concurrency: int = DEFAULT_CONCURRENCY) -> Dict[str, int]:
        stats = {
            "success": 0,
            "failed": 0,
            "skipped": 0,
            "submitted": 0,
            "valid_output": 0,
            "empty_output": 0,
        }
        if concurrency >= HIGH_CONCURRENCY_WARN_THRESHOLD:
            logger.warning(
                "并发数 %s >= %s，可能触发限流或排队失败（PaddleOCR Issue #16864 实测 15 并发报错）；建议保持 1～2",
                concurrency,
                HIGH_CONCURRENCY_WARN_THRESHOLD,
            )
        if not files:
            logger.info("未找到可处理的文件")
            return stats

        worker_count = max(1, min(concurrency, len(files)))
        logger.info("找到 %s 个文件，并发数: %s", len(files), worker_count)

        if worker_count == 1:
            for i, file_path in enumerate(files, 1):
                logger.info("[%s/%s] 处理: %s", i, len(files), file_path)
                status, submitted = self._process_one(file_path)
                self._record_outcome(stats, status, submitted)
            return stats

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = {
                executor.submit(self._process_one, file_path): file_path
                for file_path in files
            }
            for i, future in enumerate(as_completed(futures), 1):
                file_path = futures[future]
                try:
                    status, submitted = future.result()
                except Exception as e:
                    logger.exception("处理异常: %s (%s)", file_path, e)
                    status, submitted = "failed", False

                self._record_outcome(stats, status, submitted)
                if status == "valid":
                    logger.info("[%s/%s] 完成: %s", i, len(files), file_path)
                elif status == "empty_output":
                    logger.error("[%s/%s] 空输出/无效（已计入失败）: %s", i, len(files), file_path)
                else:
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
            return {
                "success": 0,
                "failed": 0,
                "skipped": 0,
                "submitted": 0,
                "valid_output": 0,
                "empty_output": 0,
            }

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


def log_summary(stats: Dict[str, int]) -> None:
    logger.info(
        "处理完成: 成功 %s 个，失败 %s 个（提交成功 %s 个，产出有效 %s 个，空输出/无效 %s 个）",
        stats["success"],
        stats["failed"],
        stats.get("submitted", 0),
        stats.get("valid_output", 0),
        stats.get("empty_output", 0),
    )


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
        log_summary(stats)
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
    if concurrency >= HIGH_CONCURRENCY_WARN_THRESHOLD:
        logger.warning(
            "参数警告：--concurrency %s >= %s，可能触发限流或排队失败（建议 1～2）",
            concurrency,
            HIGH_CONCURRENCY_WARN_THRESHOLD,
        )

    files, pre_failed = collect_targets(processor, args.paths, recursive)
    stats = processor.process_files(files, concurrency=concurrency)
    stats["failed"] += pre_failed

    total = stats["success"] + stats["failed"]
    log_summary(stats)

    return 0 if total > 0 and stats["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
