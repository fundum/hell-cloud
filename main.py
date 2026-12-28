"""Back to the 1900s - end-to-end archival video pipeline.

    python main.py --format short --dry-run      # build everything, no upload
    python main.py --format long --privacy unlisted
    python main.py --mock --dry-run               # offline test without GEMINI_API_KEY
    python main.py --check                        # verify FFmpeg + packages
    python main.py --daily                        # 1 Short + a long video telling its full story
"""
from __future__ import annotations

import argparse
import importlib
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config
from scripts import formats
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
    m = re.match(r"(1\d\d)\d", str(year or ""))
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


SHORTS_HERE = "[[shorts]]"       # replaced by links to the Shorts when the long video is uploaded


def shorts_block(shorts: list[dict]) -> str:
    shorts = [s for s in shorts if s.get("video_id")]
    return (("Watch the Short:\n" if len(shorts) == 1 else "Today's Shorts:\n") + "\n".join(
        f"\u25B6 {s['title']}: https://youtube.com/shorts/{s['video_id']}" for s in shorts)) if shorts else ""


def build_description(script: dict, credit_lines: list[str], fmt: str) -> str:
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
    tagline = formats.tagline(script)
    ct = script.get("closing_thought") or {}
    if ct.get("type") == "quote" and ct.get("by"):
        thought = f"\U0001F4AC \"{ct['text']}\" - {ct['by']}\nWhat do you think? Tell us in the comments."
    elif ct.get("text"):
        lead = "Question for you" if ct.get("type") == "question" else "Something to think about"
        thought = f"\U0001F4AC {lead}: {ct['text']}"
    else:
        thought = ""
    chapters = chapter_lines(script) if fmt == "long" else []
    head = [
        tagline,
        script["description"].strip(),
        thought,
        "Chapters:\n" + "\n".join(chapters) if chapters else "",
        SHORTS_HERE if fmt == "long" else "",
        hashtags.strip(),
        f"{config.CHANNEL_NAME} - real historical archives, original storytelling.",
        "Narration is an original script voiced with a synthetic (text-to-speech) voice.",
        "Archival sources & licenses (public domain / open license):",
    ]
    lines = list(credit_lines) or ["- none"]
    dropped = 0
    while True:  # YouTube limit is 5000 characters; drop trailing credits if needed
        tail = lines + ([f"- ...plus {dropped} more items from the same archives"] if dropped else [])
        text = "\n\n".join(p for p in head if p) + "\n" + "\n".join(tail)
        if len(text) <= (4500 if fmt == "long" else 4700) or not lines:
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
        **({"style": script["style"]} if script.get("style") else {}),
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
        script = generate_script.load(Path(given), fmt, stories)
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
        "description": build_description(script, credits, fmt),
        "tags": video_tags(script),
        "format": fmt,
        "year": script.get("year"),
        "theme": script.get("theme"),
        "topic_key": script.get("topic_key"),
        "video": str(config.FINAL_VIDEO),
        "thumbnail": str(config.THUMBNAIL_FILE),
        "kind": fmt,
    }
    write_json(config.METADATA_FILE, meta)
    log.info("=== 5/5 Upload ===")
    deliver(args, script, meta, config.OUTPUT_DIR, publish_at, shorts=stories)
    log.info("Done: %s -> %s", script["title"], config.FINAL_VIDEO)
    return script


_started = datetime.now(timezone.utc)
_last_live: datetime | None = None    # when this run last made a video public


def wait_for_slot(args: argparse.Namespace, kind: str, at_slot: bool = True) -> datetime | str | None:
    """"now" schedule: hold a finished video until its slot today, and PUBLISH_GAP_HOURS after the previous one.
    Returns None = upload it now, "later" = this job may not run that long, or the next day's slot
    when it would go out at night."""
    if str(args.publish_schedule).strip().lower() != "now" or args.privacy != "public":
        return None
    now = datetime.now(timezone.utc)
    offset = timedelta(hours=config.PEAK_TIMEZONE_OFFSET_HOURS)
    slot_hours = config.PEAK_SLOTS.get(kind, config.PEAK_SLOTS.get("short_1", 10.0))
    due = now
    if at_slot:
        today = (now + offset).replace(hour=0, minute=0, second=0, microsecond=0)
        due = max(due, today + timedelta(hours=slot_hours) - offset)
    if _last_live is not None:
        due = max(due, _last_live + timedelta(hours=config.PUBLISH_GAP_HOURS))
    local = due + offset
    if not config.DAY_STARTS <= local.hour < config.DAY_ENDS:
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        days = 1 if local.hour >= config.DAY_ENDS else 0
        return midnight + timedelta(days=days, hours=slot_hours) - offset
    if due > now:
        if due > _started + timedelta(hours=config.MAX_RUN_HOURS):
            return "later"
        log.info("Waiting until %s IST to publish", f"{local:%H:%M}")
        time.sleep((due - now).total_seconds())
    return None


