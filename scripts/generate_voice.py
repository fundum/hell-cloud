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
from scripts import formats  # noqa: E402
from scripts.utils import get_logger, read_json, run_ffmpeg, write_json  # noqa: E402

log = get_logger("voice")
TICKS = 10_000_000  # edge-tts offsets are in 100 ns units


# ---------------------------------------------------------------------------
# edge-tts
# ---------------------------------------------------------------------------
async def _synth(text: str, voice: str, out_mp3: Path, rate: str | None = None) -> list[dict]:
    import edge_tts

    kwargs = dict(rate=rate or config.VOICE_RATE, pitch=config.VOICE_PITCH, volume=config.VOICE_VOLUME)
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


def synthesize(text: str, out_mp3: Path, rate: str | None = None, narrator: str = "") -> list[dict]:
    last: Exception | None = None
    first = config.VOICE if os.getenv("TTS_VOICE") else (narrator or config.VOICE)   # TTS_VOICE always wins
    for voice in dict.fromkeys((first, config.VOICE, config.VOICE_FALLBACK)):
        for attempt in range(1, 4):
            try:
                words = asyncio.run(_synth(text, voice, out_mp3, rate))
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
    """Replace edge-tts word texts with the original tokens (keeps punctuation) and put back
    words it sends no timing for: numbers, so every spoken year would miss its caption."""
    tokens = text.split()
    ptr, end, unmatched = 0, 0.1, False
    out: list[dict] = []
    for w in words:
        nw = _norm(w["text"])
        for j in range(ptr, min(ptr + 6, len(tokens))):
            nt = _norm(tokens[j])
            if nt and (nt == nw or nt.startswith(nw) or nw.startswith(nt)):
                lost = [t for t in tokens[ptr:j] if _norm(t)]
                if lost and not unmatched and w["start"] - end > 0.12 * len(lost):
                    d = (w["start"] - end) / len(lost)
                    out += [{"text": t, "start": end + k * d, "end": end + (k + 1) * d} for k, t in enumerate(lost)]
                # glue punctuation-only tokens (e.g. dashes) skipped in between
                w["text"] = tokens[j]
                ptr = j + 1
                while ptr < len(tokens) and not _norm(tokens[ptr]):
                    w["text"] += " " + tokens[ptr]
                    ptr += 1
                unmatched = False
                break
        else:
            unmatched = True
        out.append(w)
        end = w["end"]
    lost = [t for t in tokens[ptr:] if _norm(t)]
    if out and lost and not unmatched and len(lost) <= 3:      # a sentence that ends in a year
        out += [{"text": t, "start": end + k * 0.45, "end": end + (k + 1) * 0.45} for k, t in enumerate(lost)]
    return out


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


def _look(spec: dict) -> dict:
    """Fonts and colours of this video (scripts/formats.py)."""
    return spec.get("look") or formats.LOOKS["classic"]


def _header_text(hook: str, look: dict) -> str:
    """'SHE WOKE LONDON WITH *PEAS*' -> header text with the starred word in the look's accent."""
    t = _ass_escape(hook.upper())
    if "*" not in t:  # no marked word: emphasise the last one
        parts = t.rsplit(" ", 1)
        t = f"{parts[0]} *{parts[1]}*" if len(parts) == 2 else t
    return re.sub(r"\*([^*]+)\*", lambda m: f"{{\\c{look['emphasis']}}}{m.group(1)}"
                  f"{{\\c{look['text']}}}", t, count=1).replace("*", "")


