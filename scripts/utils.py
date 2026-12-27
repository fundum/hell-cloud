"""Shared helpers: logging, polite HTTP, FFmpeg wrappers, fonts, JSON IO."""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

try:  # requests is required for fetching but not for syntax checks
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except ImportError:  # pragma: no cover
    requests = None  # type: ignore


def get_logger(name: str) -> logging.Logger:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%H:%M:%S",
        )
    return logging.getLogger(name)


log = get_logger("utils")


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------
def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    for wait in (0.1, 0.3, 1.0, 0):       # Windows: a virus scanner may hold the file for a moment
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if not wait:
                raise
            time.sleep(wait)


# ---------------------------------------------------------------------------
# Guardrail
# ---------------------------------------------------------------------------
_BLOCK_RE = re.compile(
    r"\b(" + "|".join(re.escape(t) for t in config.BLOCKED_TERMS) + r")\b",
    re.IGNORECASE,
)


def blocked_terms_in(*texts: Any) -> list[str]:
    """Return blocked guardrail terms found in the given text fragments."""
    found: set[str] = set()
    for t in texts:
        if isinstance(t, (list, tuple)):
            found.update(blocked_terms_in(*t))
        elif t:
            found.update(m.group(1).lower() for m in _BLOCK_RE.finditer(str(t)))
    return sorted(found)


def story_year(script: dict) -> int | None:
    """The year a story happened, from its "year" or title ("1790", "1870s", "Dec 26, 1925: ...")."""
    m = re.search(r"\b(1\d\d\d)", f"{script.get('year', '')} {script.get('title', '')}")
    return int(m.group(1)) if m else None


def before_film(script: dict) -> bool:
    """True when the story is older than moving pictures, so no film can show the event itself."""
    y = story_year(script)
    return bool(y and y < config.FIRST_FILM_YEAR)


_SENSITIVE_RE = re.compile(r"\b(?:" + "|".join(config.SENSITIVE_FOOTAGE) + r")\b", re.IGNORECASE)


def sensitive_footage(*texts: Any) -> str:
    """The first warning sign that a film shows real suffering, cruelty or nudity, or ""."""
    m = _SENSITIVE_RE.search(" ".join(" ".join(map(str, t)) if isinstance(t, (list, tuple)) else str(t or "")
                                      for t in texts))
    return m.group(0) if m else ""


# ---------------------------------------------------------------------------
# HTTP with retries + per-host throttling
# ---------------------------------------------------------------------------
_session = None
_host_last: dict[str, float] = {}
_host_blocked: set[str] = set()
_host_lock = threading.Lock()


