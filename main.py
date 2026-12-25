"""Back to the 1900s - end-to-end archival video pipeline.

    python main.py --format short --dry-run      # build everything, no upload
    python main.py --format long --privacy unlisted
    python main.py --mock --dry-run               # offline test without GEMINI_API_KEY
    python main.py --check                        # verify FFmpeg + packages
    python main.py --daily                        # 3 Shorts (one per theme) + 1 long chapter video
"""
from __future__ import annotations

import argparse
import importlib
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config
from scripts.utils import check_ffmpeg, ensure_dirs, get_logger, read_json, write_json

log = get_logger("main")


def environment_check() -> bool:
    ok = True
    try:
        log.info("FFmpeg: %s", check_ffmpeg())
    except RuntimeError as exc:
        log.error("%s", exc)
        ok = False
    for mod in ("google.genai", "edge_tts", "requests", "PIL", "googleapiclient", "google_auth_oauthlib"):
        try:
            importlib.import_module(mod)
            log.info("Python package OK: %s", mod)
        except ImportError:
            log.error("Missing Python package: %s (pip install -r requirements.txt)", mod)
            ok = False
    log.info("GEMINI_API_KEY set: %s", bool(config.GEMINI_API_KEY))
    return ok


def chapter_lines(script: dict) -> list[str]:
    """YouTube chapters from segments marked with "chapter" (needs >=3, first at 0:00)."""
    timing = read_json(config.TIMING_FILE) or {}
    marks = []
    for seg, t in zip(script["narration_segments"], timing.get("segments", [])):
        if seg.get("chapter"):
            marks.append((0.0 if not marks else t["start"], seg["chapter"]))
    segs = timing.get("segments", [])
    if len(marks) < 3 and len(segs) >= 8:  # fallback: evenly spaced chapters
        n = 4
        marks = [(segs[round(k * (len(segs) - 1) / n)]["start"], "Intro" if k == 0 else f"Part {k}")
                 for k in range(n)]
    if len(marks) < 3:
        return []
    marks[0] = (0.0, marks[0][1])
    marks = [m for i, m in enumerate(marks) if i == 0 or m[0] - marks[i - 1][0] >= 10]  # YouTube: >=10 s
    return [f"{int(s // 60)}:{int(s % 60):02d} {name}" for s, name in marks]


def build_description(script: dict, credit_lines: list[str], fmt: str,
                      related_shorts: list[dict] | None = None) -> str:
    tags = [t for t in script.get("tags", [])][:5]
    hashtags = " ".join("#" + "".join(w.capitalize() for w in t.split()) for t in tags if t)
    if fmt == "short":
        hashtags = "#Shorts " + hashtags
    chapters = chapter_lines(script) if fmt == "long" else []
    shorts = [s for s in (related_shorts or []) if s.get("video_id")]
    shorts_block = ("Today's Shorts:\n" + "\n".join(
        f"▶ {s['title']}: https://youtube.com/shorts/{s['video_id']}" for s in shorts)) if shorts else ""
    head = [
        script["description"].strip(),
        "Chapters:\n" + "\n".join(chapters) if chapters else "",
        shorts_block,
        hashtags.strip(),
        f"{config.CHANNEL_NAME} - real 20th-century archives, original storytelling.",
        "Narration is an original script voiced with a synthetic (text-to-speech) voice.",
        "Archival sources & licenses (public domain / open license):",
    ]
    lines = list(credit_lines) or ["- none"]
    dropped = 0
    while True:  # YouTube limit is 5000 characters; drop trailing credits if needed
        tail = lines + ([f"- ...plus {dropped} more items from the same archives"] if dropped else [])
        text = "\n\n".join(p for p in head if p) + "\n" + "\n".join(tail)
        if len(text) <= 4900 or not lines:
            break
        lines.pop()
        dropped += 1
    return text.replace("<", "").replace(">", "")[:4900]


def update_history(script: dict, fmt: str, video_id: str | None, dry_run: bool) -> None:
    history = read_json(config.HISTORY_FILE, default={"videos": []}) or {"videos": []}
    history.setdefault("videos", []).append({
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "title": script["title"],
        "topic_key": script.get("topic_key", ""),
        "year": script.get("year", ""),
        "theme": script.get("theme", ""),
        "format": fmt,
        "video_id": video_id,
        "dry_run": dry_run,
    })
    write_json(config.HISTORY_FILE, history)
    log.info("History updated (%d videos)", len(history["videos"]))


def clean_temp() -> None:
    for d in (config.MEDIA_DIR, config.CLIPS_DIR, config.TEMP_DIR / "voice_segments"):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
    for f in (config.TIMING_FILE, config.CAPTIONS_FILE, config.VOICE_FILE):
        f.unlink(missing_ok=True)


def archive_outputs(label: str) -> Path:
    """Copy this video's outputs to output/runs/<date>_<label>/ (daily batches)."""
    dest = config.OUTPUT_DIR / "runs" / f"{datetime.now(timezone.utc):%Y-%m-%d}_{label}"
    dest.mkdir(parents=True, exist_ok=True)
    for f in (config.FINAL_VIDEO, config.THUMBNAIL_FILE, config.CREDITS_FILE, config.METADATA_FILE,
              config.SCRIPT_FILE):
        if f.exists():
            shutil.copy2(f, dest / f.name)
    return dest


