# Changelog

All notable changes to `paddleocr-plus` will be documented in this file.

## [0.2.0] - 2026-12-19

- Added exponential backoff retries (`2/4/8/16/32s`, up to 5 retries) for transient submit failures (`10010` queue full, `429`/`12002` rate limit, `503` service busy) across both async and sync API paths, plus transient polling retry (up to 3 attempts).
- Added structured error classification for HTTP status codes and API business codes (`10010`, `12001`, `12002`, `401`/`403`, `413`/`10003`/`10006`, `422`, `500`, `503`, `504`, `10007`), immediately failing without backoff on daily quota exhaustion (`12001` / quota-exhausted `429`).
- Updated default async model `DEFAULT_ASYNC_MODEL` from `PaddleOCR-VL-1.5` to `PaddleOCR-VL-1.8` (still overridable via `config.json` `"model"` field), aligning with PaddleOCR 3.8.0.
- Added output validation rejecting 0-byte or whitespace/header-only `*_ocr.md` outputs (effective chars `< 1` after stripping page headers and whitespace) as failures, and split final summaries into `提交成功`, `产出有效`, `空输出/无效`, and `识别失败`.
- Added high-concurrency warning when `--concurrency >= 10`.
- Added `PADDLEOCR_API_TOKEN` environment variable support with fallback to `config.json`.
- Updated `SKILL.md` with model-switching guidance (`10010` queue full -> switch `1.5` / `1.8`), official error-code & quota reference (distinguishing AI Studio free API from Baidu Cloud paid API), and concurrency limits.

## [0.1.0] - 2026-12-03

- Initial standalone public release of the `paddleocr-plus` skill.
- Bundled cross-platform wrapper (`scripts/run_paddleocr.py`) and PaddleOCR-VL CLI (`paddleocr_ocr.py`) supporting Windows, macOS, and Linux with Python 3.10+ stdlib only.
- Switched API configuration template to `config.example.json` (with `config.json` gitignored and auto-generated on first run) to prevent accidental token leakage.
- Added UTF-8 stdout/stderr reconfigure protection in both scripts.