def deliver(args: argparse.Namespace, script: dict, meta: dict, folder: Path, publish_at: datetime | None,
            shorts: list[dict] | None = None, full: dict | None = None, at_slot: bool = True) -> str | None:
    """Upload a finished video from `folder`, add it to its playlists and note it in the history.
    When YouTube takes no more today, or with --hold, the video is marked "held" for the next run."""
    kind, fmt = meta.get("kind", meta["format"]), meta["format"]
    script["video_id"], script["held"] = None, False
    if args.hold:
        script["held"] = True
        log.info("Kept for the next daily run (--hold): %s", script["title"])
        return None
    if args.dry_run:
        log.info("Upload skipped (--dry-run): %s", script["title"])
        if args.record_dry_run:
            update_history(script, fmt, None, True)
        return None
    from scripts import youtube_uploader

    global _last_live
    if publish_at is None:
        publish_at = wait_for_slot(args, kind, at_slot)
        if publish_at == "later":
            script["held"] = True
            log.info("Kept for its later time today: %s", script["title"])
            return None
    description = meta["description"].replace(SHORTS_HERE + "\n\n", (shorts_block(shorts or []) + "\n\n").lstrip("\n"))
    if kind == "raw" and full and full.get("video_id"):
        script["full_video"] = {"id": full["video_id"], "title": full["title"]}
        live = full.get("live_from")
        later = ""
        if live and live > (publish_at or datetime.now(timezone.utc)):   # this Short is public before the full video
            ist = live + timedelta(hours=config.PEAK_TIMEZONE_OFFSET_HOURS)
            later = f" (live from {ist.hour % 12 or 12}:{ist:%M %p} IST, {ist:%B} {ist.day})"
        description = f"\u25B6 Full story: https://youtu.be/{full['video_id']}{later}\n\n{description}"
    try:
        video_id = youtube_uploader.upload(folder / config.FINAL_VIDEO.name, meta["title"], description, meta["tags"],
                                           folder / config.THUMBNAIL_FILE.name, args.privacy, publish_at=publish_at)
    except youtube_uploader.UploadLimit as exc:
        script["held"] = True
        log.warning("%s: \"%s\" is kept and will be published by the next daily run", exc, script["title"])
        return None
    playlists = {"short": [config.PLAYLIST_SHORTS], "raw": [config.PLAYLIST_RAW]}.get(
        kind, [config.PLAYLIST_LONG, config.PLAYLIST_BY_THEME.get(script.get("theme"), "")])
    youtube_uploader.add_to_playlists(video_id, [p for p in playlists if p])
    write_json(folder / config.METADATA_FILE.name, {
        **meta, "description": description, "video_id": video_id,
        **({"publish_at": publish_at.isoformat()} if publish_at else {})})
    script["video_id"], script["live_from"] = video_id, publish_at
    if publish_at is None:
        _last_live = datetime.now(timezone.utc)
    update_history(script, fmt, video_id, False)
    return video_id


def connect(shorts: list[dict], long_script: dict) -> None:
    """Put the long video's link in its Shorts (description and waiting comment)."""
    short_ids = [s["video_id"] for s in shorts if s.get("video_id")]
    if long_script.get("video_id") and short_ids:
        from scripts import youtube_uploader

        youtube_uploader.link_full_video(short_ids, long_script["video_id"])
        add_full_video_to_comments(short_ids, long_script)


# ---------------------------------------------------------------------------
# Finished videos waiting to be published
# ---------------------------------------------------------------------------
def _online(videos: list[dict]) -> list[dict]:
    return [{"video_id": v["video_id"], "title": v["title"]} for v in videos if v.get("video_id")]


def save_waiting(folders: list[Path], shorts: list[dict], full: dict | None) -> None:
    """Note the held videos (and the videos already online that belong to them) for the next daily
    run. On GitHub the files themselves are in this run's artifact."""
    write_json(config.PENDING_FILE, {
        "run": os.getenv("GITHUB_RUN_ID", ""), "artifact": f"video-{os.getenv('GITHUB_RUN_NUMBER', '')}",
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "folders": [f.relative_to(config.ROOT).as_posix() for f in folders],
        "shorts_online": _online(shorts), "full_online": _online([full] if full else [])})
    log.info("%d finished video(s) wait for the next daily run", len(folders))


