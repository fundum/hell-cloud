"""Back to the 1900s - end-to-end archival video pipeline.

    python main.py --format short --dry-run      # build everything, no upload
    python main.py --format long --privacy unlisted
    python main.py --mock --dry-run               # offline test without GEMINI_API_KEY
    python main.py --check                        # verify FFmpeg + packages
    python main.py --daily                        # 1 Short + a long video telling its full story
"""
from __future__ import annotations

import argparse
import re
import importlib
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config
from scripts.utils import (check_ffmpeg, ensure_dirs, ffmpeg_bin, get_logger, probe_duration, read_json,
                           write_json)

log = get_logger("main")


def environment_check() -> bool:
    ok = True
    try:
        log.info("FFmpeg: %s", check_ffmpeg())
    except RuntimeError as exc:
        log.error("%s", exc)
        ok = False
    for mod in ("google.genai", "edge_tts", "requests", "PIL", "googleapiclient", "google_auth_oauthlib", "cv2", "rembg"):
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


def decade_of(year: str) -> str:
    """'1947' -> '1940s'; '1920s' -> '1920s'; anything else -> ''."""
    m = re.match(r"(19\d)\d", str(year or ""))
    return f"{m.group(1)}0s" if m else ""


def video_tags(script: dict) -> list[str]:
    """Channel tags first (they survive YouTube's 500-character cap), then year, then the script's."""
    year = str(script.get("year") or "")
    decade = decade_of(year)
    out, seen = [], set()
    for t in config.CHANNEL_TAGS + [year, decade, f"{decade} history" if decade else ""] + script.get("tags", []):
        k = t.strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(t.strip())
    return out


