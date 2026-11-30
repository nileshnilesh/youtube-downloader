"""
Single-video YouTube downloader for Windows (Python 3.10+, yt-dlp, Tkinter).

USE ONLY for videos you own or are authorized to download, and in line with
the platform's terms. This program does not bypass logins, DRM, paywalls,
age/member restrictions or any other access control.

Run the app:        python downloader.py
Check your setup:   python downloader.py --diagnose
"""
from __future__ import annotations

import importlib.util
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import yt_dlp
    from yt_dlp.utils import DownloadCancelled, DownloadError
except ImportError:  # yt-dlp not installed in this Python environment
    yt_dlp = None
    DownloadCancelled = DownloadError = Exception

MIN_YTDLP = (2025, 11, 12)          # first version with external JS runtime support
MIN_RUNTIME = {"deno": (2, 3), "node": (22, 0)}   # per yt-dlp-ejs requirements
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OUTPUT_TEMPLATE = "%(title).100s [%(id)s].%(ext)s"   # short, unique, Windows-safe


# ----------------------------------------------------------------------------
# URL handling: always reduce the link to ONE video, never a playlist
# ----------------------------------------------------------------------------
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def clean_youtube_url(raw: str) -> tuple[str, bool]:
    """Return (clean_single_video_url, had_playlist_params). Raises ValueError."""
    raw = (raw or "").strip().strip("\"'")
    if not raw:
        raise ValueError("Please paste a YouTube video link first.")
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if not (host in ("youtu.be", "youtube.com", "youtube-nocookie.com")
            or host.endswith(".youtube.com")):
        raise ValueError("That does not look like a YouTube link (youtube.com or youtu.be).")

    query = parse_qs(parsed.query)
    parts = [p for p in parsed.path.split("/") if p]
    video_id = None
    if host == "youtu.be" and parts:
        video_id = parts[0]
    elif query.get("v"):
        video_id = query["v"][0]
    elif len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
        video_id = parts[1]

    if not video_id or not _ID_RE.match(video_id):
        if "list" in query:
            raise ValueError(
                "This is a playlist link with no specific video. Open the single "
                "video you want and copy its link (it should contain 'watch?v=...').")
        raise ValueError("Could not find a video ID in that link.")

    had_playlist = "list" in query or "index" in query
    return f"https://www.youtube.com/watch?v={video_id}", had_playlist


# ----------------------------------------------------------------------------
# Dependency detection (Deno / Node / FFmpeg)
# ----------------------------------------------------------------------------
def _find_exe(name: str, extra_paths: tuple[Path, ...] = ()) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for p in extra_paths:
        if p.is_file():
            return str(p)
    return None


def _first_line(cmd: list[str]) -> str | None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                           creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or r.stderr or "").strip()
        return out.splitlines()[0] if out else None
    except Exception:
        return None


def _parse_version(text: str | None) -> tuple[int, ...] | None:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    return tuple(int(x) for x in m.groups(default="0")) if m else None


def _runtime_candidates() -> dict[str, tuple[Path, ...]]:
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    return {
        # Deno's own installer puts deno.exe here; it may not be on PATH yet.
        "deno": (Path.home() / ".deno" / "bin" / "deno.exe",),
        "node": (pf / "nodejs" / "node.exe",),
    }


def detect_js_runtimes() -> tuple[dict, list[str]]:
    """Return (usable_runtimes_for_yt_dlp, human_readable_report_lines)."""
    usable: dict[str, dict] = {}
    report: list[str] = []
    for name, extras in _runtime_candidates().items():
        path = _find_exe(name, extras)
        if not path:
            report.append(f"[MISSING] {name}: not found")
            continue
        line = _first_line([path, "--version"])
        ver = _parse_version(line)
        if ver is None:
            report.append(f"[WARN]    {name}: found at {path} but could not run it")
        elif ver < MIN_RUNTIME[name]:
            need = ".".join(map(str, MIN_RUNTIME[name]))
            report.append(f"[WARN]    {name}: version {line} is too old (need {need}+)")
        else:
            usable[name] = {"path": path}
            report.append(f"[OK]      {name}: {line}  ({path})")
    return usable, report


