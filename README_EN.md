<div align="center">

<img src="./assets/logo.svg" width="112" alt="Fluex" />

# Fluex

**Watch it once. Keep it forever.**

`Local-first` · `Apache-2.0` · `Python 3.11` · `React 19`

[中文](README.md)

</div>

---

Fluex is not a video player with a summary button. It takes an imported video apart, organizes it, indexes it, and hands you reference material you can revisit: text with sources, chapters you can jump to, answers you can question, output you can take away.

## How a video moves through Fluex

| Stage | What happens | What you get |
| --- | --- | --- |
| Import | Local files or Bilibili / YouTube / Douyin links; Bilibili collections and QR login are supported, Douyin currently supports single videos | Media to process |
| Transcribe | Local Faster-Whisper / whisper.cpp, or cloud Deepgram / Alibaba Cloud Bailian | Timestamped transcript |
| Structure | AI overview, chapter notes, mind map, knowledge cards | Readable notes |
| Index and ask | Questions across one video or a whole series | Answers with citations |
| Export | One-click Markdown | Material you can take away |

## Where it runs

- **Web workspace** — the full multi-panel reading and editing interface, built for working through a course.
- **Chrome side panel** — see the current Bilibili video's results without leaving the page.
- **MCP** — let an AI assistant create series, import media, start processing and export Markdown.

## Design choices

- **Local first.** Videos, transcripts, summaries, notes and the index stay on your machine; the network is used only for the model service you configure, link imports, model downloads and update checks.
- **Traceable citations.** Numbers in chapter notes and answers point to the source moment; click to return to it.
- **Interchangeable transcription.** Local or cloud, depending on GPU, privacy and cost.
- **Interchangeable interface.** Five themes — Lumen, iOS, OpenAI, Claude and Notion — with light, dark and system modes.

## Running it

Requirements: Python 3.11, Node.js 22.12+, MySQL 8.4. On Windows, the source install starts and manages its own private MySQL instance.

```bash
git clone https://github.com/Henrykeep/Fluex.git
cd Fluex
```

Environment creation, dependencies, models and platform differences are covered in [docs/installation.md](docs/installation.md) (Chinese). When ready:

- Windows: run `start.bat`
- macOS: run `./start.command`

Open `http://127.0.0.1:4173` once the service is ready.

> GitHub Releases is currently empty; the Windows bundle has not been published yet.

## Configuration and docs

- Model provider and API key: the in-app Settings page
- Transcription, embedding and data directories: [docs/installation.md](docs/installation.md)
- Browser extension: [docs/browser-extension.md](docs/browser-extension.md)
- FAQ: [docs/questions.md](docs/questions.md)

## Built with

Python 3.11 · React 19 · MySQL 8.4 · Faster-Whisper / whisper.cpp · Deepgram / Alibaba Cloud Bailian · MCP

## Feedback

Questions and suggestions are welcome in [GitHub Issues](https://github.com/Henrykeep/Fluex/issues).

## License

Apache License 2.0. See [LICENSE](LICENSE).
