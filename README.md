<div align="center">

<img src="./assets/logo.svg" width="128" alt="Fluex logo" />

# Fluex

把视频变成可检索、可提问的本地知识库

**中文** | [English](README_EN.md)

[![最新版本](https://img.shields.io/github/v/release/Henrykeep/Fluex?include_prereleases&label=%E6%9C%80%E6%96%B0%E7%89%88%E6%9C%AC&color=2563EB)](https://github.com/Henrykeep/Fluex/releases)
[![下载量](https://img.shields.io/github/downloads/Henrykeep/Fluex/total?label=%E4%B8%8B%E8%BD%BD%E9%87%8F&color=16A34A)](https://github.com/Henrykeep/Fluex/releases)
[![Stars](https://img.shields.io/github/stars/Henrykeep/Fluex?style=flat&color=EAB308)](https://github.com/Henrykeep/Fluex/stargazers)
[![QQ群](https://img.shields.io/badge/QQ%E7%BE%A4-%E5%8A%A0%E5%85%A5%E4%BA%A4%E6%B5%81-12B7F5)](https://qm.qq.com/q/nxKBApDVF)

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=222)
![faster--whisper](https://img.shields.io/badge/faster--whisper-Local%20ASR-2E8B57)
![Deepgram](https://img.shields.io/badge/Deepgram-Cloud%20ASR-13EF93)
![License](https://img.shields.io/github/license/Henrykeep/Fluex?label=License)

### [Fluex 在线版](https://vsummary.net/g/readme)

**不想自己部署？** 直接打开 [vsummary.net](https://vsummary.net/g/readme)，无需安装环境，每天还有免费额度可以领取。<br />
（目前仍是早期开发版，遇到问题欢迎反馈。）

<a href="https://vsummary.net/g/readme"><img src="https://img.shields.io/badge/%E7%AB%8B%E5%8D%B3%E4%BD%93%E9%AA%8C-FLUEX%20CLOUD-2563EB?style=for-the-badge" alt="立即体验 Fluex Cloud" /></a>

<a href="https://vsummary.net/g/readme"><img src="./assets/showcase-home.png" width="860" alt="Fluex 在线版首页" /></a>

</div>

---

## Fluex 是什么

Fluex 是一款**本地优先**的视频 AI 总结工具。导入视频后，它会自动完成语音转写，并生成 AI 概况、章节纪要、思维导图、知识卡片和笔记；你可以围绕单个视频或整个系列提问，把长课程、讲座、播客和会议录像变成真正可检索的知识库。

视频、转写、摘要和知识索引都保存在本机。除了调用你自己配置的模型服务外，内容不会上传到任何第三方平台。

## 功能展示

### 视频工作区

一个视频处理完，会得到章节纪要和 AI 概括。其中的编号对应原视频里的出处，点击即可跳转。

<img src="./assets/showcase-workspace.png" alt="视频工作区：章节纪要和 AI 概括" />

### 思维导图和知识卡片

同一个视频还能生成思维导图和知识卡片。面板可以左右或上下拆分，自由组合多面板使用。

<img src="./assets/showcase-mindmap-cards.png" alt="思维导图和知识卡片" />

### 系列问答

把几个视频放进一个系列，就能一起提问。回答会综合每个视频的内容，编号可以直接跳转到原文位置。

<img src="./assets/showcase-series-chat.png" alt="围绕整个系列提问" />

### 浏览器插件

在 Bilibili 看视频时，浏览器侧边栏会直接显示当前视频的 AI 概括、章节、思维导图和知识卡片。安装方法见[浏览器插件教程](docs/browser-extension.md)。

<img src="./assets/showcase-browser-extension.png" alt="浏览器插件：在 Bilibili 页面旁边查看 AI 概括" />

<details>
<summary><b>MCP：让 AI 助手整理本地录音</b></summary>

<br />

接入 MCP 后，AI 助手可以创建系列、导入本地媒体、发起处理并导出 Markdown。下面是把两段录音整理成一份结构化总结的过程。

<img src="./assets/showcase-mcp-recording-summary.gif" alt="MCP 处理并总结本地录音" />

</details>

## 核心特性

- **把视频变成知识库**：自动转写并整理出 AI 概况、章节纪要和关键结论，之后可以直接围绕内容提问，也可以一键导出 Markdown。
- **按系列管理学习资料**：适合课程、讲座、播客、会议录像等成组视频。可以在一个系列里批量处理视频，并从系列视角理解整体内容。
- **单视频深度阅读**：每个视频都有独立工作区，集中了原视频、AI 概况、章节摘要、思维导图、知识卡片和笔记，适合精读长视频。
- **章节与转写一键跳转**：点击章节卡，或展开后的任意转写段落，视频会跳到对应时间并自动播放；问答中的编号引用同样可以跳转。
- **围绕内容对话**：可以在单视频或整个系列范围内提问，回答基于已经整理好的转写、摘要、笔记和知识卡片。
- **本地 / 云端转写任选**：支持本地 Faster-Whisper、whisper.cpp，也支持云端 Deepgram、阿里云百炼。云端 ASR 免下载本地模型、不依赖本机 GPU，配置 API Key 即可使用。
- **多平台导入**：支持本地视频，以及 Bilibili（含合集，可使用扫码登录）、YouTube、抖音链接导入。抖音目前只支持单个视频，不支持合集。
- **五套界面风格**：Lumen、iOS、OpenAI、Claude、Notion 五套完整设计，搭配浅色 / 深色 / 跟随系统主题，选择会保存在当前设备。
- **MCP 自动化工作流**：通过 MCP 工具让 AI 助手创建和管理视频系列，导入本地媒体或 Bilibili 链接，跟踪处理进度，并导出 Markdown。
- **本地优先**：原始视频、转写结果、摘要、笔记和知识索引都保存在本地目录；除了调用你配置的模型供应商外，不需要把视频上传到第三方平台。
- **低门槛启动**：Windows 提供 CPU / GPU 两种整合包，下载解压后运行 `start.bat` 即可使用。

---

## 快速开始

### Windows 整合包（推荐）

从 [GitHub Releases](https://github.com/Henrykeep/Fluex/releases) 下载 CPU 或 GPU 整合包，解压后运行 `start.bat`。整合包内置 MySQL、浏览器插件和抖音解析组件，启动后在网页中配置模型供应商即可。

### 从源码运行

完整的环境、硬件与模型配置说明见[安装文档](docs/installation.md)。

**Windows + NVIDIA 显卡**

```powershell
git clone https://github.com/Henrykeep/Fluex.git
cd Fluex
conda env create -f environment.yml
conda activate vsummary
python -m pip install --no-deps -r requirements.nodeps.txt
cd src/frontend
npm install
cd ../..
start.bat
```

**Windows + AMD 显卡**：使用 `environment.cpu.yml` 创建环境，并为 GPU 转写编译 Vulkan 版 `whisper-cli`，详见[安装文档](docs/installation.md#windows--amd-显卡)。

**macOS / Apple Silicon**（使用 whisper.cpp + Metal 转写）：

```bash
brew install mysql@8.4 whisper-cpp ffmpeg node@22
git clone https://github.com/Henrykeep/Fluex.git
cd Fluex
conda env create -f environment.cpu.yml
conda activate vsummary
python -m pip install --no-deps -r requirements.nodeps.txt
cd src/frontend && npm ci && npm run build && cd ../..
./start.command
```

`start.command` 会启动私有 MySQL 实例、执行数据库迁移并打开 `http://127.0.0.1:4173`。

### 云端 ASR（可选）

如果不想下载本地语音模型，可以在设置页或 `config/settings.toml` 中把 ASR 切换为 Deepgram（默认 `nova-3`）或阿里云百炼（`paraformer-v2`），并填入对应的 API Key。详细步骤见[不想配置本地 ASR](docs/installation.md#不想配置本地-asr)。

### 源码版 MySQL

源码版需要 MySQL 8.4 runtime，但不需要注册 Windows 服务。`start.bat` 会依次从 `VSUMMARY_MYSQL_HOME`、系统 `PATH`、`%ProgramFiles%\MySQL` 查找 MySQL，找到后由 Fluex 在本机回环地址启动私有实例并管理迁移。自动发现失败时，执行：

```bat
setx VSUMMARY_MYSQL_HOME "D:\tools\mysql-8.4.9-winx64"
```

### 抖音解析

抖音链接默认用 [F2](https://github.com/Johnserf-Seed/f2) 解析和下载（yt-dlp 访问抖音经常被拒绝）。整合包已自带 F2；源码版装完依赖后还需要单独安装一次：

```bat
python -m pip install --no-deps -r requirements.nodeps.txt
```

不想安装 F2 时，可以在 `config/settings.toml` 里改回 yt-dlp：

```toml
[external_import.douyin]
source = "ytdlp"   # 默认 "f2"
```

两种方式都需要先在导入界面完成 Cookie 登录。

## 浏览器插件

Fluex 提供 Chrome 浏览器插件。观看 Bilibili 视频时，可以直接在浏览器侧边栏中查看 AI 概况、章节、思维导图、知识卡片和笔记，并围绕当前视频提问。

整合包解压后，插件位于 `extensions/bilibili-sidepanel`。启动 Fluex 后，在 Chrome 的扩展程序页面选择「加载已解压的扩展程序」，然后选中这个文件夹即可。

- [浏览器插件安装与使用教程](docs/browser-extension.md)

## 数据目录

- `%LOCALAPPDATA%\VSummary\blobs/`：当前版本的视频和二进制制品；设置 `VSUMMARY_DATA` 时使用指定的数据根目录
- `videos/`、`workspace/`：旧版本的原始视频和工作产物；旧目录导入由「设置 → 应用更新 → 旧版数据迁移」启动
- `data/models/`：本地模型文件

## 常见问题

常见问题见 [docs/questions.md](docs/questions.md)。

## Star 趋势

如果 Fluex 帮你省下了看视频的时间，欢迎点个 Star。

<a href="https://star-history.com/#Henrykeep/Fluex&Date">
  <img src="https://api.star-history.com/svg?repos=Henrykeep/Fluex&type=Date" width="600" alt="Fluex Star 趋势" />
</a>

## 沟通和联系

- 遇到问题或有功能建议，欢迎提交 [GitHub Issues](https://github.com/Henrykeep/Fluex/issues)
- QQ 群：点击加入【Fluex 交流沟通群】：https://qm.qq.com/q/nxKBApDVF

<img src="./assets/qq-group-qrcode.jpg" width="240" alt="Fluex 交流群二维码" />

## 特别致谢

- [Linux Do](https://linux.do)
- [@maolilup](https://github.com/maolilup)（思维导图与导出）和 [@imexlovery](https://github.com/imexlovery)（macOS 构建、本地模型下载）贡献的代码
