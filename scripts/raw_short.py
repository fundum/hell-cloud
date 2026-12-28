"""Raw-footage Short: the day's key archival film moments, edited into a new piece.

Built after the long video from the footage it already fetched (temp/media), so it costs no
extra downloads. No voice-over, but it is not a re-upload: every shot gets a caption that
explains what you see with context from the story (Gemini vision), shots are re-framed with
slow push-in / pull-out moves, the opening moment freezes for a beat, an original piece of
music (scripts/music.py) plays under the projector sound, and the closing question and the
way to the full video end it. How it is cut and captioned (explained, a guessing game, slow,
numbered, a diary) changes from one to the next (scripts/formats.py).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts import formats  # noqa: E402
from scripts.utils import before_film, check_streams, get_logger, probe_duration, read_json, run_ffmpeg  # noqa: E402

log = get_logger("raw")


def _films(manifest: dict) -> list[Path]:
    """Distinct film clips (3 s or longer) in story order."""
    assets = manifest.get("assets", {})
    order = list(dict.fromkeys(a for seg in manifest.get("segments", []) for a in seg["assets"]))
    films = [config.ROOT / assets[a]["file"] for a in order
             if assets.get(a, {}).get("kind") == "video" and (config.ROOT / assets[a].get("file", "")).exists()]
    return [f for f in films if (probe_duration(f) or 0) >= 3]


def _moments(manifest: dict, shots: int, seconds: float) -> list[tuple[Path, float]]:
    """(clip, steady start) of the moments chosen one by one for the long video (scripts/scout.py),
    spread over the whole story; [] when the video was cut from a few longer clips instead."""
    assets, out, seen = manifest.get("assets", {}), [], set()
    for seg in manifest.get("segments", []):
        for a, start in zip(seg["assets"], seg.get("starts") or []):
            rec = assets.get(a, {})
            path = config.ROOT / rec.get("file", "")
            if a in seen or "see" not in rec or start is None or not path.exists() \
                    or (rec.get("length") or 0) - start < seconds:
                continue
            seen.add(a)
            out.append((path, float(start), bool(rec.get("topic"))))
    story = [m for m in out if m[2]]
    out = story if len(story) >= shots * 2 else out
    n = min(len(out), config.RAW_MOMENTS)
    return [out[int(i * len(out) / n)][:2] for i in range(n)] if n >= shots else []


def pick_cuts(manifest: dict, n: int, title: str, story: str,
              dur: float = config.RAW_CLIP_SECONDS) -> list[tuple[Path, float]]:
    """The n most important moments as (clip, start second): Gemini ranks sampled frames from
    every film clip; each cut starts just before its key frame. The strongest moment opens
    the Short (hook), the rest follow in story order. Fallback: evenly spread clips."""
    from scripts.vision import rank_frames

    ready = _moments(manifest, n, dur)
    if ready:
        frames = []
        for i, (src, start) in enumerate(ready):
            frame = config.CLIPS_DIR / f"rawcand_{i:02d}.jpg"
            run_ffmpeg(["-ss", f"{start + 1.5:.2f}", "-i", src, "-frames:v", "1", "-q:v", "3",
                        "-vf", "scale=480:-2", frame])
            frames.append(frame)
        top = (rank_frames(frames, title, story, n) or [int(i * len(ready) / n) for i in range(n)])[:n]
        top += [i for i in range(len(ready)) if i not in top][:n - len(top)]
        return [ready[i] for i in top[:1] + sorted(top[1:])]
    films = _films(manifest)[:config.RAW_MAX_SOURCE_CLIPS]
    cands: list[tuple[int, float, Path]] = []      # (clip index, frame time, frame path)
    for ci, src in enumerate(films):
        length = probe_duration(src) or 0
        for k, frac in enumerate((0.15, 0.45, 0.75)):
            t = length * frac
            frame = config.CLIPS_DIR / f"rawcand_{ci:02d}_{k}.jpg"
            try:
                run_ffmpeg(["-ss", f"{t:.2f}", "-i", src, "-frames:v", "1", "-q:v", "3",
                            "-vf", "scale=480:-2", frame])
                cands.append((ci, t, frame))
            except RuntimeError:
                pass
    ranked = rank_frames([c[2] for c in cands], title, story, n * 2) if cands else None
    cuts: list[tuple[int, float]] = []
    if ranked:
        for idx in ranked:
            ci, t, _ = cands[idx]
            length = probe_duration(films[ci]) or dur
            start = min(max(0.0, t - dur * 0.35), max(0.0, length - dur - 0.2))
            # one cut per clip unless it is a long film and the moments are far apart
            if any(c == ci and abs(st - start) < dur * 1.5 for c, st in cuts):
                continue
            if sum(1 for c, _ in cuts if c == ci) >= 2:
                continue
            cuts.append((ci, start))
            if len(cuts) >= n:
                break
    if len(cuts) < min(n, config.RAW_MIN_CLIPS):  # fallback: spread across the story
        step = max(1, len(films) / max(1, n))
        cuts = [(int(i * step), max(0.0, (probe_duration(films[int(i * step)]) or dur) * 0.3))
                for i in range(min(n, len(films)))]
    if not cuts:
        return []
    hook, rest = cuts[0], sorted(cuts[1:])
    return [(films[ci], st) for ci, st in [hook] + rest]


def build_ass(spec: dict, total: float, hook: str, cards: list[str], year: str,
              card_times: list[tuple[float, float]], closing: dict | None = None,
              closing_start: float | None = None, stamp: str = "", seed: str = "") -> str:
    from scripts.generate_voice import (_ass_escape, _ass_time, closing_events, end_line_events,
                                        header_events, _wrap)

    W, H = spec["width"], spec["height"]
    fs = spec["caption_font_size"]
    look = spec.get("look") or formats.LOOKS["classic"]
    head_font, accent = look["header_font"], formats._c(look["accent"])
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Card,{spec.get('caption_font', config.CAPTION_FONT)},{int(fs * 0.78)},&H00FFFFFF,&H00FFFFFF,{config.CAPTION_OUTLINE},{config.CAPTION_SHADOW},0,0,0,0,100,100,1,0,1,{spec['caption_outline']},3,2,{spec['caption_margin_lr'][0]},{spec['caption_margin_lr'][1]},{spec['caption_margin_v']},1
Style: Title,{head_font},{spec['title_font_size']},{look['text']},{look['text']},{look['box']},&H00000000,0,0,0,0,100,100,0.5,0,1,0,0,8,{spec['title_margin_lr']},{spec['title_margin_lr']},{spec['title_margin_v']},1
Style: HeaderBox,{config.HEADER_FONT},10,{look['box']},{look['box']},{look['box']},&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
Style: EndLine,{config.HEADER_FONT},{int(H * 0.03)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,1,0,3,{int(H * 0.008)},0,8,0,0,0,1
Style: Closing,{head_font},{int(H * 0.06)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0.5,0,1,3,0,8,0,0,0,1
Style: Stamp,{config.HEADER_FONT},{int(H * 0.024)},{accent},{accent},&H00000000,&H64000000,0,0,0,0,100,100,3,0,1,3,0,8,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines, bottom = header_events(hook, spec, total + config.OUTRO_PAD)
    stamp = stamp or (f"REAL FOOTAGE \u00b7 {year}" if year else "REAL FOOTAGE")
    lines.append(f"Dialogue: 3,{_ass_time(0)},{_ass_time(max(0.0, total - config.SHORT_END_LINE_SECONDS))},"
                 f"Stamp,,0,0,0,,{{\\an8\\pos({W // 2},{bottom + int(H * 0.018)})\\fad(300,300)}}{stamp}")
    if config.SHORT_END_LINE:
        lines += end_line_events(spec, total, bottom, formats.end_line(seed or hook))
    if closing and closing_start is not None:
        lines += closing_events(closing, spec, closing_start, total + config.OUTRO_PAD, bottom)
    for i, (text, (t0, t1)) in enumerate(zip(cards, card_times)):
        if not text:
            continue
        size = int(fs * 0.78)                       # at most three lines, so the film stays visible
        room = W - sum(spec["caption_margin_lr"])
        while size > fs * 0.5 and len(_wrap(text.upper(), config.ASSETS_DIR / "fonts" / look["header_file"], size, room)) > 3:
            size = int(size * 0.94)
        color = formats._c(look["colors"][i % len(look["colors"])])
        lines.append(f"Dialogue: 2,{_ass_time(t0)},{_ass_time(t1)},Card,,0,0,0,,"
                     f"{{\\fad(250,250)\\fs{size}\\c{color}}}{_ass_escape(text.upper())}")
    return head + "\n".join(lines) + "\n"


def spoken_lines(script: dict, cards: list[str], guess: bool) -> tuple[str, str]:
    """Two short sentences for the narrator: a hook for the first shot and one surprising fact near the end.
    The film and the music carry everything in between. ("", "") when Gemini cannot answer."""
    from scripts.storyboard import _call

    told = " ".join(g.get("text", "") for g in script.get("narration_segments", []))[:5000]
    d = _call([
        f'Story: "{script.get("title", "")}" ({script.get("year", "")}). {told}\n\n'
        "A Short of archival film about it has these captions:\n" + "\n".join(f"- {c}" for c in cards if c)
        + "\n\nWrite two spoken sentences for a calm, warm narrator, in plain words, only with facts from the story:\n"
        '"open": 8-13 words, a hook with the most surprising concrete detail'
        + (", WITHOUT giving away what the thing is" if guess else "") + ".\n"
        '"close": 9-15 words, the one fact that makes the viewer see it differently; not in the captions.\n'
        'Return ONLY JSON: {"lines": [{"open": str, "close": str}]}'], "lines", cheap_first=True)
    got = ((d or {}).get("lines") or [{}])[0]
    clean = lambda k: re.sub(r"[<>{}\\*]", "", str(got.get(k) or "")).strip() if isinstance(got, dict) else ""
    return tuple(t if 5 <= len(t.split()) <= 19 else "" for t in (clean("open"), clean("close")))


def record(text: str, name: str, voice: str, room: float) -> tuple[Path, float] | None:
    """(sound file, seconds) of one spoken line, slightly quicker when it would not fit its shot."""
    from scripts.generate_voice import synthesize

    raw, wav = config.TEMP_DIR / f"{name}.mp3", config.TEMP_DIR / f"{name}.wav"
    try:
        synthesize(text, raw, narrator=voice)
        length = probe_duration(raw) or 0
        speed = min(1.18, max(1.0, length / room))
        run_ffmpeg(["-i", raw, "-af", f"atempo={speed:.3f},aresample=48000", "-ac", "1", wav])
        length = probe_duration(wav) or 0
        return (wav, length) if 0 < length <= room + 1.0 else None
    except Exception as exc:                 # the Short still works without it
        log.warning("Spoken line skipped: %s", str(exc)[:150])
        return None


def mux(video: Path, total: float, out: Path, music: Path | None = None,
        grade: str = config.VINTAGE_FILTER, voices: list[tuple[Path, float, float]] = ()) -> None:
    """Burn captions + vintage look; audio = original music + projector ambience."""
    from scripts.render_video import pick_ambient

    rel_subs = config.RAW_CAPTIONS_FILE.relative_to(config.ROOT).as_posix()
    fonts = (config.ASSETS_DIR / "fonts").relative_to(config.ROOT).as_posix()
    vf = f"[0:v]{grade},subtitles='{rel_subs}':fontsdir='{fonts}',format=yuv420p[v]"
    ambient = pick_ambient()
    # fades, then the same loudness target as narrated videos (music-only is otherwise quiet)
    fade = (f"afade=t=in:d=1.0,afade=t=out:st={max(0, total - 1.5):.2f}:d=1.5,"
            f"{config.LOUDNORM},aresample=48000")
    if music and ambient:
        inputs = ["-i", video, "-i", music, "-stream_loop", "-1", "-i", ambient]
        af = (f"[1:a]aformat=channel_layouts=mono,volume={config.RAW_MUSIC_DB}dB[m];"
              f"[2:a]aformat=channel_layouts=mono,volume={config.RAW_AMBIENT_UNDER_MUSIC_DB}dB[p];"
              f"[m][p]amix=inputs=2:duration=first:normalize=0,{fade}[a]")
    elif music or ambient:
        src = music or ambient
        db = config.RAW_MUSIC_DB if music else config.RAW_AMBIENT_DB
        inputs = ["-i", video] + ([] if music else ["-stream_loop", "-1"]) + ["-i", src]
        af = f"[1:a]aformat=channel_layouts=mono,volume={db}dB,{fade}[a]"
    else:  # silent track: YouTube handles videos without audio poorly
        inputs = ["-i", video, "-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=48000:cl=mono"]
        af = "[1:a]anull[a]"
    if voices:                               # the music steps back while somebody speaks
        n = sum(1 for x in inputs if x == "-i")
        talk = "+".join(f"between(t,{at - 0.25:.2f},{at + d + 0.25:.2f})" for _, at, d in voices)
        bed, tail = af.rsplit(fade, 1) if fade in af else ("[1:a]", "[a]")
        bed = bed.rstrip(",")
        lines = "".join(f"[{n + i}:a]aformat=channel_layouts=mono,adelay={int(at * 1000)}:all=1,apad[v{i}];"
                        for i, (_, at, _) in enumerate(voices))
        marks = "".join(f"[v{i}]" for i in range(len(voices)))
        af = (f"{bed}{',' if not bed.endswith(']') else ''}volume='if({talk},{config.RAW_DUCK},1)':eval=frame[bed];{lines}"
              f"[bed]{marks}amix=inputs={len(voices) + 1}:duration=first:normalize=0,{fade}{tail}")
        inputs += [x for p, _, _ in voices for x in ("-i", p)]
    fmt = "short"
    run_ffmpeg(inputs + [
        "-filter_complex", f"{vf};{af}", "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
        "-r", config.FPS, "-c:v", "libx264", "-preset", config.FINAL_PRESET, "-crf", config.FINAL_CRF,
        "-maxrate", config.FINAL_MAXRATE[fmt], "-bufsize", f"{int(config.FINAL_MAXRATE[fmt][:-1]) * 2}M",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", config.AUDIO_BITRATE, "-ar", "48000",
        "-movflags", "+faststart", out,
    ])


def _motion(src: Path, out: Path, dur: float, W: int, H: int, push: bool, freeze: float = 0.0) -> None:
    """Re-frame a shot with a slow push-in (or pull-out); optionally freeze its last frame."""
    z = config.RAW_ZOOM
    k = f"(1+{z}*t/{dur})" if push else f"(1+{z}-{z}*t/{dur})"
    # per-frame scale + centre crop at 2x size (smooth motion); unlike zoompan it keeps the
    # clip's timestamps, which the crossfade join depends on
    vf = (f"scale=w='trunc({W * 2}*{k}/2)*2':h='trunc({H * 2}*{k}/2)*2':eval=frame:flags=bilinear,"
          f"crop={W * 2}:{H * 2},scale={W}:{H},setsar=1")
    if freeze > 0:
        vf += f",tpad=stop_mode=clone:stop_duration={freeze:.2f}"
    run_ffmpeg(["-i", src, "-vf", vf + f",fps={config.FPS},format=yuv420p", "-an", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "18", "-t", f"{dur + freeze:.3f}", out])


def build(long_script: dict, out: Path) -> dict | None:
    """Render the raw Short from the long video's footage. Returns its script dict, or None
    when there is not enough film."""
    from scripts.generate_script import load_history
    from scripts.render_video import render_video_clip, xfade_join

    manifest = read_json(config.MANIFEST_FILE) or {}
    story = " ".join(str(long_script.get(k, "")) for k in ("hook", "description"))
    style = formats.assign_raw(long_script, load_history())
    kind = formats.RAW_FORMATS[style["format"]]
    cuts = pick_cuts(manifest, kind["shots"], long_script.get("title", ""), story, kind["seconds"])
    if len(cuts) < config.RAW_MIN_CLIPS:
        log.warning("Raw Short skipped: only %d film moments available", len(cuts))
        return None
    from scripts.fact_check import verify
    from scripts.music import compose
    from scripts.vision import caption_frames

    clips = [c for c, _ in cuts]
    spec = formats.spec("short", style)
    W, H, T = spec["width"], spec["height"], 0.5
    parts, durs, frames = [], [], []
    for i, (src, start) in enumerate(cuts):
        dur = kind["seconds"]
        base = config.CLIPS_DIR / f"raw_{i:02d}_base.mp4"
        part = config.CLIPS_DIR / f"raw_{i:02d}.mp4"
        render_video_clip(src, base, dur, W, H, spec["fg_overscan"], start, spec["backdrop"])
        freeze = config.RAW_HOOK_FREEZE if i == 0 else 0.0
        _motion(base, part, dur, W, H, push=i % 2 == 0, freeze=freeze)
        frame = config.CLIPS_DIR / f"raw_{i:02d}_cap.jpg"
        try:
            run_ffmpeg(["-ss", f"{dur * 0.45:.2f}", "-i", base, "-frames:v", "1", "-q:v", "3",
                        "-vf", "scale=540:-2", frame])
            frames.append(frame)
        except RuntimeError:
            frames.append(None)
        parts.append(part)
        durs.append(dur + freeze)
    joined, total = xfade_join(parts, durs, config.CLIPS_DIR / "raw_joined.mp4", "raw", T,
                               spec["look"]["transitions"])
    year = long_script.get("year", "")
    story = " ".join(str(long_script.get(k, "")) for k in ("hook", "description"))
    story += " " + " ".join(g.get("text", "") for g in long_script.get("narration_segments", []))
    cards = None
    if all(frames):
        cards = caption_frames(frames, long_script.get("title", ""), story, year, kind["captions"],
                               kind.get("words", 12))
    said = ("", "")
    if cards and config.RAW_VOICE:
        try:
            said = spoken_lines(long_script, cards, style["format"] == "guess")
        except Exception as exc:
            log.warning("Spoken lines skipped: %s", str(exc)[:150])
    if cards:  # new text, so it is fact-checked like every script
        try:
            seen = verify({"title": long_script.get("title", ""), "year": year,
                           "wikipedia_topics": long_script.get("wikipedia_topics"),
                           "narration_segments": [{"text": c} for c in [*cards, *said]]}, "short")
            checked = [g["text"] for g in seen["narration_segments"]]
            cards, said = checked[:len(cards)], tuple(checked[len(cards):len(cards) + 2])
        except (ValueError, RuntimeError) as exc:
            log.warning("Shot captions failed the fact check (%s); using the script's checked captions", exc)
            cards, said = None, ("", "")
    if not cards:  # fallback: the script's cards, from shot 2 on (the header opens)
        style["format"], kind = "explained", formats.RAW_FORMATS["explained"]   # they simply explain
        cards = [""] + [c for c in long_script.get("raw_cards", []) if c]
    cards = (cards + [""] * len(durs))[:len(durs)]
    times, t = [], 0.0
    for k, d in enumerate(durs):
        times.append((t + 0.4, t + d - T - 0.1))
        t += d - T
    closing = long_script.get("closing_thought") or {}
    closing_start = None
    if closing.get("text"):
        closing_start = times[-1][0]
        cards[-1] = ""  # the closing question owns the last shot
    voices: list[tuple[Path, float, float]] = []
    voice = (long_script.get("style") or {}).get("voice", "")
    # the opening line belongs to shot 1, the closing fact to the last shot that has a caption
    last = len(cards) - (2 if closing_start is not None else 1)
    for text, i in zip(said, (0, last)):
        got = record(text, f"raw_voice_{i}", voice, durs[i] - 0.4) if text and (i or not voices) else None
        if got:
            at = times[i][0] - (0.1 if i == 0 else 0)
            voices.append((got[0], at, got[1]))
            cards[i] = text
    if kind["number"]:
        filled = [i for i, c in enumerate(cards) if c and c not in said]
        for n, i in enumerate(filled, 1):
            cards[i] = f"{n}. {cards[i]}"
    old = before_film(long_script)        # the film is younger than the story: never date it to the story's year
    stamp = "OLD FILM, OLDER STORY" if old else kind["stamp"].format(year=year or "THE 1900s", n=sum(1 for c in cards if c and c not in said))
    hook = long_script.get("raw_hook") or long_script.get("screen_hook") or long_script.get("title", "")
    config.RAW_CAPTIONS_FILE.write_text(
        build_ass(spec, total, hook, cards, year, times, closing, closing_start, stamp,
                  str(long_script.get("topic_key")) + "raw"), encoding="utf-8")
    music = None
    if config.RAW_MUSIC:
        try:
            music = compose(total + 1, long_script.get("topic_key", "story"),
                            config.TEMP_DIR / "raw_music.m4a", style["mood"])
        except Exception as exc:
            log.warning("Music skipped: %s", exc)
    mux(joined, total, out, music, spec["look"]["grade"], voices)
    log.info("Raw Short: %d spoken line(s)", len(voices))
    check_streams(out, total)
    log.info("Raw Short rendered: %.1fs from %d clips -> %s", total, len(clips), out)
    return {
        "title": (f"On Old Film: {re.sub(r'^[^:]{0,20}: *', '', long_script.get('title', ''))}"[:95] if old else
                  long_script.get("raw_title")) or f"{long_script.get('year', '')} Raw Footage: {long_script.get('title', '')}"[:95],
        "year": long_script.get("year", ""),
        "theme": long_script.get("theme", ""),
        "topic_key": f"{long_script.get('topic_key', 'story')}-raw",
        "hook": hook,
        "screen_hook": hook,
        "thumbnail_text": hook,
        "thumbnail_style": "editorial" if style["format"] in ("slow", "diary") else "curiosity",
        "style": style,
        "thumbnail_focus": long_script.get("thumbnail_focus", ""),
        "closing_thought": long_script.get("closing_thought") or {},
        "description": (("Old archival film of the places, things and crafts behind a story from "
                         f"{long_script.get('year')}, edited by " if old else
                         "Real archival film, edited by ")
                        + f"{config.CHANNEL_NAME}: a short narration, a caption with a fact on every shot and "
                        "an original music score. "
                        + str(long_script.get("description", "")).split("\n")[0]
                        + ("\n\nThe story in this Short:\n" + "\n".join(f"\u2022 {c}" for c in cards if c)
                           if any(cards) else "")
                        + "\n\nMusic: an original score composed for this channel."),
        "tags": ["real footage", "archival film", "old film", "history"] + list(long_script.get("tags", [])),
        "captions": [c for c in cards if c],
        "format": "short",
        "clips": [str(c) for c in clips],
    }
