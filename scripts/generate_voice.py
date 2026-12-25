"""Narrate the script with edge-tts and build word-timed .ass captions.

Outputs:
    temp/voice.mp3          cleaned (silence-trimmed, loudness-normalised) narration
    temp/captions.ass       documentary captions + year badge, timed to the voice
    temp/voice_timing.json  per-segment start/end times used by the renderer
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.utils import get_logger, read_json, run_ffmpeg, write_json  # noqa: E402

log = get_logger("voice")
TICKS = 10_000_000  # edge-tts offsets are in 100 ns units


# ---------------------------------------------------------------------------
# edge-tts
# ---------------------------------------------------------------------------
async def _synth(text: str, voice: str, out_mp3: Path) -> list[dict]:
    import edge_tts

    kwargs = dict(rate=config.VOICE_RATE, pitch=config.VOICE_PITCH, volume=config.VOICE_VOLUME)
    try:
        comm = edge_tts.Communicate(text, voice, boundary="WordBoundary", **kwargs)
    except TypeError:  # edge-tts < 7 always emits WordBoundary
        comm = edge_tts.Communicate(text, voice, **kwargs)
    words: list[dict] = []
    with open(out_mp3, "wb") as fh:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                fh.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / TICKS
                words.append({"text": chunk["text"], "start": start,
                              "end": start + chunk["duration"] / TICKS})
    return words


def synthesize(text: str, out_mp3: Path) -> list[dict]:
    last: Exception | None = None
    for voice in (config.VOICE, config.VOICE_FALLBACK):
        for attempt in range(1, 4):
            try:
                words = asyncio.run(_synth(text, voice, out_mp3))
                if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                    if not words:
                        words = _estimate_words(text, out_mp3)
                    return words
                raise RuntimeError("no audio returned")
            except Exception as exc:
                last = exc
                log.warning("edge-tts %s attempt %d failed: %s", voice, attempt, exc)
                time.sleep(3 * attempt)
    raise RuntimeError(f"edge-tts failed for all voices: {last}")


def _estimate_words(text: str, mp3: Path) -> list[dict]:
    """Fallback timing if no WordBoundary events arrive: spread words evenly."""
    from scripts.utils import probe_duration

    dur = probe_duration(mp3) or len(text.split()) / 2.6
    tokens = text.split()
    weights = [max(1, len(t)) for t in tokens]
    total = sum(weights)
    t, out = 0.0, []
    for tok, w in zip(tokens, weights):
        d = dur * w / total
        out.append({"text": tok, "start": t, "end": t + d})
        t += d
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^\w]", "", s.lower())


def attach_punctuation(words: list[dict], text: str) -> list[dict]:
    """Replace edge-tts word texts with the original tokens (keeps punctuation)."""
    tokens = text.split()
    ptr = 0
    for w in words:
        nw = _norm(w["text"])
        for j in range(ptr, min(ptr + 4, len(tokens))):
            nt = _norm(tokens[j])
            if nt and (nt == nw or nt.startswith(nw) or nw.startswith(nt)):
                # glue punctuation-only tokens (e.g. dashes) skipped in between
                w["text"] = tokens[j]
                ptr = j + 1
                while ptr < len(tokens) and not _norm(tokens[ptr]):
                    w["text"] += " " + tokens[ptr]
                    ptr += 1
                break
    return words


# ---------------------------------------------------------------------------
# Audio processing
# ---------------------------------------------------------------------------
def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def process_segment(raw_mp3: Path, out_wav: Path, lead_trim: float, gap: float) -> None:
    """Trim leading silence exactly (keeps word timings), strip trailing silence
    with silenceremove, then append the inter-segment pause."""
    af = f"atrim=start={lead_trim:.3f},asetpts=PTS-STARTPTS,{config.SILENCE_TRIM}"
    if gap > 0:
        af += f",apad=pad_dur={gap:.3f}"
    run_ffmpeg(["-i", raw_mp3, "-af", af, "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", out_wav])


# ---------------------------------------------------------------------------
# Captions (.ass)
# ---------------------------------------------------------------------------
def _ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")")


def chunk_words(words: list[dict], max_words: int, max_chars: int) -> list[list[dict]]:
    chunks: list[list[dict]] = []
    cur: list[dict] = []
    for i, w in enumerate(words):
        cur.append(w)
        text_len = len(" ".join(x["text"] for x in cur))
        nxt = words[i + 1] if i + 1 < len(words) else None
        sentence_end = bool(re.search(r"[.!?;:]$|[.!?][\"')]$", w["text"]))
        comma = w["text"].endswith(",") and len(cur) >= 2
        long_gap = nxt is not None and nxt["start"] - w["end"] > 0.45
        too_long = nxt is not None and text_len + 1 + len(nxt["text"]) > max_chars
        if len(cur) >= max_words or sentence_end or comma or long_gap or too_long or nxt is None:
            chunks.append(cur)
            cur = []
    return chunks


def _title_text(title: str, year: str) -> str:
    """Title with the leading year/decade in amber, e.g. '{amber}1931:{white} The Woman...'."""
    t = _ass_escape(title)
    m = re.match(r"^((?:1[89]\d\d|19\d0s)(?:\s*[-–]\s*(?:1[89]\d\d|19\d0s))?:?)\s*(.*)$", t)
    if m:
        return (f"{{\\c{config.CAPTION_HIGHLIGHT}}}{m.group(1)}"
                f"{{\\c{config.TITLE_TEXT}}} {m.group(2)}")
    return t


def build_ass(words: list[dict], fmt: str, year: str, total: float, title: str = "") -> str:
    spec = config.FORMATS[fmt]
    W, H = spec["width"], spec["height"]
    ml, mr = spec["caption_margin_lr"]
    fs, ol = spec["caption_font_size"], spec["caption_outline"]
    yfs = spec["year_font_size"]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{config.CAPTION_FONT},{fs},{config.CAPTION_PRIMARY},{config.CAPTION_HIGHLIGHT},{config.CAPTION_OUTLINE},{config.CAPTION_SHADOW},-1,0,0,0,100,100,0.5,0,1,{ol},2,2,{ml},{mr},{spec['caption_margin_v']},1
Style: Title,{config.CAPTION_FONT},{spec['title_font_size']},{config.TITLE_TEXT},{config.TITLE_TEXT},{config.TITLE_BOX},&H00000000,-1,0,0,0,100,100,0.5,0,3,{spec['title_box_pad']},0,8,{spec['title_margin_lr']},{spec['title_margin_lr']},{spec['title_margin_v']},1
Style: Year,{config.CAPTION_FONT},{yfs},{config.YEAR_BADGE_TEXT},{config.YEAR_BADGE_TEXT},{config.YEAR_BADGE_BG},&H64000000,-1,0,0,0,100,100,4,0,3,{max(10, yfs // 7)},0,8,40,40,{spec['year_margin_v']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: list[str] = []
    show_title = bool(title) and spec.get("title_on_screen")
    if show_title:  # pinned at the top for the whole video
        lines.append(f"Dialogue: 2,{_ass_time(0.0)},{_ass_time(total + config.OUTRO_PAD)},Title,,0,0,0,,"
                     f"{{\\fad(300,0)}}{_title_text(title, year)}")
    if year and not show_title:
        end = min(config.YEAR_BADGE_SECONDS, max(1.5, total))
        lines.append(f"Dialogue: 1,{_ass_time(0.15)},{_ass_time(end)},Year,,0,0,0,,"
                     f"{{\\fad(250,400)}}{_ass_escape(year)}")
    chunks = chunk_words(words, spec["caption_max_words"], spec["caption_max_chars"])
    for ci, chunk in enumerate(chunks):
        start = chunk[0]["start"]
        nxt_start = chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else None
        end = chunk[-1]["end"] + 0.25
        if nxt_start is not None and nxt_start - chunk[-1]["end"] < 0.6:
            end = nxt_start  # no flicker between consecutive captions
        if nxt_start is not None:
            end = min(end, nxt_start)
        texts = [_ass_escape(w["text"]) for w in chunk]
        if spec["caption_highlight"]:
            color = config.CAPTION_COLORS[ci % len(config.CAPTION_COLORS)]  # rotate per caption
            pop = spec.get("caption_pop", 100)
            for k, w in enumerate(chunk):
                ws = start if k == 0 else w["start"]
                we = chunk[k + 1]["start"] if k + 1 < len(chunk) else end
                if we - ws < 0.02:
                    continue
                parts = [f"{{\\c{color}\\fscx{pop}\\fscy{pop}}}{t}"
                         f"{{\\c{config.CAPTION_PRIMARY}\\fscx100\\fscy100}}"
                         if j == k else t for j, t in enumerate(texts)]
                lines.append(f"Dialogue: 0,{_ass_time(ws)},{_ass_time(we)},Caption,,0,0,0,,{' '.join(parts)}")
        else:
            lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Caption,,0,0,0,,{' '.join(texts)}")
    return header + "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Pipeline step
# ---------------------------------------------------------------------------
def generate(script: dict | None = None, fmt: str | None = None) -> dict:
    script = script or read_json(config.SCRIPT_FILE)
    if not script:
        raise RuntimeError("No script found; run scripts/generate_script.py first.")
    fmt = fmt or script.get("format") or config.DEFAULT_FORMAT
    seg_dir = config.TEMP_DIR / "voice_segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    segments = script["narration_segments"]

    all_words: list[dict] = []
    timing: list[dict] = []
    wavs: list[Path] = []
    cursor = 0.0
    for i, seg in enumerate(segments):
        raw = seg_dir / f"seg{i:02d}.mp3"
        wav = seg_dir / f"seg{i:02d}.wav"
        words = attach_punctuation(synthesize(seg["text"], raw), seg["text"])
        lead = max(0.0, words[0]["start"] - 0.08) if words else 0.0
        gap = config.SEGMENT_GAP if i < len(segments) - 1 else 0.0
        process_segment(raw, wav, lead, gap)
        dur = wav_duration(wav)
        speech_end = cursor + (words[-1]["end"] - lead if words else dur - gap)
        for w in words:
            all_words.append({"text": w["text"], "start": cursor + w["start"] - lead,
                              "end": cursor + w["end"] - lead})
        timing.append({"index": i, "start": round(cursor, 3), "end": round(cursor + dur, 3),
                       "speech_end": round(min(speech_end, cursor + dur), 3),
                       "words": len(seg["text"].split())})
        wavs.append(wav)
        log.info("Segment %d: %.2fs", i + 1, dur)
        cursor += dur

    # Concatenate, normalise loudness, encode MP3.
    concat_list = seg_dir / "concat.txt"
    concat_list.write_text("".join(f"file '{w.name}'\n" for w in wavs), encoding="utf-8")
    run_ffmpeg(["-f", "concat", "-safe", "0", "-i", concat_list,
                "-af", config.LOUDNORM, "-ar", "48000", "-ac", "1",
                "-c:a", "libmp3lame", "-b:a", config.AUDIO_BITRATE, config.VOICE_FILE])

    config.CAPTIONS_FILE.write_text(build_ass(all_words, fmt, script.get("year", ""), cursor,
                                              script.get("title", "")),
                                    encoding="utf-8")
    result = {"format": fmt, "total": round(cursor, 3), "segments": timing,
              "voice": config.VOICE, "words": all_words}
    write_json(config.TIMING_FILE, result)
    log.info("Voiceover ready: %.1fs, %d caption words", cursor, len(all_words))
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--format", choices=list(config.FORMATS), default=None)
    args = ap.parse_args()
    generate(fmt=args.format)


if __name__ == "__main__":
    main()