def _ffmpeg_extras(name: str) -> tuple[Path, ...]:
    """Places FFmpeg may live even if this terminal's PATH is not refreshed yet."""
    exe = name + ".exe"
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    cands = [local / "Microsoft" / "WinGet" / "Links" / exe, Path("C:/ffmpeg/bin") / exe]
    pkgs = local / "Microsoft" / "WinGet" / "Packages"
    if pkgs.is_dir():
        cands += list(pkgs.glob(f"Gyan.FFmpeg*/ffmpeg-*/bin/{exe}"))
    return tuple(cands)


def ffmpeg_dir() -> str | None:
    """Folder containing both ffmpeg and ffprobe, or None."""
    a = _find_exe("ffmpeg", _ffmpeg_extras("ffmpeg"))
    b = _find_exe("ffprobe", _ffmpeg_extras("ffprobe"))
    if a and b:
        return str(Path(a).parent)
    return None


def detect_ffmpeg() -> tuple[bool, list[str]]:
    report = []
    ok = True
    for name in ("ffmpeg", "ffprobe"):
        path = _find_exe(name, _ffmpeg_extras(name))
        if path:
            report.append(f"[OK]      {name}: {_first_line([path, '-version']) or path}")
        else:
            ok = False
            report.append(f"[MISSING] {name}: not found")
    return ok, report


def run_diagnostics() -> str:
    L: list[str] = [f"Python: {sys.version.split()[0]} ({sys.executable})"]
    if sys.version_info < (3, 10):
        L.append("[WARN]    Python 3.10 or newer is required by current yt-dlp.")

    if yt_dlp is None:
        L.append("[MISSING] yt-dlp is not installed in THIS Python environment.")
        L.append('          Fix: python -m pip install -r requirements.txt')
        L.append('          (Make sure the .venv is activated: .\\.venv\\Scripts\\Activate.ps1)')
    else:
        ver_text = yt_dlp.version.__version__
        ver = _parse_version(ver_text)
        if ver and ver < MIN_YTDLP:
            L.append(f"[WARN]    yt-dlp {ver_text} is too old for YouTube.")
            L.append('          Fix: python -m pip install -U "yt-dlp[default]"')
        else:
            L.append(f"[OK]      yt-dlp {ver_text}")
        if importlib.util.find_spec("yt_dlp_ejs"):
            L.append("[OK]      yt-dlp-ejs (challenge solver) installed")
        else:
            L.append("[MISSING] yt-dlp-ejs. Fix: python -m pip install -U \"yt-dlp[default]\"")

    usable, rt_report = detect_js_runtimes()
    L += rt_report
    if not usable:
        L += [
            "",
            "No usable JavaScript runtime. YouTube downloads will probably fail with",
            "'Requested format is not available' or 'No supported JavaScript runtime'.",
            "Option 1 (recommended): winget install DenoLand.Deno",
            "   or: irm https://deno.land/install.ps1 | iex",
            "Option 2 (alternative): winget install OpenJS.NodeJS.LTS   (needs Node 22+)",
            "Then CLOSE and REOPEN the VS Code terminal so PATH refreshes, and re-check.",
            "",
        ]

    ff_ok, ff_report = detect_ffmpeg()
    L += ff_report
    if not ff_ok:
        L += ["Without FFmpeg only pre-merged (usually lower-quality) formats and original",
              "audio can be saved. Install: winget install Gyan.FFmpeg  (then reopen terminal)"]

    try:
        socket.create_connection(("www.youtube.com", 443), timeout=6).close()
        L.append("[OK]      Network: can reach www.youtube.com")
    except OSError as e:
        L.append(f"[WARN]    Network: cannot reach www.youtube.com ({e})")
    return "\n".join(L)


# ----------------------------------------------------------------------------
# Format choices built from what YouTube ACTUALLY offers (no hardcoded IDs)
# ----------------------------------------------------------------------------
def _has_v(f: dict) -> bool:
    return (f.get("vcodec") or "none") != "none"


def _has_a(f: dict) -> bool:
    return (f.get("acodec") or "none") != "none"