def header_events(hook: str, spec: dict, end: float) -> tuple[list[str], int]:
    """One solid full-width box with the wrapped hook centred on it, sitting just above the
    footage band (like popular archival Shorts), in the video's own look."""
    from PIL import ImageFont

    look = _look(spec)
    W, H = spec["width"], spec["height"]
    fs, pad, margin = spec["title_font_size"], spec["title_box_pad"], spec["title_margin_lr"]
    font_file = config.ASSETS_DIR / "fonts" / look["header_file"]
    try:
        font = ImageFont.truetype(str(font_file), fs)
        width = lambda t: font.getlength(t)
    except OSError:
        width = lambda t: len(t) * fs * 0.62
    plain = hook.upper().replace("*", "")
    max_w = W - 2 * margin - 2 * pad
    lines, cur = [], ""
    for word in hook.upper().split():
        trial = f"{cur} {word}".strip()
        if width(trial.replace("*", "")) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    line_h = int(fs * 1.18)
    box_h = len(lines) * line_h + 2 * pad
    band_top = int(H * spec.get("header_bottom", 0.225))
    y0 = max(spec["title_margin_v"], band_top - box_h)
    x0, x1, y1 = margin, W - margin, y0 + box_h
    text = r"\N".join(_header_text(l, look) if "*" in l else _ass_escape(l) for l in lines)
    if "*" not in hook and plain:  # no marked word: emphasise the last word of the hook
        text = r"\N".join(_ass_escape(l) for l in lines[:-1] + [""])
        last = lines[-1].rsplit(" ", 1)
        tail = (f"{_ass_escape(last[0])} " if len(last) == 2 else "") + \
            f"{{\\c{look['emphasis']}}}{_ass_escape(last[-1])}{{\\c{look['text']}}}"
        text = (text + tail) if len(lines) > 1 else tail
    t0, t1 = _ass_time(0.0), _ass_time(end)
    box = (f"Dialogue: 1,{t0},{t1},HeaderBox,,0,0,0,,{{\\an7\\pos(0,0)\\p1\\fad(300,0)}}"
           f"m {x0} {y0} l {x1} {y0} l {x1} {y1} l {x0} {y1}{{\\p0}}")
    words = (f"Dialogue: 2,{t0},{t1},Title,,0,0,0,,{{\\an5\\pos({W // 2},"
             f"{y0 + box_h // 2 + int(fs * look.get('header_dy', 0))})\\fad(300,0)}}"
             f"{text}")
    return [box, words], y1


def _wrap(text: str, font_file: Path, size: int, max_w: int) -> list[str]:
    from PIL import ImageFont

    try:
        font = ImageFont.truetype(str(font_file), size)
        width = lambda t: font.getlength(t)
    except OSError:
        width = lambda t: len(t) * size * 0.6
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if width(trial) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def closing_events(thought: dict, spec: dict, start: float, end: float, header_bottom: int = 0) -> list[str]:
    """The closing question/idea/quote as a centred card over the end of the video."""
    W, H = spec["width"], spec["height"]
    text = thought.get("text", "").strip()
    if not text or end - start < 2:
        return []
    if thought.get("type") == "quote":
        text = f"\u201c{text.strip(chr(34))}\u201d"
    look = _look(spec)
    labels = {"question": ["QUESTION FOR YOU", "WHAT ABOUT YOU?", "TELL US BELOW", "BE HONEST..."],
              "quote": ["WORDS FROM THE PAST", "THEY SAID IT BEST"]}.get(
        thought.get("type"), ["SOMETHING TO THINK ABOUT", "BEFORE YOU GO", "HOLD ON TO THIS"])
    label = formats._pick(labels, text)
    vertical = H > W
    fs = int(H * (0.038 if vertical else 0.06) * look["header_size"])
    lines = _wrap(text, config.ASSETS_DIR / "fonts" / look["header_file"], fs,
                  int(W * (0.84 if vertical else 0.7)))
    body = r"\N".join(_ass_escape(l) for l in lines)
    if thought.get("by"):
        body += r"\N{\fs" + str(int(fs * 0.6)) + r"}- " + _ass_escape(thought["by"])
    line_h = int(fs * 1.25)
    block = (len(lines) + (1 if thought.get("by") else 0)) * line_h
    pad = int(H * 0.05)
    # Shorts: sit in the upper-middle, clear of the end line and the captions below
    top = max(int(H * 0.41), header_bottom + int(H * 0.19)) if vertical else (H - block) // 2
    bottom = top + block + (int(H * 0.02) if vertical else pad)   # Shorts: stop above the captions
    t0, t1 = _ass_time(start), _ass_time(end)
    return [
        # dim the footage so the words read clearly
        f"Dialogue: 3,{t0},{t1},HeaderBox,,0,0,0,,{{\\an7\\pos(0,0)\\p1\\1c&H000000&\\1a&H50&\\fad(700,500)}}"
        f"m 0 {top - 2 * pad} l {W} {top - 2 * pad} l {W} {bottom} l 0 {bottom}{{\\p0}}",
        f"Dialogue: 4,{t0},{t1},Closing,,0,0,0,,{{\\an8\\pos({W // 2},{top - int(pad * 1.4)})\\fs{int(fs * 0.55)}"
        f"\\c{formats._c(look['accent'])}\\fad(700,500)}}{label}",
        f"Dialogue: 4,{t0},{t1},Closing,,0,0,0,,{{\\an8\\pos({W // 2},{top})\\fs{fs}\\fad(700,500)}}{body}",
    ]