def http() -> "requests.Session":
    global _session
    if _session is None:
        if requests is None:
            raise RuntimeError("requests is not installed: pip install -r requirements.txt")
        s = requests.Session()
        # 429 is handled by us (host cool-down), never by sleeping on Retry-After,
        # which some archives set to an hour.
        retry = Retry(
            total=3,
            backoff_factor=1.0,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=("GET", "HEAD"),
            respect_retry_after_header=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        s.headers.update({"User-Agent": config.USER_AGENT, "Accept": "application/json, */*"})
        _session = s
    return _session


def throttle(url: str) -> None:
    host = urlparse(url).netloc.lower()
    interval = config.HOST_MIN_INTERVAL.get(host, 0.15)
    with _host_lock:                 # book the next free slot, then wait without blocking other hosts
        now = time.monotonic()
        slot = max(now, _host_last.get(host, 0) + interval)
        _host_last[host] = slot
    if slot > now:
        time.sleep(slot - now)


_host_warned: dict[str, int] = {}


def host_blocked(url: str) -> bool:
    return urlparse(url).netloc.lower() in _host_blocked


def _note_status(url: str, status: int, body: str = "") -> None:
    # 429 = rate limited; 403 with a bot challenge (e.g. Cloudflare "Just a moment")
    # means this network is refused. Either way stop using the host for this run.
    if status == 429 or (status == 403 and ("Just a moment" in body or "cf-" in body)):
        host = urlparse(url).netloc.lower()
        if status == 429 and host == "commons.wikimedia.org" and _host_warned.get(host, 0) < 3:
            _host_warned[host] = _host_warned.get(host, 0) + 1     # asks for a pause, not a refusal
            log.info("%s asks to slow down; pausing", host)
            time.sleep(15)
            return
        if host not in _host_blocked:
            log.warning("Rate limited by %s - skipping it for the rest of this run", host)
        _host_blocked.add(host)


def get_json(url: str, params: Any = None) -> Any | None:
    """GET JSON politely. Returns None on any failure (callers fall back)."""
    if host_blocked(url):
        return None
    throttle(url)
    try:
        r = http().get(url, params=params, timeout=config.HTTP_TIMEOUT)
        if r.status_code != 200:
            _note_status(url, r.status_code, r.text[:2000])
            log.warning("HTTP %s for %s", r.status_code, r.url[:160])
            return None
        return r.json()
    except Exception as exc:  # network errors, bad JSON, retries exhausted
        log.warning("Request failed for %s: %s", url[:120], exc)
        return None


def download(url: str, dest: Path, max_bytes: int) -> bool:
    """Stream a file to disk with a size cap. Returns True on success."""
    if host_blocked(url):
        return False
    throttle(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with http().get(url, stream=True, timeout=config.HTTP_TIMEOUT) as r:
            if r.status_code != 200:
                _note_status(url, r.status_code)
                log.warning("Download HTTP %s: %s", r.status_code, url[:120])
                return False
            size = int(r.headers.get("Content-Length") or 0)
            if size and size > max_bytes:
                log.info("Skipping oversized file (%.1f MB): %s", size / 1e6, url[:100])
                return False
            total, started = 0, time.monotonic()
            with open(dest, "wb") as fh:
                for chunk in r.iter_content(chunk_size=1 << 16):
                    if time.monotonic() - started > config.DOWNLOAD_MAX_SECONDS:
                        raise TimeoutError("download too slow")
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("file exceeds size cap")
                    fh.write(chunk)
        return True
    except Exception as exc:
        log.warning("Download failed (%s): %s", exc, url[:120])
        dest.unlink(missing_ok=True)
        return False


# ---------------------------------------------------------------------------
# FFmpeg
# ---------------------------------------------------------------------------
def ffmpeg_bin() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError(
            "FFmpeg not found on PATH. Windows: winget install Gyan.FFmpeg ; "
            "Ubuntu: sudo apt-get install ffmpeg"
        )
    return path


def ffprobe_bin() -> str:
    path = shutil.which("ffprobe")
    if not path:
        raise RuntimeError("ffprobe not found on PATH (it ships with FFmpeg).")
    return path


def check_ffmpeg() -> str:
    """Return the FFmpeg version line, raising if FFmpeg is missing/broken."""
    out = subprocess.run([ffmpeg_bin(), "-hide_banner", "-version"], capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError("FFmpeg is installed but failed to run: " + out.stderr[-400:])
    ffprobe_bin()
    first = out.stdout.splitlines()[0] if out.stdout else "ffmpeg (unknown version)"
    filters = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-filters"], capture_output=True, text=True
    ).stdout
    missing = [f for f in ("zoompan", "xfade", "subtitles", "loudnorm", "silenceremove") if f" {f} " not in filters]
    if missing:
        raise RuntimeError(f"FFmpeg lacks required filters: {', '.join(missing)}")
    return first


def run_ffmpeg(args: Iterable[str], timeout: float | None = None, cwd: Path | None = None) -> None:
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", *map(str, args)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd or ROOT)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()[-1500:]}")


def probe_duration(path_or_url: str | Path, timeout: float = 60) -> float:
    """Duration in seconds; 0.0 when unknown (unreadable, or a slow server timed out)."""
    try:
        proc = subprocess.run(
            [ffprobe_bin(), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path_or_url)],
            capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 0.0
    try:
        return float(proc.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return 0.0


def check_streams(path: Path, total: float, tolerance: float = 1.0) -> None:
    """Last check before publishing: picture and sound must both run the full length.
    (A bad join can leave a few seconds of picture under a full-length soundtrack.)"""
    for kind in ("v:0", "a:0"):
        proc = subprocess.run(
            [ffprobe_bin(), "-v", "error", "-select_streams", kind, "-show_entries", "stream=duration",
             "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=60)
        try:
            got = float(proc.stdout.strip().splitlines()[0])
        except (ValueError, IndexError):
            got = 0.0
        if got < total - tolerance:
            raise RuntimeError(f"{Path(path).name}: {'picture' if kind == 'v:0' else 'sound'} is "
                               f"{got:.1f}s of {total:.1f}s; not publishing a broken video")


def has_video_stream(path: Path) -> bool:
    try:
        proc = subprocess.run(
            [ffprobe_bin(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=60,
        )
    except subprocess.TimeoutExpired:
        return False
    return "video" in proc.stdout


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------
def find_font(candidates: list[str]) -> str | None:
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def slugify(text: str, max_len: int = 60) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:max_len].rstrip("-") or "untitled"


def strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def ensure_dirs() -> None:
    for d in (config.TEMP_DIR, config.MEDIA_DIR, config.CLIPS_DIR, config.OUTPUT_DIR,
              config.STATE_DIR, config.AMBIENT_DIR):
        d.mkdir(parents=True, exist_ok=True)