def build_choices(info: dict, has_ffmpeg: bool) -> list[tuple[str, str, str]]:
    """Return [(label, yt-dlp format selector, mode)]; mode is video/audio/mp3.
    An empty list means YouTube returned no playable formats."""
    fmts = info.get("formats") or []
    if not any(_has_v(f) or _has_a(f) for f in fmts):
        return []
    choices: list[tuple[str, str, str]] = []
    if has_ffmpeg:
        heights = sorted({f["height"] for f in fmts if _has_v(f) and f.get("height")},
                         reverse=True)
        if heights:
            choices.append(("Best quality (video + audio, merged by FFmpeg)", "bv*+ba/b", "video"))
            for h in heights:
                choices.append((f"Up to {h}p (merged by FFmpeg)",
                                f"bv*[height<={h}]+ba/b[height<={h}]", "video"))
    else:
        heights = sorted({f["height"] for f in fmts
                          if _has_v(f) and _has_a(f) and f.get("height")}, reverse=True)
        if heights:
            choices.append(("Best single-file video (no FFmpeg needed)", "b", "video"))
            for h in heights:
                choices.append((f"Up to {h}p single file (no FFmpeg needed)",
                                f"b[height<={h}]", "video"))
    if any(_has_a(f) for f in fmts):
        choices.append(("Audio only (original format, no conversion)", "ba/b", "audio"))
        if has_ffmpeg:
            choices.append(("Audio only converted to MP3 (needs FFmpeg)", "ba/b", "mp3"))
    return choices


# ----------------------------------------------------------------------------
# Friendly error messages
# ----------------------------------------------------------------------------
def explain_error(raw: str) -> tuple[str, str]:
    m = raw.lower()
    rules: list[tuple[tuple[str, ...], str, str]] = [
        (("javascript runtime", "js challenge", "challenge solving failed", "ejs"),
         "JavaScript runtime problem",
         "yt-dlp needs Deno (or Node 22+) to read YouTube's player.\n"
         "Click 'Check setup' to see what is missing. Install with:\n"
         "  winget install DenoLand.Deno\n"
         "then close and reopen VS Code's terminal and restart this app."),
        (("requested format is not available",),
         "Requested format is not available",
         "YouTube returned no playable stream for that choice. This app never uses fixed "
         "format IDs, so the usual causes are:\n"
         "1) No working JavaScript runtime (only thumbnails are listed) -> click 'Check setup'.\n"
         "2) yt-dlp is outdated -> python -m pip install -U \"yt-dlp[default]\"\n"
         "3) FFmpeg is missing and you asked for a quality that needs merging.\n"
         "4) The video itself has restrictions."),
        (("drm",), "DRM-protected video",
         "This video uses DRM. It cannot be downloaded by this tool and no workaround is provided."),
        (("private video", "members-only", "members only", "join this channel",
          "sign in to confirm", "confirm your age", "age-restricted", "log in", "login required",
          "video unavailable", "not available in your country", "blocked it", "copyright",
          "has been removed", "this video is not available", "premiere", "live event"),
         "Restricted or unavailable video",
         "YouTube is not allowing anonymous access to this video (private, members-only, "
         "age-gated, region-locked, removed, or bot-check). This tool does not bypass "
         "restrictions. If it is YOUR video, download the original from YouTube Studio "
         "(Content -> video -> three dots -> Download) or use Google Takeout."),
        (("getaddrinfo failed", "unable to download", "timed out", "connection", "ssl",
          "http error 429", "http error 5", "network is unreachable", "temporary failure"),
         "Network problem",
         "Could not reach YouTube reliably. Check your internet/VPN/proxy/firewall, wait "
         "a minute and try again. HTTP 429 means too many requests; wait before retrying."),
        (("ffmpeg", "ffprobe"), "FFmpeg is missing",
         "This quality needs FFmpeg to merge video and audio (or convert to MP3).\n"
         "Install: winget install Gyan.FFmpeg, then reopen the terminal and the app."),
        (("permission denied", "winerror 5", "access is denied"), "Cannot write to folder",
         "Windows would not let the app write there. Choose another folder (e.g. Documents), "
         "and make sure the file is not open in another program."),
        (("no space left",), "Disk full", "There is not enough free disk space."),
    ]
    for keys, title, advice in rules:
        if any(k in m for k in keys):
            return title, advice
    return "Download failed", "Unexpected error. See the log below for the technical details."