def end_line_events(spec: dict, total: float, header_bottom: int, text: str = "") -> list[str]:
    """Shorts: the end line (full video / subscribe) just under the header box for the last seconds."""
    W, H = spec["width"], spec["height"]
    start = max(0.0, total - config.SHORT_END_LINE_SECONDS)
    y = header_bottom + int(H * 0.018)
    return [f"Dialogue: 4,{_ass_time(start)},{_ass_time(total + config.OUTRO_PAD)},EndLine,,0,0,0,,"
            f"{{\\an8\\pos({W // 2},{y + i * int(H * 0.046)})\\fad(300,0)}}{_ass_escape(line)}"
            for i, line in enumerate((text or config.SHORT_END_LINE).split("\n"))]


def subscribe_events(spec: dict, words: list[dict], total: float) -> list[str]:
    """Long videos: a red 'SUBSCRIBE' badge top-right whenever the narration says subscribe."""
    if not config.SUBSCRIBE_BADGE:
        return []
    W, H = spec["width"], spec["height"]
    out, last = [], -99.0
    for w in words:
        if _norm(w["text"]).startswith("subscrib") and w["start"] - last > 10:
            last = w["start"]
            t0 = max(0.0, w["start"] - 0.6)
            t1 = min(total + config.OUTRO_PAD, t0 + config.SUBSCRIBE_BADGE_SECONDS)
            out.append(f"Dialogue: 5,{_ass_time(t0)},{_ass_time(t1)},Subscribe,,0,0,0,,"
                       f"{{\\an9\\pos({W - int(W * 0.03)},{int(H * 0.05)})\\fad(300,400)}}"
                       f"{_ass_escape(config.SUBSCRIBE_BADGE)}")
    return out


def chapter_events(spec: dict, year: str, chapters: list[tuple[float, str]]) -> list[str]:
    """Long videos: each chapter's title as it starts, either a small badge top-left
    ('1956 | THE WORLD BEFORE') or, in some looks, a large title card over the film."""
    W, H = spec["width"], spec["height"]
    look, out = _look(spec), []
    accent = formats._c(look["accent"])
    if look["chapter"] == "card":
        fs = int(H * 0.085)
        for n, (start, name) in enumerate(chapters, 1):
            t0, t1 = _ass_time(start + 0.2), _ass_time(start + 0.2 + config.CHAPTER_BADGE_SECONDS - 1.2)
            rows = _wrap(name, config.ASSETS_DIR / "fonts" / look["header_file"], fs, int(W * 0.72))
            top = int(H * 0.44) - len(rows) * int(fs * 0.6)
            out += [f"Dialogue: 3,{t0},{t1},HeaderBox,,0,0,0,,{{\\an7\\pos(0,0)\\p1\\1c&H000000&\\1a&H78&\\fad(600,700)}}"
                    f"m 0 0 l {W} 0 l {W} {H} l 0 {H}{{\\p0}}",
                    f"Dialogue: 5,{t0},{t1},Closing,,0,0,0,,{{\\an8\\pos({W // 2},{top - int(fs * 0.85)})\\fs{int(fs * 0.42)}"
                    f"\\c{accent}\\fsp6\\fad(600,700)}}{_ass_escape(year) if n == 1 and year else 'PART ' + str(n)}",
                    f"Dialogue: 5,{t0},{t1},Closing,,0,0,0,,{{\\an8\\pos({W // 2},{top})\\fs{fs}\\fad(600,700)}}"
                    + r"\N".join(_ass_escape(r) for r in rows)]
        return out
    for start, name in chapters:
        t0, t1 = start + 0.4, start + 0.4 + config.CHAPTER_BADGE_SECONDS
        clock = re.match(r"\s*(\d{1,2}[:.]\d\d|noon|dawn|midnight)", name, re.I)     # '5:30 AM: ...' needs no year
        yr = f"{{\\c{accent}}}{_ass_escape(year)}{{\\c&HFFFFFF&}}  |  " if year and not clock else ""
        out.append(f"Dialogue: 5,{_ass_time(t0)},{_ass_time(t1)},Badge,,0,0,0,,"
                   f"{{\\an7\\pos({int(W * 0.035)},{int(H * 0.05)})\\fad(500,600)}}"
                   f"{yr}{_ass_escape(name.upper())}")
    return out