def build_description(script: dict, credit_lines: list[str], fmt: str,
                      related_shorts: list[dict] | None = None) -> str:
    tags = [t for t in script.get("tags", [])][:3]
    decade = decade_of(script.get("year", ""))
    first = [config.CHANNEL_HASHTAG, "#History"] + ([f"#{decade}"] if decade else [])
    extra = ["#" + "".join(w.capitalize() for w in re.sub(r"[^\w ]", "", t).split()) for t in tags if t]
    seen, hashtags_list = set(), []
    for h in (["#Shorts"] if fmt == "short" else []) + first + extra:
        if h not in seen and len(h) > 1:
            seen.add(h)
            hashtags_list.append(h)
    hashtags = " ".join(hashtags_list)  # YouTube shows the first three above the title
    year = script.get("year") or "the 1900s"
    tagline = f"\u23F3 Step back to {year} with {config.CHANNEL_NAME}: {config.CHANNEL_TAGLINE}."
    ct = script.get("closing_thought") or {}
    if ct.get("type") == "quote" and ct.get("by"):
        thought = f"\U0001F4AC \"{ct['text']}\" - {ct['by']}\nWhat do you think? Tell us in the comments."
    elif ct.get("text"):
        lead = "Question for you" if ct.get("type") == "question" else "Something to think about"
        thought = f"\U0001F4AC {lead}: {ct['text']}"
    else:
        thought = ""
    chapters = chapter_lines(script) if fmt == "long" else []
    shorts = [s for s in (related_shorts or []) if s.get("video_id")]
    shorts_block = (("Watch the Short:\n" if len(shorts) == 1 else "Today's Shorts:\n") + "\n".join(
        f"▶ {s['title']}: https://youtube.com/shorts/{s['video_id']}" for s in shorts)) if shorts else ""
    head = [
        tagline,
        script["description"].strip(),
        thought,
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


def full_video_comment(title: str, video_id: str) -> str:
    """Shorts: name and link of the full video. YouTube shows links in Shorts comments as plain
    text, so the exact title is there to be found on the channel or in search."""
    return f"\u25B6 FULL VIDEO: \u201c{title}\u201d\nhttps://youtu.be/{video_id}\n(also on our channel page)"


def channel_comment(script: dict) -> str:
    """The channel's own first comment: the full video (Shorts), then the closing question/quote."""
    full = script.get("full_video") or {}
    lead = full_video_comment(full["title"], full["id"]) if full.get("id") else ""
    ct = script.get("closing_thought") or {}
    text = str(ct.get("text", "")).strip()
    if not text:
        return lead
    if ct.get("type") == "quote" and ct.get("by"):
        head = f"\u201c{text.strip(chr(34))}\u201d - {ct['by']}\n\nWhat does this make you feel?"
    else:
        head = f"\U0001F4AC {text}"
    return (f"{lead}\n\n" if lead else "") + (f"{head} Tell us below \U0001F447\n\nIf this took you back in time, subscribe for a "
            f"new story from the 1900s every day. {config.CHANNEL_HASHTAG}")


def add_full_video_to_comments(short_ids: list[str], long_script: dict) -> None:
    """The long video is uploaded after its Short: put its name and link in the Short's waiting comment."""
    history = read_json(config.HISTORY_FILE, default={"videos": []}) or {"videos": []}
    lead = full_video_comment(long_script["title"], long_script["video_id"])
    for v in history.get("videos", []):
        if v.get("video_id") in short_ids and not v.get("commented") and "FULL VIDEO" not in v.get("comment", ""):
            v["comment"] = f"{lead}\n\n{v.get('comment', '')}".strip()
    write_json(config.HISTORY_FILE, history)


def post_channel_comments() -> None:
    """Comment on recent uploads that have gone public since the last run (scheduled videos
    are private at upload time, so comments wait a day). Marks them in history."""
    history = read_json(config.HISTORY_FILE, default={"videos": []}) or {"videos": []}
    todo = [v for v in history.get("videos", [])[-15:]
            if v.get("video_id") and v.get("comment") and not v.get("commented") and not v.get("dry_run")]
    if not todo:
        return
    from scripts import youtube_uploader
    try:
        done = youtube_uploader.post_comments({v["video_id"]: v["comment"] for v in todo})
    except Exception as exc:
        log.warning("Channel comments skipped: %s", exc)
        return
    for v in todo:
        if v["video_id"] in done:
            v["commented"] = True
    write_json(config.HISTORY_FILE, history)


def update_history(script: dict, fmt: str, video_id: str | None, dry_run: bool) -> None:
    history = read_json(config.HISTORY_FILE, default={"videos": []}) or {"videos": []}
    history.setdefault("videos", []).append({
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "title": script["title"],
        "topic_key": script.get("topic_key", ""),
        "year": script.get("year", ""),
        **({"bank": script["bank"]} if script.get("bank") else {}),
        "theme": script.get("theme", ""),
        "format": fmt,
        "video_id": video_id,
        "dry_run": dry_run,
        "comment": channel_comment(script) if video_id else "",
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
    contact_sheet(config.FINAL_VIDEO, config.OUTPUT_DIR / "sheets" / f"{label}.jpg")
    if config.THUMBNAIL_FILE.exists():
        shutil.copy2(config.THUMBNAIL_FILE, config.OUTPUT_DIR / "sheets" / f"{label}_thumbnail.jpg")
    return dest


def contact_sheet(video: Path, out: Path) -> None:
    """One small picture with frames from the whole video, to review it at a glance."""
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        dur = probe_duration(video)
        cols, rows, width = (9, 9, 240) if dur > 120 else (10, 3, 200)
        subprocess.run([ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-vf",
                        f"fps={cols * rows / max(1.0, dur):.5f},scale={width}:-2,tile={cols}x{rows}",
                        "-frames:v", "1", "-q:v", "4", str(out)], check=True, timeout=600)
    except Exception as exc:
        log.warning("No contact sheet: %s", str(exc)[:150])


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
    given = getattr(args, "long_script" if fmt == "long" and args.daily else "script", None)
    if given:  # a hand-written / corrected script: same checks, no Gemini draft
        script = generate_script.load(Path(given), fmt)
    else:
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
        "tags": video_tags(script),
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
        playlists = ([config.PLAYLIST_SHORTS] if fmt == "short"
                     else [config.PLAYLIST_LONG, config.PLAYLIST_BY_THEME.get(script.get("theme"), "")])
        youtube_uploader.add_to_playlists(video_id, [p for p in playlists if p])
        if publish_at:
            meta["publish_at"] = publish_at.isoformat()
        write_json(config.METADATA_FILE, meta)

    if not args.dry_run or args.record_dry_run:
        update_history(script, fmt, video_id, args.dry_run)
    log.info("Done: %s -> %s", script["title"], config.FINAL_VIDEO)
    script["video_id"] = video_id
    return script


def daily_themes(plan: str, day: datetime) -> list[str]:
    """Themes for today's Shorts: all three ("variety"), or one that rotates by day ("focused")."""
    themes = list(config.THEMES)
    if plan == "variety":
        return themes
    return [themes[day.toordinal() % len(themes)]]


def run_raw(args: argparse.Namespace, long_script: dict, publish_at: datetime | None = None) -> dict | None:
    """Build (and upload) the raw-footage Short from the long video's footage still in temp/."""
    from scripts import fetch_archive, raw_short, render_video

    log.info("=== Raw-footage Short ===")
    raw = raw_short.build(long_script, config.FINAL_VIDEO)
    if not raw:
        return None
    manifest = read_json(config.MANIFEST_FILE) or {}
    render_video.make_thumbnail(raw, manifest, "short", config.THUMBNAIL_FILE)
    used = set(raw.pop("clips", []))
    assets = {k: v for k, v in manifest.get("assets", {}).items()
              if str(config.ROOT / v.get("file", "")) in used}
    credits = fetch_archive.credit_lines(assets)
    description = build_description(raw, credits, "short")
    if long_script.get("video_id"):
        raw["full_video"] = {"id": long_script["video_id"], "title": long_script["title"]}
        description = f"\u25B6 Full story (8 min): https://youtu.be/{long_script['video_id']}\n\n{description}"
    meta = {"title": raw["title"], "description": description, "tags": video_tags(raw), "format": "short",
            "year": raw.get("year"), "theme": raw.get("theme"), "topic_key": raw["topic_key"],
            "video": str(config.FINAL_VIDEO), "thumbnail": str(config.THUMBNAIL_FILE), "kind": "raw"}
    write_json(config.METADATA_FILE, meta)
    video_id = None
    if args.dry_run:
        log.info("Raw Short upload skipped (--dry-run): %s", raw["title"])
    else:
        from scripts import youtube_uploader

        video_id = youtube_uploader.upload(config.FINAL_VIDEO, meta["title"], meta["description"], meta["tags"],
                                           config.THUMBNAIL_FILE, args.privacy, publish_at=publish_at)
        youtube_uploader.add_to_playlists(video_id, [config.PLAYLIST_RAW])
        meta["video_id"] = video_id
        if publish_at:
            meta["publish_at"] = publish_at.isoformat()
        write_json(config.METADATA_FILE, meta)
    if not args.dry_run or args.record_dry_run:
        update_history(raw, "short", video_id, args.dry_run)
    raw["video_id"] = video_id
    return raw


def run_daily(args: argparse.Namespace) -> int:
    """focused (default): one Short + one long deep dive on the same story.
    variety: three Shorts (one per theme) + one long video with the three stories as chapters.
    A failed Short does not stop the rest."""
    done: list[dict] = []
    failures = 0
    if not args.dry_run:
        post_channel_comments()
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
            key = kind if kind in ("long", "raw") else f"short_{shorts_done + 1}"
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

    plan = config.DAILY_PLAN if config.DAILY_PLAN in config.PEAK_SLOTS_BY_PLAN else "focused"
    themes = daily_themes(plan, run_day)
    log.info("Daily plan: %s (themes: %s)", plan, ", ".join(themes))
    slot_index = 0
    for theme in themes:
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
        long_script = run(args, "long", None, stories, publish_at=slot("long", max(slot_index, len(themes))))
        short_ids = [s["video_id"] for s in done if s.get("video_id")]
        if long_script.get("video_id") and short_ids:
            from scripts import youtube_uploader

            youtube_uploader.link_full_video(short_ids, long_script["video_id"])
            add_full_video_to_comments(short_ids, long_script)
        archive_outputs("long_full_story" if len(themes) == 1 else "long_compilation")
    except Exception as exc:
        failures += 1
        long_script = None
        log.exception("Long-form video failed: %s", exc)
    if long_script and config.RAW_SHORT and len(themes) == 1:
        try:  # third video: the story's key film moments, no narration
            run_raw(args, long_script, publish_at=slot("raw", len(themes) + 1))
            archive_outputs("short_raw")
        except Exception as exc:
            failures += 1
            log.exception("Raw-footage Short failed: %s", exc)
    if not args.dry_run:
        post_channel_comments()     # anything already public (videos without a slot go live at once)
    log.info("Daily batch finished: %d Shorts, %d failure(s)", len(done), failures)
    return 0 if failures == 0 else (2 if failures < len(themes) + 1 else 1)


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
    ap.add_argument("--script", metavar="FILE",
                    help="use this script JSON (still fact-checked) for the single video, or the daily Short")
    ap.add_argument("--long-script", metavar="FILE", help="daily batch: script JSON for the long video")
    ap.add_argument("--daily", action="store_true",
                    help="daily batch: 1 Short + its full-story long video (DAILY_PLAN=variety: 3 Shorts + 1 long)")
    args = ap.parse_args()
    if args.check:
        return 0 if environment_check() else 1
    if args.daily:
        return run_daily(args)
    run(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