def _fmt_bytes(n) -> str:
    if not n:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return "?"


def _fmt_time(sec) -> str:
    if sec is None:
        return "?"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class _QueueLogger:
    """Sends yt-dlp's own messages to the GUI log."""

    def __init__(self, q: queue.Queue):
        self.q = q

    def debug(self, msg):
        if not str(msg).startswith("[debug]"):
            self.q.put(("log", str(msg)))

    info = debug

    def warning(self, msg):
        self.q.put(("log", f"WARNING: {msg}"))

    def error(self, msg):
        self.q.put(("log", f"ERROR: {msg}"))


# ----------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------
def run_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class App:
        def __init__(self, root: tk.Tk):
            self.root = root
            root.title("YouTube Single-Video Downloader (authorized videos only)")
            root.geometry("820x640")
            self.q: queue.Queue = queue.Queue()
            self.cancel_event = threading.Event()
            self.busy = False
            self.choices: list[tuple[str, str, str]] = []
            self.clean_url: str | None = None
            self.has_ffmpeg = False
            self.runtimes: dict = {}
            self.last_file: str | None = None

            self.url_var = tk.StringVar()
            self.folder_var = tk.StringVar(value=str(Path(__file__).resolve().parent / "downloads"))
            self.auth_var = tk.BooleanVar(value=False)
            self._build()
            self._refresh_deps(log=True)
            self._poll()

        # ---- layout
        def _build(self):
            f = ttk.Frame(self.root, padding=12)
            f.pack(fill="both", expand=True)
            f.columnconfigure(1, weight=1)

            ttk.Label(f, text="Video link:").grid(row=0, column=0, sticky="w", pady=3)
            ttk.Entry(f, textvariable=self.url_var).grid(row=0, column=1, sticky="ew", padx=6)
            ttk.Button(f, text="Paste", command=self._paste).grid(row=0, column=2)

            ttk.Label(f, text="Save to:").grid(row=1, column=0, sticky="w", pady=3)
            ttk.Entry(f, textvariable=self.folder_var).grid(row=1, column=1, sticky="ew", padx=6)
            ttk.Button(f, text="Browse...", command=self._browse).grid(row=1, column=2)

            self.check_btn = ttk.Button(f, text="1. Check video", command=self._on_check)
            self.check_btn.grid(row=2, column=0, pady=6, sticky="w")
            self.info_lbl = ttk.Label(f, text="Paste a link, then click 'Check video'.",
                                      wraplength=640)
            self.info_lbl.grid(row=2, column=1, columnspan=2, sticky="w", padx=6)

            ttk.Label(f, text="Quality:").grid(row=3, column=0, sticky="w", pady=3)
            self.quality = ttk.Combobox(f, state="disabled")
            self.quality.grid(row=3, column=1, columnspan=2, sticky="ew", padx=6)

            ttk.Checkbutton(
                f, variable=self.auth_var,
                text="I own this video or have permission to download it, and I will "
                     "follow the platform's terms."
            ).grid(row=4, column=0, columnspan=3, sticky="w", pady=6)

            btns = ttk.Frame(f)
            btns.grid(row=5, column=0, columnspan=3, sticky="w", pady=4)
            self.dl_btn = ttk.Button(btns, text="2. Download", command=self._on_download,
                                     state="disabled")
            self.dl_btn.pack(side="left", padx=(0, 6))
            self.cancel_btn = ttk.Button(btns, text="Cancel", command=self._on_cancel,
                                         state="disabled")
            self.cancel_btn.pack(side="left", padx=6)
            self.open_btn = ttk.Button(btns, text="Open folder", command=self._open_folder)
            self.open_btn.pack(side="left", padx=6)
            self.diag_btn = ttk.Button(btns, text="Check setup", command=self._on_diagnose)
            self.diag_btn.pack(side="left", padx=6)

            self.bar = ttk.Progressbar(f, maximum=100)
            self.bar.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(8, 2))
            self.status = ttk.Label(f, text="Ready.")
            self.status.grid(row=7, column=0, columnspan=3, sticky="w")

            f.rowconfigure(8, weight=1)
            logf = ttk.Frame(f)
            logf.grid(row=8, column=0, columnspan=3, sticky="nsew", pady=6)
            self.log = tk.Text(logf, height=12, wrap="word", state="disabled")
            sb = ttk.Scrollbar(logf, command=self.log.yview)
            self.log.configure(yscrollcommand=sb.set)
            self.log.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # ---- helpers
        def _log(self, text: str):
            self.log.configure(state="normal")
            self.log.insert("end", text.rstrip() + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")

        def _set_busy(self, busy: bool):
            self.busy = busy
            self.check_btn.configure(state="disabled" if busy else "normal")
            self.diag_btn.configure(state="disabled" if busy else "normal")
            self.dl_btn.configure(state="disabled" if busy or not self.choices else "normal")
            self.cancel_btn.configure(state="normal" if busy else "disabled")

        def _refresh_deps(self, log=False):
            self.runtimes, rt = detect_js_runtimes()
            self.has_ffmpeg, ff = detect_ffmpeg()
            if log:
                self._log("Startup check:")
                for line in rt + ff:
                    self._log("  " + line)
                if not self.runtimes:
                    self._log("  -> No JS runtime: click 'Check setup' for install steps.")

        def _paste(self):
            try:
                self.url_var.set(self.root.clipboard_get().strip())
            except tk.TclError:
                pass

        def _browse(self):
            d = filedialog.askdirectory(initialdir=self.folder_var.get() or str(Path.home()))
            if d:
                self.folder_var.set(d)

        def _open_folder(self):
            folder = self.folder_var.get()
            if os.path.isdir(folder):
                os.startfile(folder)  # Windows only
            else:
                messagebox.showinfo("Folder", "That folder does not exist yet.")

        def _base_opts(self) -> dict:
            opts = {
                "noplaylist": True,            # never expand a playlist
                "quiet": True,
                "noprogress": True,
                "logger": _QueueLogger(self.q),
                "windowsfilenames": True,      # strip characters Windows forbids
                "retries": 5,
                "fragment_retries": 5,
                "socket_timeout": 30,
                "overwrites": False,
            }
            ff = ffmpeg_dir()
            if ff:                             # works even if PATH is stale
                opts["ffmpeg_location"] = ff
            if self.runtimes:                  # enable every runtime we verified
                opts["js_runtimes"] = self.runtimes
            return opts

        def _ensure_runtime_or_ask(self) -> bool:
            self._refresh_deps()
            if self.runtimes:
                return True
            return messagebox.askyesno(
                "No JavaScript runtime found",
                "Neither Deno (2.3+) nor Node (22+) was found. YouTube downloads will "
                "probably fail with 'Requested format is not available'.\n\n"
                "Install Deno with:  winget install DenoLand.Deno\n"
                "then reopen VS Code's terminal and this app.\n\nTry anyway?")

        # ---- actions
        def _on_check(self):
            try:
                url, had_playlist = clean_youtube_url(self.url_var.get())
            except ValueError as e:
                messagebox.showwarning("Link problem", str(e))
                return
            if not self._ensure_runtime_or_ask():
                return
            self.clean_url = url
            if had_playlist:
                self._log("Playlist parameters were removed. Only this one video will be used.")
            self._log(f"Checking: {url}")
            self.choices = []
            self.quality.configure(state="disabled", values=[])
            self.quality.set("")
            self.info_lbl.configure(text="Checking video...")
            self._set_busy(True)
            self.bar.configure(mode="indeterminate")
            self.bar.start(12)
            threading.Thread(target=self._fetch_worker, args=(url,), daemon=True).start()

        def _fetch_worker(self, url: str):
            try:
                opts = self._base_opts()
                opts["skip_download"] = True
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                if info.get("is_live"):
                    self.q.put(("error", "Live stream",
                                "Live streams are not supported. Try again after it has ended."))
                    return
                self.q.put(("info", info))
            except Exception as e:  # noqa: BLE001
                self.q.put(("exception", str(e)))

        def _on_download(self):
            if not self.auth_var.get():
                messagebox.showwarning("Permission needed",
                                       "Please confirm you own this video or are authorized "
                                       "to download it.")
                return
            idx = self.quality.current()
            if idx < 0 or not self.clean_url:
                messagebox.showinfo("Choose quality", "Click 'Check video' and choose a quality.")
                return
            folder = self.folder_var.get().strip()
            if not folder:
                messagebox.showwarning("Folder", "Please choose a folder to save into.")
                return
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError as e:
                messagebox.showerror("Folder problem", f"Cannot use that folder:\n{e}")
                return
            _, selector, mode = self.choices[idx]
            self.cancel_event.clear()
            self.last_file = None
            self._set_busy(True)
            self.bar.stop()
            self.bar.configure(mode="determinate", value=0)
            self.status.configure(text="Starting download...")
            threading.Thread(target=self._download_worker,
                             args=(self.clean_url, selector, mode, folder), daemon=True).start()

        def _download_worker(self, url, selector, mode, folder):
            def progress_hook(d):
                if self.cancel_event.is_set():
                    raise DownloadCancelled("Cancelled by user")
                if d.get("status") == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate")
                    done = d.get("downloaded_bytes") or 0
                    pct = (done / total * 100) if total else None
                    text = (f"{_fmt_bytes(done)} / {_fmt_bytes(total)}   "
                            f"{_fmt_bytes(d.get('speed'))}/s   ETA {_fmt_time(d.get('eta'))}")
                    self.q.put(("progress", pct, text))
                elif d.get("status") == "finished":
                    self.q.put(("progress", 100, "Part downloaded. Processing..."))

            def pp_hook(d):
                if d.get("status") == "started":
                    self.q.put(("status", f"Post-processing ({d.get('postprocessor')})... "
                                          "cannot be cancelled during this step"))

            try:
                opts = self._base_opts()
                opts.update({
                    "format": selector,
                    "paths": {"home": folder},
                    "outtmpl": OUTPUT_TEMPLATE,
                    "progress_hooks": [progress_hook],
                    "postprocessor_hooks": [pp_hook],
                })
                if mode == "video":
                    opts["merge_output_format"] = "mp4/mkv"
                    opts["format_sort"] = ["res", "ext"]   # prefer MP4/M4A when quality ties
                elif mode == "mp3":
                    opts["postprocessors"] = [{"key": "FFmpegExtractAudio",
                                               "preferredcodec": "mp3",
                                               "preferredquality": "192"}]
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                rd = info.get("requested_downloads") or []
                path = rd[0].get("filepath") if rd else None
                r = rd[0] if rd else {}
                vc, ac = r.get("vcodec") or "none", r.get("acodec") or "none"
                desc = (f"{r.get('height') or '?'}p, video codec: {vc}, audio codec: {ac}"
                        if vc != "none" else "AUDIO ONLY file (no video stream)")
                self.q.put(("done", path or folder, desc))
            except DownloadCancelled:
                self.q.put(("cancelled",))
            except Exception as e:  # noqa: BLE001
                if self.cancel_event.is_set():
                    self.q.put(("cancelled",))
                else:
                    self.q.put(("exception", str(e)))

        def _on_cancel(self):
            self.cancel_event.set()
            self.status.configure(text="Cancelling...")

        def _on_diagnose(self):
            self._set_busy(True)
            self.status.configure(text="Checking setup...")

            def work():
                self.q.put(("diag", run_diagnostics()))
            threading.Thread(target=work, daemon=True).start()

        def _on_close(self):
            if self.busy and not messagebox.askyesno("Quit", "A task is running. Quit anyway?"):
                return
            self.cancel_event.set()
            self.root.destroy()

        # ---- message pump (runs in the GUI thread only)
        def _poll(self):
            try:
                while True:
                    self._handle(self.q.get_nowait())
            except queue.Empty:
                pass
            self.root.after(100, self._poll)

        def _handle(self, msg):
            kind = msg[0]
            if kind == "log":
                self._log(msg[1])
            elif kind == "status":
                self.status.configure(text=msg[1])
            elif kind == "progress":
                if msg[1] is not None:
                    self.bar.configure(value=msg[1])
                self.status.configure(text=msg[2])
            elif kind == "info":
                self._on_info(msg[1])
            elif kind == "done":
                self.bar.configure(value=100)
                self.last_file = msg[1]
                self.status.configure(text="Finished.")
                self._log(f"Saved: {msg[1]}\nContains: {msg[2]}")
                self._set_busy(False)
                messagebox.showinfo("Done", f"Saved to:\n{msg[1]}")
            elif kind == "cancelled":
                self.bar.configure(value=0)
                self.status.configure(text="Cancelled. A partial '.part' file may remain.")
                self._log("Download cancelled.")
                self._set_busy(False)
            elif kind == "diag":
                self._refresh_deps()
                self._log("\n--- Setup check ---\n" + msg[1] + "\n-------------------")
                self.status.configure(text="Setup check finished (see log).")
                self._set_busy(False)
            elif kind in ("exception", "error"):
                self.bar.stop()
                self.bar.configure(mode="determinate", value=0)
                if kind == "error":
                    title, advice, raw = msg[1], msg[2], ""
                else:
                    raw = msg[1]
                    title, advice = explain_error(raw)
                self._log(f"ERROR ({title}): {raw}" if raw else f"ERROR: {title}")
                self.status.configure(text=title)
                self.info_lbl.configure(text="Check failed. See the message.")
                self._set_busy(False)
                messagebox.showerror(title, advice)

        def _on_info(self, info: dict):
            self.bar.stop()
            self.bar.configure(mode="determinate", value=0)
            self._refresh_deps()
            self.choices = build_choices(info, self.has_ffmpeg)
            title = info.get("title", "(no title)")
            who = info.get("uploader") or info.get("channel") or "unknown channel"
            dur = _fmt_time(info.get("duration")) if info.get("duration") else "?"
            self.info_lbl.configure(text=f"{title}  |  {who}  |  {dur}")
            if not self.choices:
                self._set_busy(False)
                self._log("YouTube returned no playable formats for this video.")
                title_e, advice = explain_error("requested format is not available")
                self.status.configure(text=title_e)
                messagebox.showerror(title_e, advice)
                return
            fm = info.get("formats") or []
            n_v = sum(1 for f in fm if _has_v(f) and not _has_a(f))
            n_a = sum(1 for f in fm if _has_a(f) and not _has_v(f))
            n_c = sum(1 for f in fm if _has_v(f) and _has_a(f))
            self._log(f"YouTube offered: {n_v} video-only, {n_a} audio-only, "
                      f"{n_c} video+audio formats. FFmpeg found: {self.has_ffmpeg}")
            self.quality.configure(state="readonly", values=[c[0] for c in self.choices])
            self.quality.current(0)
            if not any(c[2] == "video" for c in self.choices):
                self.quality.set("")
                if not self.has_ffmpeg:
                    why = ("FFmpeg was not found, and YouTube offered no single-file "
                           "(video+audio) format. FFmpeg is needed to merge video and audio.\n\n"
                           "Install:  winget install Gyan.FFmpeg\n"
                           "Then close and reopen VS Code and the app, and click 'Check video' again.")
                else:
                    why = ("YouTube returned only audio streams. This usually means the "
                           "JavaScript runtime is missing or not working. Click 'Check setup', "
                           "install Deno (winget install DenoLand.Deno), reopen VS Code, and "
                           "update: python -m pip install -U \"yt-dlp[default]\"")
                self._log("NO VIDEO OPTIONS AVAILABLE. " + why.replace("\n", " "))
                messagebox.showwarning("No video quality available", why)
                self.status.configure(text="No video options: only audio is available (see message).")
                self._set_busy(False)
                return
            if not self.has_ffmpeg:
                self._log("FFmpeg not found: only single-file formats and original audio "
                          "are offered. Install FFmpeg for higher qualities and MP3.")
            self.status.configure(text="Video found. Choose a quality, tick the box, Download.")
            self._set_busy(False)

    root = tk.Tk()
    App(root)
    root.mainloop()


# ----------------------------------------------------------------------------
def main() -> None:
    if "--diagnose" in sys.argv:
        print(run_diagnostics())
        return
    if yt_dlp is None:
        print(run_diagnostics())
        sys.exit(1)
    run_gui()


if __name__ == "__main__":
    main()
