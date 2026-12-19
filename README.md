<div align="center">

# PaddleOCR-Plus

**面向全行业办公的跨平台、零依赖批量扫描件 OCR Agent Skill**

[![Version](https://img.shields.io/badge/version-v0.2.0-2563EB?style=flat-square)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-10B981?style=flat-square)](#)
[![Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-059669?style=flat-square)](#)
[![License](https://img.shields.io/badge/License-MIT-6B7280?style=flat-square)](LICENSE)

合同 · 发票 · 政企公文 · 财务单据 · 盖章扫描 PDF —— 把文件或整个文件夹交给 AI Agent，一键批量转为可编辑 Markdown，并自动保存本地印章与插图，不裂图、不重跑。

</div>

---

![PaddleOCR-Plus 能力概览与交付成果](https://raw.githubusercontent.com/juanmao752/skill-assets/main/paddleocr-plus/01-overview.jpg)

## 为什么做这个 Skill？

不管在政企机关、律师事务所、会计师事务所，还是普通企业与金融机构，日常总绕不开成堆扫描件（PDF 与图片）。手动整理耗时，普通 OCR 工具往往丢版式、图片外链失效、难以整文件夹批量处理，或者要求在本地折腾复杂的 Python 依赖与显卡环境。

**PaddleOCR-Plus** 将百度飞桨官方 **PaddleOCR-VL-1.8** 视觉版面解析接口封装为一个开箱即用的标准 AI Agent Skill：

- **零第三方依赖**：仅使用 Python 3.10+ 标准库，无需 `pip install` 任何包，不污染本机环境。
- **跨平台通用**：已实测兼容 Windows / macOS / Linux，内置 UTF-8 编码保护与宿主环境隔离。
- **全格式批量递归**：支持单文件、多文件及整文件夹递归处理（覆盖 PDF 及 PNG / JPG / TIFF / WebP / HEIC 等 16 种常见图片格式）。
- **防重跑、自动退避重试与并发控流**：自动跳过已生成的 `*_ocr.md` 与 `*_imgs/`；默认 2 并发防止免费接口限流（并发 ≥10 自动告警）；提交遇 `10010` 队列满 / `429` 限流 / `503` 自动指数退避重试（`2/4/8/16/32s`，最多 5 次），遇每日配额超限（`12001`）立即报错不空转，并支持通过 `config.json` `"model"` 字段灵活切换模型（如 `1.5` ↔ `1.8`）。
- **图文一体不裂链与有效输出校验**：按原文件名独立保存印章、图表至本地子目录并改写为相对路径，多文档互不覆盖；自动校验 `*_ocr.md` 非空且含有效正文（0 字节或纯空白计为失败并在汇总中单列）；亦支持 `--no-images` 输出纯文字。
- **安全配置隔离**：支持环境变量 `PADDLEOCR_API_TOKEN` 优先读取，回退本地 `config.json`；仓库仅内置脱敏模板 `config.example.json`（`config.json` 已写入 `.gitignore`，防止 API Key 误提交）。

---

## 实现流程

![一堆扫描件，4 步自动变成可编辑文档](https://raw.githubusercontent.com/juanmao752/skill-assets/main/paddleocr-plus/02-workflow.jpg)

整个识别过程封装为 4 步自动化链路：

1. **智能扫描与防重跑**：遍历指定文件或整个文件夹，筛选支持的 PDF 与图片格式，自动跳过此前产出的 `*_ocr.md` 和 `*_imgs/` 目录，避免重复提交消耗额度。
2. **云端版面级异步解析**：调用百度飞桨官方 `PaddleOCR-VL-1.8` 异步解析接口（可在 `config.json` 覆盖 `model`），无需本地显卡，脚本自动提交任务（含指数退避重试与错误分类）、按 5 秒间隔轮询解析进度并控制并发数。
3. **文字与配图同步落盘**：优先解析包含完整图片映射的版面结果，按页生成结构化 Markdown，并将文档内的印章、图表下载至同级 `原文件名_imgs/` 并重写为本地相对路径；个别图片拉取失败自动降级为 `[图片缺失: 文件名]`，绝不留裂图。
4. **有效输出校验与日志留痕**：自动校验 `*_ocr.md` 非空且含有效正文（0 字节/纯空白计入失败），运行结束分别汇总「提交成功 / 产出有效 / 空输出/无效 / 识别失败」与图片落盘统计，并在本地 `logs/` 留存完整日志。

---

## 交付结果示例

处理完成后，结果自动落在源文件同级目录，拿来即可继续编辑、转 Word 或喂给 AI 分析：

```text
合同扫描件.pdf
├── 合同扫描件_ocr.md              # 按页整理的 Markdown 正文，保留表格与排版，图片使用相对路径引用
└── 合同扫描件_imgs/               # 自动下载的印章、图表等图片，按源文件名独立存放不互覆盖
    └── img_in_seal_box_768_1058_991_1191.jpg
```

---

## 快速开始

![3 步开箱即用：把 PaddleOCR-Plus 装进你的 AI Agent](https://raw.githubusercontent.com/juanmao752/skill-assets/main/paddleocr-plus/03-quickstart.jpg)

### 1. 环境前提

- **Python 3.10 及以上版本**（无需安装任何第三方依赖库）
- **百度 AI Studio 免费 PaddleOCR 访问令牌（Token）** —— 有**百度账号或百度网盘账号**即可直接登录免费领取，无需额外注册新账号。

### 2. 一句话让 AI Agent 自动安装

把下面这段提示词直接发给你的 AI Agent（兼容 Claude Code / Cursor / Codex / WorkBuddy / Antigravity 等）：

> 请帮我从 https://github.com/juanmao752/paddleocr-plus 下载并安装这个 Skill（如果本机没有 git，请下载最新 Release 的 zip 包解压到我的 skills 目录）。安装完成后，引导我完成首次 API Key 配置；以后我把扫描 PDF 或图片文件夹路径发给你时，直接用它批量识别为 Markdown。

你也可以手动克隆到自己的 Agent `skills` 目录：

```bash
git clone https://github.com/juanmao752/paddleocr-plus.git
```

### 3. 获取免费访问令牌（首次配置，1 分钟完成）

> 首次配置时，推荐设置环境变量 `PADDLEOCR_API_TOKEN`（避免 Token 落盘）；也可复制令牌发给 AI Agent，它会自动写入本地 `config.json`（无需手改代码）。

**第一步**：打开 [百度 AI Studio PaddleOCR 页面](https://aistudio.baidu.com/paddleocr)（使用百度/百度网盘账号登录），点击页面上的 **API** 按钮：

<p align="center">
  <img src="https://raw.githubusercontent.com/juanmao752/skill-assets/main/paddleocr-plus/04-api-entry.jpg" alt="步骤1：点击 PaddleOCR 页面 API 入口" width="82%">
</p>

**第二步**：在弹出的 API 调用窗口中（如尚未创建过令牌可先点右上「点击获取令牌」创建），复制下方示例代码中的 `TOKEN` 字符串发给 AI Agent 即可：

<p align="center">
  <img src="https://raw.githubusercontent.com/juanmao752/skill-assets/main/paddleocr-plus/05-api-token.jpg" alt="步骤2：复制访问令牌发给 AI" width="82%">
</p>

### 4. 命令行直接调用（可选）

macOS / Linux：

```bash
python3 scripts/run_paddleocr.py "待识别文件或文件夹的完整路径"
```

Windows（PowerShell / cmd）：

```bat
python scripts\run_paddleocr.py "待识别文件或文件夹的完整路径"
```

---

## 常用参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--dry-run` | 关闭 | 仅统计待处理文件数量，不调用 API、不消耗额度（适合首次自检） |
| `--concurrency <N>` | `2` | 并发处理文件数；若遇限流或队列拥堵建议设为 `1`（并发 `≥10` 自动告警） |
| `--no-recursive` | 关闭 | 仅处理目录顶层文件，不递归扫描子文件夹 |
| `--no-images` | 关闭 | 不下载图片，并自动清理正文中的 `<img>` 标签（输出纯文字 Markdown） |

---

## 版本记录

详见 [CHANGELOG.md](CHANGELOG.md)。

## 免责声明

本工具仅作为文档识别与办公提效辅助工具使用。OCR 识别结果可能受原件清晰度、印章遮挡或复杂版面影响，不构成任何专业核查意见或正式交付依据；使用者应对识别内容进行人工复核，并对上传至第三方云端接口的文件合规性与脱敏保密自行负责。

## License

MIT License. See [LICENSE](LICENSE).
