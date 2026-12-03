---
name: paddleocr-plus
version: 0.1.0
description: Use the bundled PaddleOCR-VL tool to OCR PDFs and common image files into Markdown on Windows, macOS, or Linux. Use when the user asks to run OCR, recognize text, parse scanned PDFs/images, batch convert documents to Markdown, or process files with the PaddleOCR/PaddleOCR-VL API; especially when they want start/end status such as detected file count and success/failure totals.
---

# PaddleOCR 文档识别

## Workflow

Use the bundled wrapper script. It does not implement OCR itself; it counts files, calls the bundled `paddleocr_ocr.py`, streams progress, and prints a final success/failure summary.

All runtime files are local to this skill directory and are resolved relative to the directory containing this `SKILL.md`. 文中所有文件引用一律相对本 skill 根目录解析，与 Agent 当前工作目录无关。

- wrapper: `scripts/run_paddleocr.py`
- OCR program: `paddleocr_ocr.py`
- API configuration: `config.json`
- runtime logs: `logs/`

Everything above ships inside this skill. Do not point the wrapper at a PaddleOCR program or config living in another tool directory.

## Requirements

- **Python 3.10 or newer** on all platforms. Both scripts use PEP 604 annotations (`int | None`), which raise `TypeError` on 3.9 and older. The wrapper checks this up front and exits with a clear message instead of a traceback.
- No third-party packages. Only the standard library is required.
- Network access to the PaddleOCR-VL API endpoint in `config.json`.

Commands are identical across platforms except for the interpreter name and path separator:

| Platform | Interpreter | Path separator |
| --- | --- | --- |
| Windows | `python` (or `py -3`) | 反斜杠 `\`，路径加双引号 |
| macOS / Linux | `python3` | 正斜杠 `/` |

No environment-variable prefix is needed. The wrapper clears `PYTHONPATH` for the child process itself — see the note at the end.

## First-run Setup

仓库内置 `config.example.json` 模板，首次运行会自动生成本地 `config.json`（已被 `.gitignore` 忽略，不会随 Git 提交）。When `token` is empty, the wrapper prints setup guidance and exits **before** submitting any job; the OCR program has the same guard if invoked directly.

Ask the user to obtain a free key, then write it into `config.json` yourself (use the Edit tool) — never ask the user to edit the file by hand:

1. Sign in at https://aistudio.baidu.com/paddleocr
2. Create or copy the token at https://aistudio.baidu.com/account/accessToken
3. Put it in the `token` field of `config.json`, leaving `api_url` untouched

After filling the token, proceed directly with the OCR run.

## Run OCR

macOS / Linux:

```bash
python3 scripts/run_paddleocr.py "/path/to/file-or-folder"
```

Windows (PowerShell or cmd) — 把引号内的内容替换为实际的完整路径：

```bat
python scripts\run_paddleocr.py "待识别文件或文件夹的完整路径"
```

For multiple inputs, append more paths to the same command:

```bash
python3 scripts/run_paddleocr.py "/path/to/a.pdf" "/path/to/images-folder"
```

`--dry-run` only counts eligible files and does not need a token, so it is a safe way to verify the setup before a real run.

Note: a run submits an async job to the PaddleOCR-VL API and then polls every 5s, so a single file can take ~10 minutes when the cloud queue is busy. Redirecting stdout to a file makes progress invisible (Python buffers it); read this skill's `logs/` directory for live progress.

Useful options:

- `--concurrency 2`: default, conservative for the free API.
- `--concurrency 1`: safest fallback if the API returns rate-limit or queue-full errors.
- `--concurrency 3`: acceptable for small batches if the user explicitly wants more speed.
- `--no-recursive`: only process the top level of folders.
- `--dry-run`: count eligible files without calling OCR.
- `--no-images`: do not download images; strip every `<img>` tag from the Markdown.

Files whose name already ends in `_ocr` are skipped, so a previous run's output is never re-processed. Folders whose name ends in `_imgs` are skipped as well, so re-running over a directory never re-submits the images produced by the previous run; passing such a file explicitly still processes it.

## Output Layout

Each source file yields a Markdown file and, when the API returns images, a sibling folder:

```text
报告.pdf
报告_ocr.md                    正文，图片以 <img src="报告_imgs/xxx.jpg"> 引用
报告_imgs/                     图片实体（印章、图表等）
└── img_in_seal_box_768_1058_991_1191.jpg
```

The folder is prefixed with the source file's own name on purpose: image names are coordinate
strings (`img_in_seal_box_768_1058_991_1191.jpg`) and collide immediately across documents,
so a shared `imgs/` directory would let one document overwrite another's pictures.

References inside the Markdown are relative. When forwarding a result, always ship
`*_ocr.md` together with its `*_imgs/` folder, or the links break again.

If an individual image fails to download, its whole `<img>` tag is replaced with
`[图片缺失: 文件名]`, so downstream Word/PDF conversion shows a readable marker instead of a
broken image. A run whose result carried no image mapping at all (the pure-text
`markdownUrl` fallback) has all `<img>` tags stripped for the same reason.

## Report Back

In the final response, always summarize:

- how many eligible files were detected at start;
- how many files succeeded;
- how many files failed;
- where output Markdown files are saved: next to each source file as `原文件名_ocr.md`;
- how many images were saved into `原文件名_imgs/`, and how many were missing;
- any rate-limit, queue-full, missing-config, or unsupported-file messages.

The summary counts are not fully trustworthy: the underlying program writes the Markdown without checking whether it is empty, so a source that yields no text is still counted as a success while producing a 0-byte `*_ocr.md`. Always check the output file sizes and report empty results as failures.

If there are failures, mention that detailed logs are under this skill's `logs/` directory.

## Why no `env -u PYTHONPATH`

Earlier versions required running the tool as `env -u PYTHONPATH python3 ...`, because WorkBuddy injects a `PYTHONPATH` shim that overrides `Path.mkdir` and ignores `exist_ok=True`, crashing the program the moment it creates `logs/`. That prefix is POSIX-only and does not exist on Windows, so the wrapper now strips `PYTHONPATH` from the child environment in Python code instead. Do not reintroduce the shell prefix: the command must stay uniform across Windows and macOS.
