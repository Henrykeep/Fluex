<div align="center">

<img src="./assets/logo.svg" width="112" alt="Fluex" />

# Fluex

**视频看一遍，信息随时查。**

`本地优先` · `Apache-2.0` · `Python 3.11` · `React 19`

[English](README_EN.md)

</div>

---

Fluex 不是一个“视频播放器 + 摘要按钮”。它把导入的视频拆开、整理、建立索引，最后交给你一份可以反复查阅的资料：文字有出处，章节能跳转，问题能追问，结果能带走。

## 处理流程

| 阶段 | 做什么 | 产出 |
| --- | --- | --- |
| 导入 | 本地文件，或 Bilibili / YouTube / 抖音链接；Bilibili 支持合集与扫码登录，抖音目前支持单个视频 | 待处理的媒体 |
| 转写 | 本地 Faster-Whisper / whisper.cpp，或云端 Deepgram / 阿里云百炼 | 带时间点的文字稿 |
| 结构化 | AI 概况、章节纪要、思维导图、知识卡片 | 可阅读的笔记 |
| 索引与问答 | 在单个视频或整个系列范围内提问 | 带引用的回答 |
| 导出 | 一键整理为 Markdown | 可带走的知识 |

## 在哪些地方使用

- **Web 工作区**：完整的多面板阅读与编辑界面，适合系统学习一门课程。
- **Chrome 侧边栏**：在 Bilibili 视频页直接查看当前视频的整理结果。
- **MCP**：让 AI 助手创建系列、导入媒体、发起处理并导出 Markdown。

## 设计取向

- **本地优先**：视频、文字稿、摘要、笔记和索引默认留在本机；联网仅用于你配置的模型服务、链接导入、模型下载与应用版本检查。
- **引用可回溯**：章节与问答中的编号指向原视频时间点，点击即可回到出处。
- **转写可替换**：本地和云端两条路线，按显卡、隐私和成本自由选择。
- **界面可换**：Lumen、iOS、OpenAI、Claude、Notion 五套主题，支持浅色、深色与跟随系统。

## 运行

要求：Python 3.11、Node.js 22.12+、MySQL 8.4。Windows 源码版会自行启动并管理私有 MySQL 实例。

```bash
git clone https://github.com/Henrykeep/Fluex.git
cd Fluex
```

环境创建、依赖安装、模型下载和平台差异见 [安装文档](docs/installation.md)。准备好后：

- Windows：运行 `start.bat`
- macOS：运行 `./start.command`

服务就绪后打开 `http://127.0.0.1:4173`。

> GitHub Releases 目前为空，Windows 整合包尚未发布。

## 配置与文档

- 模型供应商与 API Key：应用内「设置」页面
- 转写、Embedding、数据目录：[安装文档](docs/installation.md)
- 浏览器插件安装：[插件文档](docs/browser-extension.md)
- 常见问题：[docs/questions.md](docs/questions.md)

## 技术构成

Python 3.11 · React 19 · MySQL 8.4 · Faster-Whisper / whisper.cpp · Deepgram / 阿里云百炼 · MCP

## 反馈

问题和建议请提交 [GitHub Issues](https://github.com/Henrykeep/Fluex/issues)。

## 许可证

Apache License 2.0，见 [LICENSE](LICENSE)。