def run(args: argparse.Namespace, fmt: str | None = None, theme: str | None = None,
        stories: list[dict] | None = None, publish_at: datetime | None = None) -> dict:
    """Build (and optionally upload) one video. Returns its script + video id."""
    from scripts import fetch_archive, generate_script, generate_voice, render_video

    ensure_dirs()
    log.info("FFmpeg detected: %s", check_ffmpeg())
    if not args.keep_temp:
        clean_temp()

    fmt = fmt or args.format
    theme = theme or args.theme
    log.info("=== 1/5 Script (%s%s) ===", fmt, f", theme {theme}" if theme else "")
    script = generate_script.generate(fmt, mock=args.mock, theme=theme, stories=stories)
    log.info("=== 2/5 Voiceover ===")
    generate_voice.generate(script, fmt)
    log.info("=== 3/5 Archival media ===")
    manifest = fetch_archive.fetch(script, fmt)
    log.info("=== 4/5 Render ===")
    render_video.render(fmt)

    credits = fetch_archive.credit_lines(manifest["assets"])
    meta = {
        "title": script["title"],
        "description": build_description(script, credits, fmt, stories if fmt == "long" else None),
        "tags": script.get("tags", []) + [config.CHANNEL_NAME, "archival footage", "20th century history"],
        "format": fmt,
        "year": script.get("year"),
        "theme": script.get("theme"),
        "topic_key": script.get("topic_key"),
        "video": str(config.FINAL_VIDEO),
        "thumbnail": str(config.THUMBNAIL_FILE),
    }
    write_json(config.METADATA_FILE, meta)

    video_id = None
    if args.dry_run:
        log.info("=== 5/5 Upload skipped (--dry-run) ===")
    else:
        from scripts import youtube_uploader

        log.info("=== 5/5 Upload ===")
        video_id = youtube_uploader.upload(config.FINAL_VIDEO, meta["title"], meta["description"],
                                           meta["tags"], config.THUMBNAIL_FILE, args.privacy,
                                           publish_at=publish_at)
        meta["video_id"] = video_id
        if publish_at:
            meta["publish_at"] = publish_at.isoformat()
        write_json(config.METADATA_FILE, meta)

    if not args.dry_run or args.record_dry_run:
        update_history(script, fmt, video_id, args.dry_run)
    log.info("Done: %s -> %s", script["title"], config.FINAL_VIDEO)
    script["video_id"] = video_id
    return script


def run_daily(args: argparse.Namespace) -> int:
    """Three Shorts (one per theme, each its own story) + one long video that
    expands the same three stories as chapters. A failed Short does not stop the rest."""
    done: list[dict] = []
    failures = 0
    schedule = str(args.publish_schedule).strip().lower()
    run_day = datetime.now(timezone.utc) + timedelta(hours=config.PEAK_TIMEZONE_OFFSET_HOURS)
    run_midnight = (run_day.replace(hour=0, minute=0, second=0, microsecond=0)
                    - timedelta(hours=config.PEAK_TIMEZONE_OFFSET_HOURS))  # IST midnight, in UTC
    base: datetime | None = None   # first upload time (gap mode)
    shorts_done = 0

    def slot(kind: str, i: int) -> datetime | None:
        """When video i (kind 'short'/'long') should go public; None = immediately."""
        nonlocal base
        if args.dry_run or schedule in ("0", "now", "none", ""):
            return None
        now = datetime.now(timezone.utc)
        if schedule == "peak":
            key = "long" if kind == "long" else f"short_{shorts_done + 1}"
            hours = config.PEAK_SLOTS.get(key)
            if hours is None:
                return None
            when = run_midnight + timedelta(hours=hours)
            return when if when > now + timedelta(minutes=10) else None
        try:  # numeric gap in hours
            gap = timedelta(hours=float(schedule))
        except ValueError:
            return None
        if base is None:
            base = now
            return None
        return max(base + i * gap, now)

    slot_index = 0
    for theme in config.THEMES:
        try:
            script = run(args, "short", theme, publish_at=slot("short", slot_index))
            slot_index += 1
            shorts_done += 1
            archive_outputs(f"short_{theme}")
            done.append(script)
        except Exception as exc:
            failures += 1
            log.exception("Short for theme %s failed: %s", theme, exc)
    try:
        if args.mock:
            stories = None
        else:
            stories = done or None  # with no Shorts, Gemini picks the stories itself
        long_script = run(args, "long", None, stories, publish_at=slot("long", max(slot_index, 3)))
        short_ids = [s["video_id"] for s in done if s.get("video_id")]
        if long_script.get("video_id") and short_ids:
            from scripts import youtube_uploader

            youtube_uploader.link_full_video(short_ids, long_script["video_id"])
        archive_outputs("long_compilation")
    except Exception as exc:
        failures += 1
        log.exception("Long-form video failed: %s", exc)
    log.info("Daily batch finished: %d Shorts, %d failure(s)", len(done), failures)
    return 0 if failures == 0 else (2 if failures < 4 else 1)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--format", choices=list(config.FORMATS), default=config.DEFAULT_FORMAT)
    ap.add_argument("--dry-run", action="store_true", help="build the video but do not upload")
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default=config.YOUTUBE_PRIVACY)
    ap.add_argument("--mock", action="store_true", help="use the built-in sample script (no Gemini call)")
    ap.add_argument("--record-dry-run", action="store_true", help="also log dry runs in state/history.json")
    ap.add_argument("--keep-temp", action="store_true", help="do not clear temp/ before running")
    ap.add_argument("--check", action="store_true", help="verify FFmpeg and Python packages, then exit")
    ap.add_argument("--theme", choices=list(config.THEMES), default=None, help="force a theme (single video)")
    ap.add_argument("--publish-schedule", default=config.PUBLISH_SCHEDULE,
                    help="daily batch: 'peak' (peak-hour slots), hours between videos, or 0 (all at once)")
    ap.add_argument("--daily", action="store_true",
                    help="3 Shorts (one per theme) + 1 long video expanding those stories")
    args = ap.parse_args()
    if args.check:
        return 0 if environment_check() else 1
    if args.daily:
        return run_daily(args)
    run(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
