# YouTube Single-Video Downloader

A simple Windows desktop app (Python + Tkinter) that downloads **one** YouTube video you own or are authorized to download. Built on [yt-dlp](https://github.com/yt-dlp/yt-dlp) and FFmpeg.

> **Use responsibly.** Only download videos you own or have permission to download, and follow the platform's terms. This tool does not bypass logins, DRM, paywalls, or other access restrictions.

## Features

- Accepts a single video link and never downloads a whole playlist, even if the URL contains `&list=` or `&index=`
- Quality choices are built from the formats YouTube actually offers (no hardcoded format IDs)
- Merges video and audio with FFmpeg, with MP3 and original-audio options
- Progress bar, cancel button, and Windows-safe filenames
- Built-in setup check for Python, yt-dlp, JavaScript runtime, FFmpeg, and network
- Clear error messages for unavailable formats, network problems, missing dependencies, and restricted videos

## Requirements

- Windows 10/11 and Python 3.10+
- A JavaScript runtime: [Deno](https://deno.com) 2.3+ (recommended) or Node.js 22+
- [FFmpeg](https://ffmpeg.org) (for merged video and MP3)

## Installation

```powershell
git clone https://github.com/YOUR_USERNAME/youtube-downloader.git
cd youtube-downloader
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt

winget install DenoLand.Deno
winget install Gyan.FFmpeg
```

Close and reopen your terminal after installing Deno and FFmpeg so PATH refreshes.

## Usage

```powershell
python downloader.py --diagnose   # check your setup
python downloader.py              # start the app
```

1. Paste a YouTube video link and choose a save folder.
2. Click **Check video** and pick a quality.
3. Tick the permission box and click **Download**.

## Troubleshooting

| Problem | Fix |
|---|---|
| `deno is not recognized` | Install Deno, then reopen the terminal |
| `No supported JavaScript runtime` | Install Deno or Node 22+, then run `python -m pip install -U "yt-dlp[default]"` |
| `Requested format is not available` | Usually a missing JS runtime or outdated yt-dlp; run `--diagnose` |
| Audio only, no video | Install FFmpeg and reopen the terminal |

## License

Choose a license (for example MIT) and add a `LICENSE` file.