def build_ass(words: list[dict], fmt: str, year: str, total: float, title: str = "",
              hook: str = "", closing: dict | None = None, closing_start: float | None = None,
              chapters: list[tuple[float, str]] | None = None, style: dict | None = None) -> str:
    spec = formats.spec(fmt, style)
    look = _look(spec)
    head_font = look["header_font"]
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
Style: Caption,{spec.get('caption_font', config.CAPTION_FONT)},{fs},{config.CAPTION_PRIMARY},{config.CAPTION_HIGHLIGHT},{config.CAPTION_OUTLINE},{config.CAPTION_SHADOW},0,0,0,0,100,100,1,0,1,{ol},3,2,{ml},{mr},{spec['caption_margin_v']},1
Style: Title,{head_font},{spec['title_font_size']},{look['text']},{look['text']},{look['box']},&H00000000,0,0,0,0,100,100,0.5,0,1,0,0,8,{spec['title_margin_lr']},{spec['title_margin_lr']},{spec['title_margin_v']},1
Style: HeaderBox,{config.HEADER_FONT},10,{look['box']},{look['box']},{look['box']},&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
Style: Closing,{head_font},{int(H * 0.06)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0.5,0,1,3,0,8,0,0,0,1
Style: Badge,{config.HEADER_FONT},{int(H * 0.03)},&H00FFFFFF,&H00FFFFFF,&H00201C1A,&H00000000,0,0,0,0,100,100,1.5,0,3,{int(H * 0.012)},0,7,0,0,0,1
Style: Subscribe,{config.HEADER_FONT},{int(H * 0.034)},&H00FFFFFF,&H00FFFFFF,&H001E1EC8,&H00000000,0,0,0,0,100,100,1,0,3,{int(H * 0.012)},0,9,0,0,0,1
Style: EndLine,{config.HEADER_FONT},{int(H * 0.03)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,1,0,3,{int(H * 0.008)},0,8,0,0,0,1
Style: Year,{config.CAPTION_FONT},{yfs},{config.YEAR_BADGE_TEXT},{config.YEAR_BADGE_TEXT},{formats._c(look['accent'])},&H64000000,-1,0,0,0,100,100,4,0,3,{max(10, yfs // 7)},0,8,40,40,{spec['year_margin_v']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: list[str] = []
    header_bottom = 0
    show_title = bool(title) and spec.get("title_on_screen")
    if show_title:  # hook header pinned at the top for the whole video
        events, header_bottom = header_events(hook or title, spec, total + config.OUTRO_PAD)
        lines += events
    if year and not show_title:
        end = min(config.YEAR_BADGE_SECONDS, max(1.5, total))
        lines.append(f"Dialogue: 1,{_ass_time(0.15)},{_ass_time(end)},Year,,0,0,0,,"
                     f"{{\\fad(250,400)}}{_ass_escape(year)}")
    if show_title and config.SHORT_END_LINE:
        lines += end_line_events(spec, total, header_bottom, formats.end_line(title))
    if fmt == "long":
        lines += subscribe_events(spec, words, total)
        lines += chapter_events(spec, year, chapters or [])
    if closing and closing_start is not None:
        lines += closing_events(closing, spec, closing_start, total + config.OUTRO_PAD, header_bottom)
    chunks = chunk_words(words, spec["caption_max_words"], spec["caption_max_chars"])
    for ci, chunk in enumerate(chunks):
        start = chunk[0]["start"]
        nxt_start = chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else None
        end = chunk[-1]["end"] + 0.25
        if nxt_start is not None and nxt_start - chunk[-1]["end"] < 0.6:
            end = nxt_start  # no flicker between consecutive captions
        if nxt_start is not None:
            end = min(end, nxt_start)
        texts = [_ass_escape(w["text"].upper() if spec.get("caption_upper") else w["text"])
                 for w in chunk]
        if spec["caption_highlight"]:
            color = formats._c(look["colors"][ci % len(look["colors"])])  # rotate per caption
            pop = spec.get("caption_pop", 100)
            for k, w in enumerate(chunk):
                ws = start if k == 0 else w["start"]
                we = chunk[k + 1]["start"] if k + 1 < len(chunk) else end
                if we - ws < 0.02:
                    continue
                parts = [f"{{\\c{color}\\fscx{pop}\\fscy{pop}}}{t}"
                         f"{{\\c{config.CAPTION_PRIMARY}\\fscx100\\fscy100}}"
                         if j == k else t for j, t in enumerate(texts)]
                lines.append(f"Dialogue: 6,{_ass_time(ws)},{_ass_time(we)},Caption,,0,0,0,,{' '.join(parts)}")
        else:
            lines.append(f"Dialogue: 6,{_ass_time(start)},{_ass_time(end)},Caption,,0,0,0,,{' '.join(texts)}")
    return header + "\n".join(lines) + "\n"


def _closing_start(closing: dict, last_text: str, words: list[dict], last_seg: dict,
                   strict: bool = False) -> float | None:
    """When the closing thought starts being spoken (its first words in the last segment);
    falls back to the last segment's start (or None when strict: Shorts only show the card
    if the line is really spoken)."""
    first = [_norm(t) for t in closing.get("text", "").split()[:3]]
    first = [t for t in first if t]
    seg_words = [w for w in words if w["start"] >= last_seg["start"] - 0.01]
    toks = [_norm(w["text"]) for w in seg_words]
    n = len(first)
    if n:
        for i in range(len(toks) - n + 1):
            if toks[i:i + n] == first:
                return max(last_seg["start"], seg_words[i]["start"] - 0.2)
    return None if strict else last_seg["start"]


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
    style = script.get("style") or {}

    all_words: list[dict] = []
    timing: list[dict] = []
    wavs: list[Path] = []
    cursor = 0.0
    for i, seg in enumerate(segments):
        raw = seg_dir / f"seg{i:02d}.mp3"
        wav = seg_dir / f"seg{i:02d}.wav"
        words = attach_punctuation(synthesize(seg["text"], raw, config.VOICE_RATE_BY_FORMAT.get(fmt),
                                              style.get("voice", "")), seg["text"])
        lead = max(0.0, words[0]["start"] - 0.08) if words else 0.0
        gap = config.SEGMENT_GAP_BY_FORMAT.get(fmt, config.SEGMENT_GAP) if i < len(segments) - 1 else 0.0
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

    closing = script.get("closing_thought") or {}
    closing_start = (_closing_start(closing, segments[-1]["text"], all_words, timing[-1],
                                    strict=fmt == "short") if closing else None)
    config.CAPTIONS_FILE.write_text(build_ass(all_words, fmt, script.get("year", ""), cursor,
                                              script.get("title", ""), script.get("screen_hook", ""),
                                              closing, closing_start,
                                              [(timing[i]["start"], g["chapter"]) for i, g in enumerate(segments)
                                               if i > 0 and g.get("chapter")], style),
                                    encoding="utf-8")
    result = {"format": fmt, "total": round(cursor, 3), "segments": timing,
              "voice": style.get("voice") or config.VOICE, "words": all_words}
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
