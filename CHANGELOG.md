# Changelog

All notable changes to `paddleocr-plus` will be documented in this file.

## [0.1.0] - 2026-12-03

- Initial standalone public release of the `paddleocr-plus` skill.
- Bundled cross-platform wrapper (`scripts/run_paddleocr.py`) and PaddleOCR-VL CLI (`paddleocr_ocr.py`) supporting Windows, macOS, and Linux with Python 3.10+ stdlib only.
- Switched API configuration template to `config.example.json` (with `config.json` gitignored and auto-generated on first run) to prevent accidental token leakage.
- Added UTF-8 stdout/stderr reconfigure protection in both scripts.
