---
name: paddleocr-plus
version: 0.2.0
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

## First-run Setup & Model Configuration

仓库内置 `config.example.json` 模板，首次运行会自动生成本地 `config.json`（已被 `.gitignore` 忽略，不会随 Git 提交）。

### Token（环境变量优先，回退 `config.json`）

- 推荐在环境变量中设置 `PADDLEOCR_API_TOKEN`（脚本优先读取，避免把 Token 落盘或误入版本库）。
- 若未设置环境变量，脚本回退读取本 skill 目录下 `config.json` 的 `"token"` 字段；两者皆空时，wrapper 与主程序都会在提交任务前打印配置指引并退出。

Ask the user to obtain a free key, then configure `PADDLEOCR_API_TOKEN` or write it into `config.json` yourself (use the Edit tool) — never ask the user to edit the file by hand:

1. Sign in at https://aistudio.baidu.com/paddleocr
2. Create or copy the token at https://aistudio.baidu.com/account/accessToken
3. Export `PADDLEOCR_API_TOKEN`, or put it in the `token` field of `config.json`, leaving `api_url` untouched

After configuring the token, proceed directly with the OCR run.

### 模型切换（`model` 字段）

异步接口默认模型为 `PaddleOCR-VL-1.8`（与 PaddleOCR 3.8.0 官方默认一致）。如需切换，可在 `config.json` 添加或修改 `"model"` 字段（官方异步 API 文档 [fml7mozw5](https://ai.baidu.com/ai-doc/AISTUDIO/fml7mozw5) 列出的模型包括 `PaddleOCR-VL-1.8`、`PaddleOCR-VL-1.6`、`PaddleOCR-VL-1.5`、`PaddleOCR-VL`、`PP-StructureV3`、`PP-StructureV4`、`PP-OCRv5`）：

```json
{
  "api_url": "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs",
  "token": "",
  "model": "PaddleOCR-VL-1.8"
}
```

**关键原则**：服务端按模型分队列，`10010`（任务提交队列已满）在某个模型上持续出现时，**优先切换模型**（例如 `PaddleOCR-VL-1.5` ↔ `PaddleOCR-VL-1.8`），不要仅靠降并发或误判为账号级限流。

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
- `--concurrency 1`: safest fallback if the API returns rate-limit (`429`/`12002`) or queue-full (`10010`) errors.
- `--concurrency 3`: acceptable for small batches if the user explicitly wants more speed.
- `--concurrency >= 10`: triggers a warning (PaddleOCR Issue #16864 observed 5/10 concurrent OK and failures starting at 15 concurrent). Do not confuse AI Studio free API limits with Baidu Cloud paid API QPS=2.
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

## Troubleshooting & Error Codes

### 排障优先级

1. **遇 `code 10010`（任务提交队列已满）**：脚本已内置指数退避重试（`2/4/8/16/32` 秒，最多 5 次）；若重试耗尽仍满，**优先在 `config.json` 切换 `model`（如 `PaddleOCR-VL-1.5` ↔ `PaddleOCR-VL-1.8`）**，其次再降 `--concurrency 1`。
2. **遇配额超限（HTTP `403` + `code 12001`，或 `429` 且消息含每日/配额/页数上限）**：退避无效，脚本会直接报错终止不空转；可切换模型或次日再试/申请提额。
3. **遇 `429` / `code 12002`（请求频率过高）或 `503`**：脚本自动按 `2/4/8/16/32` 秒指数退避；持续出现请将 `--concurrency` 降为 `1`。

### 官方错误码对照（AI Studio 异步 API）

来源：[异步API使用文档 fml7mozw5](https://ai.baidu.com/ai-doc/AISTUDIO/fml7mozw5)（更新于 2026-12-03）与[配额与错误码 Xmjclapam](https://ai.baidu.com/ai-doc/AISTUDIO/Xmjclapam)（更新于 2026-09-08）。

| HTTP / 业务码 | 含义 | 脚本行为 | 建议动作 |
| --- | --- | --- | --- |
| `400`（或 `503`） / `10010` | 任务提交队列已满 | 指数退避重试（2/4/8/16/32s，最多 5 次） | 仍满优先切模型（1.5 ↔ 1.8），或降并发 |
| `403` / `12001` | 已达每日页数上限 | **不重试**，直接报配额超限 | 退避无效；切换模型或次日再试/申请提额 |
| `429` / `12002` | 请求频率过高 | 指数退避重试（最多 5 次） | 降 `--concurrency` 至 1～2 |
| `503` | 当前请求过多 / 服务繁忙 | 指数退避重试（最多 5 次） | 降并发或稍后重试 |
| `401` / `403`（非 `12001`） | Token 无效或鉴权失败 | **不重试** | 检查 `PADDLEOCR_API_TOKEN` 或 `config.json` 的 `token` / `api_url` |
| `413` / `10003` / `10006` | 文件过大或页数超限 | **不重试** | 异步本地文件 ≤50 MB、单文件 ≤1,000 页，请拆分或压缩 |
| `504` | 网关超时 | 提交不重试；轮询最多容忍 3 次瞬时异常 | 稍后重试或拆分大文件 |
| `400` / `10007` | 模型参数错误 | **不重试** | 检查 `config.json` 的 `model` 名称 |
| `422` / `10001`–`10005` / `10008`–`10009` | 参数或输入文件无效 | **不重试** | 检查文件是否为空/格式是否支持/参数 |
| `500` | 服务端内部错误 | **不重试** | 稍后重试；频繁出现请联系 PaddleOCR 官方 |

### 配额与并发口径说明（勿混用两套服务）

- **AI Studio 免费服务（本 skill 所用 `paddleocr.aistudio-app.com/api/v2/ocr/jobs`）**：
  - 中文配额文档 [Xmjclapam](https://ai.baidu.com/ai-doc/AISTUDIO/Xmjclapam)（2026-09-08）与中文异步文档 [fml7mozw5](https://ai.baidu.com/ai-doc/AISTUDIO/fml7mozw5)（2026-12-03）：每用户每模型每日 **20,000 页**；单文件最大 **1,000 页 PDF**（本地 ≤50 MB，URL ≤200 MB）。
  - 英文配额文档 [pmjcld5qm](https://ai.baidu.com/ai-doc/AISTUDIO/pmjcld5qm)（2026-02-10）仍写每日 **3,000 页**、单文件 ≤**100 页**——与最新中文文档冲突（更新滞后），以中文最新版为准，但需留意官方策略可能调整。
  - GitHub [PaddleOCR#16864](https://github.com/PaddlePaddle/PaddleOCR/issues/16864)（2025-10-30 维护者回复）：`429` 限流口径为每用户每服务每天 **100 次调用**；用户实测 5/10 并发 OK、15 并发开始报错（历史口径，与现行按页配额文档存在差异，仅供并发参考）。
- **百度智能云付费 API（`aip.baidubce.com`，非本 skill 接口）**：[7mh8u7ruk](https://cloud.baidu.com/doc/OCR/s/7mh8u7ruk)（2026-12-18）提交 **QPS=2**，查询个人 **QPS=2** / 企业 **QPS=5**，PDF ≤50 MB/500 页、图片 ≤10 MB。**两套服务独立，勿混用 QPS 数字。**

## Report Back

In the final response, always summarize:

- how many eligible files were detected at start;
- how many jobs were **submitted successfully** (`提交成功`);
- how many outputs passed **non-empty validation** (`产出有效`);
- how many outputs were **empty/invalid** (`空输出/无效（已计入失败）` — 0-byte files or files with `< 1` effective character after stripping page headers and whitespace);
- how many files **failed** in total (`识别失败`);
- where output Markdown files are saved: next to each source file as `原文件名_ocr.md`;
- how many images were saved into `原文件名_imgs/`, and how many were missing;
- any rate-limit, queue-full (and retry/model-switch advice), quota-exceeded, auth, file-too-large, missing-config, or unsupported-file messages.

The tool now validates every saved `*_ocr.md` automatically and counts empty/whitespace-only outputs as failures. If there are failures, mention that detailed logs are under this skill's `logs/` directory.

## Why no `env -u PYTHONPATH`

Earlier versions required running the tool as `env -u PYTHONPATH python3 ...`, because WorkBuddy injects a `PYTHONPATH` shim that overrides `Path.mkdir` and ignores `exist_ok=True`, crashing the program the moment it creates `logs/`. That prefix is POSIX-only and does not exist on Windows, so the wrapper now strips `PYTHONPATH` from the child environment in Python code instead. Do not reintroduce the shell prefix: the command must stay uniform across Windows and macOS.
