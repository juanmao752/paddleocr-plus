# PaddleOCR-Plus

一个开箱即用的跨平台 AI Agent Skill：基于百度飞桨 **PaddleOCR-VL-1.5** 云端版面解析接口，将扫描版 PDF 与常见图片批量转换为可编辑 Markdown，并自动将文档内的印章、图表落盘至本地相对路径，避免裂图与重名覆盖。

适用于政企公文、合同协议、发票凭证、研报底稿等各类扫描文档的批量数字化整理。

## 核心特性

- **零第三方依赖**：仅使用 Python 3.10+ 标准库，无需 `pip install`，不污染本机环境。
- **跨平台通用**：已实测兼容 Windows / macOS / Linux，内置编码保护与宿主环境隔离。
- **批量递归与防重跑**：支持单文件、多文件及整文件夹递归处理（支持 PDF 及 16 种常见图片格式），自动跳过已生成的 `*_ocr.md` 与 `*_imgs/` 目录。
- **图文一体不裂链**：在原文件同级生成 `原文件名_ocr.md` 与 `原文件名_imgs/`，多文档图片独立存放不互相覆盖；亦支持 `--no-images` 输出纯文本。
- **安全配置隔离**：仓库内置 `config.example.json` 模板，首次运行自动生成本地 `config.json`（已被 `.gitignore` 忽略，防止 API Key 误提交）。

## 交付目录结构示例

```text
合同扫描件.pdf
合同扫描件_ocr.md              # 按页整理的 Markdown 正文，图片使用相对路径引用
合同扫描件_imgs/               # 自动下载的印章、图表等图片
└── img_in_seal_box_xxx.jpg
```

## 快速开始

### 1. 环境要求

- Python 3.10 及以上版本
- 百度 AI Studio 免费 PaddleOCR API Token（获取地址：https://aistudio.baidu.com/paddleocr ）

### 2. 一句话让 Agent 安装

直接向你的 AI Agent 发送：

> 请帮我从 https://github.com/juanmao752/paddleocr-plus 下载并安装这个 Skill，并引导我完成首次 API Key 配置。

或手动克隆到你的 Agent skills 目录：

```bash
git clone https://github.com/juanmao752/paddleocr-plus.git
```

### 3. 命令行直接调用

macOS / Linux：

```bash
python3 scripts/run_paddleocr.py "待识别文件或文件夹的完整路径"
```

Windows (PowerShell / cmd)：

```bat
python scripts\run_paddleocr.py "待识别文件或文件夹的完整路径"
```

### 常用参数

| 参数 | 说明 |
| --- | --- |
| `--dry-run` | 仅统计待处理文件数量，不消耗 API 额度（适合首次自检） |
| `--concurrency 2` | 并发数，默认 `2`（遇免费额度限流可降为 `1`） |
| `--no-recursive` | 仅处理目录顶层文件，不递归子文件夹 |
| `--no-images` | 不下载图片，并自动清理正文中的 `<img>` 标签 |

## 版本记录

详见 [CHANGELOG.md](CHANGELOG.md)。

## 免责声明

本工具仅作为文档识别与办公提效辅助工具使用。OCR 识别结果可能受原件清晰度、印章遮挡或版面复杂度影响，不构成任何专业核查意见或正式交付依据；使用者应对识别内容进行人工复核，并对上传至第三方云端接口的文件合规性与脱敏保密自行负责。

## License

MIT License. See [LICENSE](LICENSE).
