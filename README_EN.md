<div align="center">

<img src="./assets/logo.svg" width="128" alt="Fluex logo" />

# Fluex

Turn long videos into a local knowledge base you can search and question.

[中文](README.md) | **English**

[![Stars](https://img.shields.io/github/stars/Henrykeep/Fluex?style=flat&color=EAB308)](https://github.com/Henrykeep/Fluex/stargazers)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=222)
![faster--whisper](https://img.shields.io/badge/faster--whisper-Local%20ASR-2E8B57)
![License](https://img.shields.io/github/license/Henrykeep/Fluex?label=License)

</div>

---

## What is Fluex

Fluex is a local-first video AI summarizer. After you import a video, it transcribes the audio and generates an AI overview, chapter notes, a mind map, knowledge cards and notes. You can ask questions about a single video or a whole series, turning long courses, talks, podcasts and meeting recordings into a searchable knowledge base.

Videos, transcripts, summaries and the search index stay on your machine by default. Nothing is uploaded anywhere except the requests sent to the model service you configure.

## Features

- **Videos become a searchable knowledge base.** Imported videos are transcribed and organized into an overview, chapters and key takeaways. You can then ask questions about the content and export everything as Markdown.
- **Series for courses and lectures.** Group related videos (courses, talks, podcasts, meeting recordings), process them in batch and look at the material as a whole.
- **Deep reading of a single video.** Every video has its own workspace with the player, AI overview, chapter summaries, mind map, knowledge cards and notes.
- **Jump straight to the source.** Click a chapter card or any transcript segment and the video seeks to that moment and starts playing.
- **Chat with your videos.** Ask about one video or a whole series; answers are grounded in the transcripts, summaries, notes and cards already generated.
- **Local or cloud transcription.** Use local Faster-Whisper or whisper.cpp, or a cloud provider such as Deepgram or Alibaba Cloud Bailian. Cloud ASR needs no local model download and no local GPU.
- **Import from links.** Bilibili (including collections, with QR login), YouTube and Douyin links are supported. Douyin currently supports single videos only, not collections.
- **Five UI themes.** Lumen, iOS, OpenAI, Claude and Notion, each with light, dark and system themes; the choice is saved on the current device.
- **MCP workflow.** AI assistants can create and manage series, import local media or Bilibili links, track progress and export Markdown through MCP tools.
- **Local first.** Videos, transcripts, summaries, notes and the search index stay in local folders. Nothing is uploaded anywhere except the requests sent to the model provider you configure.

## Quick start

> The Windows CPU/GPU bundles are not published on this repository yet (GitHub Releases is currently empty). Please install from source below.

### From source

All setups create a Conda environment named `vsummary`. Full details, including model downloads and configuration, are in [docs/installation.md](docs/installation.md) (Chinese).

**Windows + NVIDIA GPU**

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

**Windows + AMD GPU**: use `environment.cpu.yml` instead of `environment.yml`, and build a Vulkan `whisper-cli` from [whisper.cpp](https://github.com/ggml-org/whisper.cpp) for GPU transcription.

**macOS / Apple Silicon** (transcription via whisper.cpp with Metal; Intel Macs are untested):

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

`start.command` starts a private MySQL instance, runs migrations and opens `http://127.0.0.1:4173`.

### Windows bundle

Once the bundles are published, download the CPU or GPU build from [GitHub Releases](https://github.com/Henrykeep/Fluex/releases), unzip it and run `start.bat`. MySQL, the browser extension and the Douyin parser are included. Then open the web UI and configure your model provider in the settings page.

### Cloud ASR (optional)

If you do not want to download a local speech model, switch ASR to Deepgram (default `nova-3`) or Alibaba Cloud Bailian (`paraformer-v2`) in the settings page or `config/settings.toml`, and fill in the corresponding API key. See [Using cloud ASR](docs/installation.md#不想配置本地-asr) for details (Chinese).

### MySQL for source installs

The source version needs a MySQL 8.4 runtime, but not a system service. `start.bat` looks for it in `VSUMMARY_MYSQL_HOME`, then `PATH`, then `%ProgramFiles%\MySQL`, and runs its own private instance on the loopback address. If auto-detection fails:

```bat
setx VSUMMARY_MYSQL_HOME "D:\tools\mysql-8.4.9-winx64"
```

### Douyin links

Douyin links are parsed with [F2](https://github.com/Johnserf-Seed/f2) by default, because yt-dlp is often blocked there. The Windows bundle ships with F2; source installs get it from `requirements.nodeps.txt` (the `pip install --no-deps` step above). To switch back to yt-dlp, edit `config/settings.toml`:

```toml
[external_import.douyin]
source = "ytdlp"   # default: "f2"
```

Either way, click "Get Cookie" in the import dialog and log in to Douyin first.

## Browser extension

In the Windows bundle the extension is in `extensions/bilibili-sidepanel`. Start Fluex, open `chrome://extensions`, enable developer mode, choose "Load unpacked" and select that folder. See the [extension guide](docs/browser-extension.md) (Chinese).

## Data locations

- `%LOCALAPPDATA%\VSummary\blobs/`: videos and binary artifacts. Set `VSUMMARY_DATA` to use a different data root.
- `data/models/`: local model files.

## FAQ

See [docs/questions.md](docs/questions.md) (Chinese).

## Feedback

Questions and feedback are welcome in [GitHub Issues](https://github.com/Henrykeep/Fluex/issues).

## License

Apache License 2.0. See [LICENSE](LICENSE).