def publish_waiting(args: argparse.Namespace, slot, at_slot: bool = True) -> bool:
    """Upload the finished videos of an earlier run. False when there is nothing (left) to publish."""
    waiting = read_json(config.PENDING_FILE)
    if not waiting:
        return False
    found = [(root, root / f) for f in waiting.get("folders", []) for root in (config.PENDING_DIR, config.ROOT)
             if (root / f / config.FINAL_VIDEO.name).exists() and (root / f / config.METADATA_FILE.name).exists()]
    if not found:
        log.warning("The waiting videos could not be found any more; making new ones instead")
        config.PENDING_FILE.unlink(missing_ok=True)
        return False
    log.info("Publishing %d finished video(s) from %s", len(found), waiting.get("date"))
    shorts, left = list(waiting.get("shorts_online", [])), []
    full = (waiting.get("full_online") or [None])[0]
    for i, (root, folder) in enumerate(found):
        meta, script = read_json(folder / config.METADATA_FILE.name), read_json(folder / config.SCRIPT_FILE.name)
        kind = meta.get("kind", meta["format"])
        deliver(args, script, meta, folder, slot(kind, i), shorts=shorts, full=full, at_slot=at_slot)
        if script["held"]:
            left.append(folder)
        elif kind == "short":
            shorts.append(script)
        elif kind == "long":
            full = script
            connect(shorts, script)
    config.PENDING_FILE.unlink(missing_ok=True)
    if left:
        write_json(config.PENDING_FILE, {**waiting, "folders": [f.relative_to(found[0][0]).as_posix() for f in left],
                   "shorts_online": _online(shorts), "full_online": _online([full] if full else [])})
    return True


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
    meta = {"title": raw["title"], "description": build_description(raw, credits, "short"), "tags": video_tags(raw), "format": "short",
            "year": raw.get("year"), "theme": raw.get("theme"), "topic_key": raw["topic_key"],
            "video": str(config.FINAL_VIDEO), "thumbnail": str(config.THUMBNAIL_FILE), "kind": "raw"}
    write_json(config.METADATA_FILE, meta)
    write_json(config.SCRIPT_FILE, raw)
    deliver(args, raw, meta, config.OUTPUT_DIR, publish_at, full=long_script)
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
    late_run = datetime.now(timezone.utc) > run_midnight + timedelta(hours=config.PEAK_LAST_HOUR)
    base: datetime | None = None   # first upload time (gap mode)
    shorts_done = 0

    def slot(kind: str, i: int) -> datetime | None:
        """When video i (kind 'short'/'long') should go public; None = immediately."""
        nonlocal base
        if args.dry_run or args.hold or schedule in ("0", "none", ""):
            return None
        now = datetime.now(timezone.utc)
        hour = (now + timedelta(hours=config.PEAK_TIMEZONE_OFFSET_HOURS)).hour
        if schedule == "now" and config.DAY_STARTS <= hour < config.DAY_ENDS:
            return None
        if schedule in ("now", "peak"):     # "now" at night waits for the next slots
            key = kind if kind in ("long", "raw") else f"short_{shorts_done + 1}"
            hours = config.PEAK_SLOTS.get(key)
            if hours is None:
                return None
            when = run_midnight + timedelta(hours=hours, days=1 if late_run else 0)    # never at night
            if when > now + timedelta(minutes=10):
                return when
            return None
        try:  # numeric gap in hours
            gap = timedelta(hours=float(schedule))
        except ValueError:
            return None
        if base is None:
            base = now
            return None
        return max(base + i * gap, now)

    if not (args.dry_run or args.hold or args.mock or args.script):
        folders = (read_json(config.PENDING_FILE) or {}).get("folders", [])
        only_raw = bool(folders) and all(f.endswith("short_raw") for f in folders)
        if publish_waiting(args, slot, at_slot=not only_raw):
            post_channel_comments()
            if not only_raw or config.PENDING_FILE.exists():    # a left-over raw Short does not replace today's story
                return 0
    held: list[Path] = []
    queued = read_json(config.NEXT_STORY_FILE) or {}
    if queued.get("scripts") and not (args.dry_run or args.hold or args.mock or args.script):
        folder = config.ROOT / queued["scripts"]
        config.NEXT_STORY_FILE.unlink(missing_ok=True)      # tried once; a problem never blocks later days
        if (folder / "short.json").exists() and (folder / "long.json").exists():
            args.script, args.long_script = str(folder / "short.json"), str(folder / "long.json")
            log.info("Telling the queued story: %s", queued["scripts"])

    def build(*a, **kw) -> dict:
        """A ready-made script that fails is replaced by a new story."""
        try:
            return run(args, *a, **kw)
        except Exception as exc:
            if not args.script and not args.long_script:
                raise
            log.exception("The ready script failed (%s); writing a new one", exc)
            args.script = args.long_script = None
            return run(args, *a, **kw)

    def keep(script: dict, label: str) -> None:
        folder = archive_outputs(label)
        if script.get("held"):
            held.append(folder)

    plan = config.DAILY_PLAN if config.DAILY_PLAN in config.PEAK_SLOTS_BY_PLAN else "focused"
    themes = daily_themes(plan, run_day)
    log.info("Daily plan: %s (themes: %s)", plan, ", ".join(themes))
    slot_index = 0
    for theme in themes:
        try:
            script = build("short", theme, publish_at=slot("short", slot_index))
            slot_index += 1
            shorts_done += 1
            keep(script, f"short_{theme}")
            done.append(script)
        except Exception as exc:
            failures += 1
            log.exception("Short for theme %s failed: %s", theme, exc)
    try:
        if args.mock:
            stories = None
        else:
            stories = done or None  # with no Shorts, Gemini picks the stories itself
        long_script = build("long", None, stories, publish_at=slot("long", max(slot_index, len(themes))))
        connect(done, long_script)
        keep(long_script, "long_full_story" if len(themes) == 1 else "long_compilation")
    except Exception as exc:
        failures += 1
        long_script = None
        log.exception("Long-form video failed: %s", exc)
    if long_script and config.RAW_SHORT and len(themes) == 1:
        try:  # third video: the story's key film moments, no narration
            raw = run_raw(args, long_script, publish_at=slot("raw", len(themes) + 1))
            if raw:
                keep(raw, "short_raw")
        except Exception as exc:
            failures += 1
            log.exception("Raw-footage Short failed: %s", exc)
    if held:
        save_waiting(held, done, long_script)
    if not args.dry_run:
        post_channel_comments()     # anything already public (videos without a slot go live at once)
    log.info("Daily batch finished: %d Shorts, %d failure(s)", len(done), failures)
    return 0 if failures == 0 else (2 if failures < len(themes) + 1 else 1)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--format", choices=list(config.FORMATS), default=config.DEFAULT_FORMAT)
    ap.add_argument("--dry-run", action="store_true", help="build the video but do not upload")
    ap.add_argument("--hold", action="store_true",
                    help="daily batch: build the videos now, let the next daily run publish them")
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default=config.YOUTUBE_PRIVACY)
    ap.add_argument("--mock", action="store_true", help="use the built-in sample script (no Gemini call)")
    ap.add_argument("--record-dry-run", action="store_true", help="also log dry runs in state/history.json")
    ap.add_argument("--keep-temp", action="store_true", help="do not clear temp/ before running")
    ap.add_argument("--check", action="store_true", help="verify FFmpeg and Python packages, then exit")
    ap.add_argument("--theme", choices=list(config.THEMES), default=None, help="force a theme (single video)")
    ap.add_argument("--publish-schedule", default=config.PUBLISH_SCHEDULE,
                    help="daily batch: 'now' (public once built, never at night), 'peak' (peak-hour slots), "
                         "hours between videos, or 0 (all at once, any hour)")
    ap.add_argument("--script", metavar="FILE",
                    help="use this script JSON (still fact-checked) for the single video, or the daily Short")
    ap.add_argument("--long-script", metavar="FILE", help="daily batch: script JSON for the long video")
    ap.add_argument("--publish-waiting", action="store_true",
                    help="only publish the finished videos that wait, each at its time")
    ap.add_argument("--daily", action="store_true",
                    help="daily batch: 1 Short + its full-story long video (DAILY_PLAN=variety: 3 Shorts + 1 long)")
    args = ap.parse_args()
    if args.check:
        return 0 if environment_check() else 1
    if args.publish_waiting:
        publish_waiting(args, lambda kind, i: None)
        post_channel_comments()
        return 0
    if args.daily:
        return run_daily(args)
    run(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
