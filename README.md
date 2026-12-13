# GalUnpacker — 万用 Galgame 引擎解包器

<p align="center">
  <b>高速 · 模块化 · 多界面 · 覆盖主流与冷门引擎的 Galgame 资源解包与提取工具</b><br/>
  自动解析并提取 <b>CG 插画 · 角色立绘 · 场景背景 · OP/ED 视频 · BGM/语音/音效 · 剧情文本</b>
</p>

---

## 目录

- [项目简介](#项目简介)
- [核心特性](#核心特性)
- [支持引擎矩阵](#支持引擎矩阵)
- [系统架构](#系统架构)
- [安装与环境要求](#安装与环境要求)
- [快速开始（三种界面）](#快速开始三种界面)
  - [1. 现代 Web Studio 界面（推荐）](#1-现代-web-studio-界面推荐)
  - [2. 原生 PySide6 桌面 GUI](#2-原生-pyside6-桌面-gui)
  - [3. 高速命令行 CLI](#3-高速命令行-cli)
- [智能资源分类与输出结构](#智能资源分类与输出结构)
- [外部工具桥接（GARbro & FFmpeg）](#外部工具桥接garbro--ffmpeg)
- [自定义引擎插件开发](#自定义引擎插件开发)
- [目录结构](#目录结构)
- [运行自动化测试](#运行自动化测试)
- [免责声明](#免责声明)

---

## 项目简介

**GalUnpacker** 是一个面向视觉小说（Galgame / Visual Novel）爱好者的通用资源解包框架与桌面工具。针对不同厂商和引擎（吉里吉里、Ren'Py、Artemis、RPG Maker、NScripter、BGI、Majiro、YU-RIS、CatSystem2、Unity 等）封包格式碎片化、编码不统一、素材混杂的问题，GalUnpacker 提供了一套**开箱即用 + 可插拔扩展 + 外部工具兜底**的一站式解决方案：

- **无需手动区分引擎**：只需拖入单个封包文件或整个游戏安装目录，程序自动探测内部封包与散装资源并匹配对应解析器。
- **开箱即用 + 冷门引擎兜底**：内置 12 套纯 Python 原生解析器（含原生 KiriKiri `TLG5/TLG0` 图像解码器与通用二进制特征扫描器），同时可选桥接 **GARbro CLI** 覆盖 400+ 冷门加密商业引擎，以及 **FFmpeg** 自动转码老旧视频格式。
- **全自动分类与剧本清洗**：自动识别 CG、透明立绘、背景、OP/ED、音频与剧本，并将日文/中文剧本统一清洗导出为可直接阅读的 `TXT` 和结构化 `JSON`。
- **三端形态合一**：同一套核心引擎同时驱动 **现代 Web Studio**、**原生 PySide6 桌面窗口** 与 **Rich 命令行 CLI**。

---

## 核心特性

- **多引擎原生解析**：覆盖 KiriKiri XP3、Ren'Py RPA、Artemis PFS、RPG Maker RGSSAD/MV/MZ、NScripter NSA/SAR/nscript.dat、BGI ARC、Majiro ARC、YU-RIS YPF、CatSystem2 INT、Unity AssetBundle、ZIP/APK、散装资源与通用二进制特征扫描（Universal Carver）。
- **原生图像解码与格式转换**：内置 KiriKiri `TLG5.0` / `TLG0.0` 原生解码器，并支持将 `TLG` / `BMP` / `TGA` / `DDS` / `WebP` / `RPGMVP` 等一键无损转换为标准 `PNG`。
- **智能资源分类引擎**：结合目录路径关键词、图像分辨率、宽高比及 **Alpha 透明通道检测**，精准区分 **CG 插画**、**透明角色立绘**、**场景背景** 与 **UI 界面小图**。
- **多引擎剧情文本提取**：自动探测 `UTF-8` / `UTF-16LE` / `Shift-JIS (cp932)` / `GB18030` 编码，清洗引擎控制标签，提取说话角色与台词内容，汇总导出 `all_dialogues.txt` 与 `all_dialogues.json`。
- **多线程并发提速**：基于 `ThreadPoolExecutor` 并行执行解包、解码与分类；针对大型 OP/ED 视频采用流式复制以降低内存占用；通用特征扫描器使用 `mmap` 零拷贝检索。
- **双模式图形界面 + CLI**：
  - Web Studio 内置暗色画廊（透明棋盘格预览立绘、灯箱高清大图）、HTML5 视频/音频播放器、剧情台词实时搜索；
  - 原生桌面 GUI（PySide6）支持直接拖入整个游戏目录、实时进度与内置预览；
  - CLI（Typer + Rich）支持彩色统计表格与脚本批处理。

---

## 支持引擎矩阵

| 引擎 | 支持扩展名 / 魔数 | 解析与解密能力 |
| --- | --- | --- |
| **KiriKiri2 / KiriKiriZ (吉里吉里)** | `.xp3`, `.tlg`, `.ks`, `.tjs` | XP3 v1/v2 索引解析、分段 zlib 解压、常见 Adler32 简单加密、原生 TLG5/TLG0 转 PNG |
| **Ren'Py** | `.rpa`, `.rpy` | RPA-2.0 / RPA-3.0 / RPA-3.2 索引反混淆、前缀还原与对话提取 |
| **Artemis Engine** | `.pfs`, `.ast` | `pf2` / `pf6` / `pf8` 封包解析及 `pf8` SHA-1 密钥流自动解密 |
| **RPG Maker (XP / VX / Ace / MV / MZ)** | `.rgssad`, `.rgss2a`, `.rgss3a`, `.rpgmvp`, `.png_`, `.ogg_`, `.m4a_` | RGSS LCG 密钥流解密、MV/MZ 加密资源头还原、`Map*.json`/`CommonEvents.json` 对话提取 |
| **NScripter / ONScripter** | `.nsa`, `.sar`, `nscript.dat` | NSA/SAR 索引与 LZSS 解压、`nscript.dat` (XOR `0x84`) 剧本解密 |
| **BGI / Ethornell** | `.arc` | `PackFile` v1 与 `BURIKO ARC20` v2 封包解析 |
| **Majiro Engine** | `.arc` | `MajiroArcV1.000` / `V2.000` / `V3.000` 封包解析 |
| **YU-RIS Engine** | `.ypf` | 常见版本 YPF 文件名反混淆与 zlib 解压 |
| **CatSystem2** | `.int` | KIF 封包索引解析与提取 |
| **Unity Engine** | `.assets`, `.unity3d`, `.bundle`, `.ab` | 提取 `Texture2D` / `Sprite` / `AudioClip` / `TextAsset`（需可选安装 `UnityPy`） |
| **ZIP / APK / 散装资源** | `.zip`, `.apk`, `.pak`, 游戏目录 | 兼容未封包或标准压缩包封装的 Steam / 独立视觉小说 |
| **通用二进制特征扫描器 (Universal Carver)** | 任意未知未加密封包 | 万用兜底：直接定位并切分 `PNG` / `JPG` / `WebP` / `WAV` / `AVI` / `OGG` 流 |
| **GARbro 外部引擎桥接（可选）** | 400+ 商业引擎格式 | 遇到冷门强加密引擎时自动委托 `GARbro.Console.exe` 解包并接管分类预览 |

---

## 系统架构

```mermaid
flowchart LR
    Input["游戏目录 / 封包文件"] --> Registry["EngineRegistry 自动探测"]
    Registry --> Builtin["12 套内置原生引擎"]
    Registry --> Loose["散装游戏资源扫描"]
    Registry --> Bridge["GARbro / Carver 兜底"]

    Builtin --> Pool["ThreadPoolExecutor 并行提取"]
    Loose --> Pool
    Bridge --> Pool

    Pool --> ImgDec["图像解码器 (TLG5/Pillow -> PNG)"]
    Pool --> ScrDec["剧本解析器 (KS/RPY/AST/JSON)"]
    Pool --> FFmpeg["FFmpeg 可选视频转码"]

    ImgDec --> Classifier["智能资源分类器"]
    ScrDec --> Classifier
    FFmpeg --> Classifier

    Classifier --> Out["分类输出 (cg / sprite / bg / video / audio / script / ui)"]
    Out --> Web["FastAPI Web Studio"]
    Out --> GUI["PySide6 原生桌面 GUI"]
    Out --> CLI["Typer + Rich CLI"]
```

---

## 安装与环境要求

- **Python 版本**：Python 3.10 及以上（推荐 Python 3.12）
- **操作系统**：Windows（推荐，完整支持所有界面与路径打开），亦可在 Linux / macOS 下运行 CLI 与 Web Studio

### 安装依赖

```bash
git clone https://github.com/zejiew/galgames-packagedown.git
cd galgames-packagedown
pip install -r requirements.txt
```

如需支持 **Unity 引擎**（`.assets` / `.unity3d` / `.bundle`）资源解包，可额外安装可选依赖：

```bash
pip install UnityPy
```

---

## 快速开始（三种界面）

统一入口文件为根目录下的 `main.py`：

### 1. 现代 Web Studio 界面（推荐）

```bash
python main.py web
# 或直接运行 python main.py
```

启动后将自动在浏览器打开 `http://127.0.0.1:8765`，功能包括：
- 拖拽封包文件上传解包，或直接填入本地游戏安装目录进行全目录扫描；
- 自由勾选需要提取的分类（CG / 立绘 / 背景 / OP·ED / 音频 / 剧情文本 / UI）；
- 解包完成后可直接在网页内按分类浏览 **高清画廊**（带透明棋盘格底纹与灯箱放大）、在线播放 **OP/ED 视频与语音**、以及在 **剧情阅读器** 中按角色名/台词关键词实时检索。

可选参数：
```bash
python main.py web --host 127.0.0.1 --port 8765 --no-open-browser
```

### 2. 原生 PySide6 桌面 GUI

```bash
python main.py gui
```

启动独立暗色桌面窗口，支持：
- 直接将整个游戏文件夹或单个封包拖入窗口触发识别；
- 独立后台线程（`QThread`）高速解包，界面全程流畅不卡顿；
- 右侧内置 **资源列表与实时高清预览**、**剧情文本阅读器（带关键词过滤）** 与 **引擎/桥接状态面板**；
- 一键打开输出文件夹。

### 3. 高速命令行 CLI

```bash
# 查看所有已注册内置引擎及外部桥接工具（GARbro / FFmpeg）状态
python main.py engines

# 扫描并识别游戏目录或封包中的引擎与资源列表
python main.py inspect "D:\Games\MyGalgame"

# 一键高速解包整个游戏目录并按分类整理输出
python main.py extract "D:\Games\MyGalgame" -o "./extracted_output"

# 仅提取 CG、角色立绘 和 剧情文本（使用 12 线程）
python main.py extract "D:\Games\data.xp3" -o "./output" -c cg -c sprite -c script -w 12

# 开启 FFmpeg 自动将老旧 mpg/wmv/avi/ogv 视频转码为 mp4
python main.py extract "D:\Games\MyGalgame" -o "./output" --transcode-video
```

---

## 智能资源分类与输出结构

默认启用 `--organize`（按分类分目录保存），解包后的输出目录结构如下：

```text
extracted_output/
├── cg/                     # CG 插画（事件 CG / 结局 CG）
├── sprite/                 # 角色立绘（透明 PNG / 差分立绘）
├── bg/                     # 场景背景
├── video/                  # OP / ED / 过场动画
├── audio/                  # BGM / 角色语音 / 音效
├── script/                 # 原始剧本文件 + 清洗汇总后的可读文本
│   ├── all_dialogues.txt   # 按文件与角色整理好的可读剧情文本
│   └── all_dialogues.json  # 结构化对话数据（含 speaker / text / source_file / line_number）
├── ui/                     # 按钮 / 图标 / 对话框等 UI 素材
└── other/                  # 其他未归类资源
```

---

## 外部工具桥接（GARbro & FFmpeg）

1. **GARbro CLI（可选，用于冷门强加密商业引擎）**：
   - 将 `GARbro.Console.exe` 放置于项目目录下的 `tools/GARbro/GARbro.Console.exe`，或配置系统环境变量 `GARBRO_CONSOLE_PATH` 指向其路径。
   - 当内置解析器遇到未知强加密封包时，GalUnpacker 会自动调用 GARbro 完成底层解包，并继续执行图像转 PNG、智能分类与画廊预览。
2. **FFmpeg（可选，用于视频转码）**：
   - 自动检测系统 `PATH` 中的 `ffmpeg` 或 Python 环境中的 `imageio-ffmpeg`。
   - 开启视频转码选项后，自动将 `.mpg` / `.mpeg` / `.wmv` / `.avi` / `.ogv` 等老旧引擎视频转换为通用 H.264 `.mp4`。

---

## 自定义引擎插件开发

GalUnpacker 采用开放的插件注册机制，你可以轻松新增任意自定义引擎解析器：

1. 继承 `galunpacker.engines.base.BaseArchiveEngine`；
2. 实现 `can_handle(path, header)`、`list_entries(path)`、`read_entry(path, entry)` 三个方法；
3. 将插件注册到 `galunpacker.core.registry.registry`（或通过 `registry.load_external_plugins(Path("my_plugins"))` 动态加载整个目录中的 `.py` 插件）。

```python
from pathlib import Path
from galunpacker.core.models import ArchiveEntry
from galunpacker.engines.base import BaseArchiveEngine

class MyCustomEngine(BaseArchiveEngine):
    engine_id = "my_custom"
    name = "My Custom VN Engine"
    extensions = (".mypak",)
    description = "自定义封包解析插件"

    def can_handle(self, path: Path, header: bytes) -> bool:
        return header.startswith(b"MYPK")

    def list_entries(self, path: Path) -> list[ArchiveEntry]:
        ...

    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes:
        ...
```

---

## 目录结构

```text
galgames-packagedown/
├── main.py                              # 统一入口（CLI / Web Studio / PySide6 GUI）
├── pyproject.toml                       # 项目元数据与打包配置
├── requirements.txt                     # 依赖清单
├── README.md                            # 项目详细说明文档
├── galunpacker/
│   ├── core/
│   │   ├── models.py                    # 核心数据结构（ArchiveEntry / AssetCategory / ExtractResult 等）
│   │   ├── registry.py                  # 引擎插件注册表与自动探测管道
│   │   ├── classifier.py                # 智能资源分类器（路径 + 分辨率 + Alpha 透明通道）
│   │   └── extractor.py                 # 多线程并行扫描与解包调度核心
│   ├── engines/                         # 12 套内置多引擎原生解析器
│   │   ├── base.py
│   │   ├── kirikiri_xp3.py
│   │   ├── renpy_rpa.py
│   │   ├── artemis_pfs.py
│   │   ├── rpgmaker.py
│   │   ├── nscripter.py
│   │   ├── bgi_arc.py
│   │   ├── majiro_arc.py
│   │   ├── yuris_ypf.py
│   │   ├── catsystem_int.py
│   │   ├── unity_engine.py
│   │   ├── standard_archive.py
│   │   └── generic_carver.py
│   ├── decoders/
│   │   ├── image_decoder.py             # 原生 TLG5/TLG0 解码器 + Pillow 通用转 PNG
│   │   └── script_parser.py             # 多引擎剧本解析与 TXT/JSON 导出
│   ├── bridges/
│   │   └── external_tools.py            # GARbro CLI 与 FFmpeg 自动探测与调用桥接
│   ├── cli/
│   │   └── app.py                       # Typer + Rich 命令行界面
│   ├── web/
│   │   ├── server.py                    # FastAPI 后端 API 与异步任务管理
│   │   └── static/                      # 离线暗色系 Web Studio 前端（HTML / CSS / JS）
│   └── gui/
│       └── main_window.py               # 原生 PySide6 桌面 GUI 窗口
└── tests/
    └── test_all_engines.py              # 全引擎、解码器、分类器与 Web API 自动化测试
```

---

## 运行自动化测试

```bash
python -m unittest discover -s tests -v
```

测试套件会动态生成真实的二进制封包样本（XP3、RPA-3.0、PFS8 SHA-1、BGI ARC20、Majiro V3、nscript.dat、TLG5 图像、未知 `.pak` 特征流及 RPG Maker JSON 剧本），端到端验证解包、解密、分类、剧情导出与 FastAPI 接口。

---

## 免责声明

本工具仅用于技术学习、游戏资源研究与个人正版游戏的本地素材备份与欣赏。请尊重游戏开发商及画师、声优、剧本家的知识产权，**切勿将解包提取的资源用于任何商业用途或未经授权的二次分发**。
