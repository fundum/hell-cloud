"""Assemble output/final.mp4 and output/thumbnail.jpg with FFmpeg + Pillow.

- Stills: subtle Ken Burns zoom/pan (rendered from a 2x canvas to avoid jitter).
- Archival clips: cover-cropped, or fitted over a blurred copy when aspect ratios differ.
- Smooth crossfades, light vintage grain + vignette, burned-in .ass captions.
- Narration (already silence-trimmed + loudnorm'd) mixed with optional ambient at -24 dB.
"""
from __future__ import annotations

import argparse
import random
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.fetch_archive import segment_slots  # noqa: E402
from scripts.utils import (  # noqa: E402
    ffprobe_bin, find_font, get_logger, probe_duration, read_json, run_ffmpeg,
)

log = get_logger("render")

MOTIONS = {
    "short": ["in", "pan_lr", "out", "pan_rl", "in", "pan_up", "out", "pan_down"],
    "long": ["in", "pan_lr", "out", "pan_rl", "in", "pan_down", "out", "pan_up"],
}


# ---------------------------------------------------------------------------
# Stills
# ---------------------------------------------------------------------------
def prepare_canvas(src: Path, dest: Path, W: int, H: int, overscan: float) -> Path:
    """Fit an archival photo onto an exact-aspect canvas (supersampled)."""
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    if dest.exists():
        return dest
    ss = config.STILL_SUPERSAMPLE
    CW, CH = W * ss, H * ss
    with Image.open(src) as im:
        im = im.convert("RGB")
        ar, tar = im.width / im.height, W / H
        if max(ar / tar, tar / ar) <= 1.25:
            canvas = ImageOps.fit(im, (CW, CH), Image.LANCZOS, centering=(0.5, 0.42))
        else:
            bg = ImageOps.fit(im, (max(1, CW // 8), max(1, CH // 8)), Image.BILINEAR)
            bg = bg.filter(ImageFilter.GaussianBlur(6)).resize((CW, CH), Image.BICUBIC)
            canvas = ImageEnhance.Brightness(bg).enhance(0.5)
            scale = min(CW * overscan / im.width, CH * overscan / im.height)
            fg = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS)
            if fg.width > CW or fg.height > CH:  # overscan: crop the centre
                left, top = max(0, (fg.width - CW) // 2), max(0, (fg.height - CH) // 2)
                fg = fg.crop((left, top, left + min(CW, fg.width), top + min(CH, fg.height)))
            canvas.paste(fg, ((CW - fg.width) // 2, (CH - fg.height) // 2))
        canvas.save(dest, "JPEG", quality=93)
    return dest


def zoompan_filter(motion: str, frames: int, W: int, H: int) -> str:
    z, n = config.KEN_BURNS_ZOOM, max(1, frames - 1)
    p = f"(on/{n})"
    ease = f"(0.5-0.5*cos(PI*{p}))"  # ease-in-out for a gentle, filmic move
    cx, cy = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    if motion == "in":
        zz, x, y = f"1+{z}*{ease}", cx, cy
    elif motion == "out":
        zz, x, y = f"1+{z}*(1-{ease})", cx, cy
    elif motion == "pan_lr":
        zz, x, y = f"{1 + z}", f"(iw-iw/zoom)*{ease}", cy
    elif motion == "pan_rl":
        zz, x, y = f"{1 + z}", f"(iw-iw/zoom)*(1-{ease})", cy
    elif motion == "pan_up":
        zz, x, y = f"{1 + z}", cx, f"(ih-ih/zoom)*(1-{ease})"
    else:  # pan_down
        zz, x, y = f"{1 + z}", cx, f"(ih-ih/zoom)*{ease}"
    return f"zoompan=z='{zz}':x='{x}':y='{y}':d={frames}:s={W}x{H}:fps={config.FPS}"


def render_still(canvas: Path, out: Path, dur: float, motion: str, W: int, H: int) -> None:
    frames = max(2, round(dur * config.FPS))
    vf = f"{zoompan_filter(motion, frames, W, H)},setsar=1,format=yuv420p"
    run_ffmpeg(["-i", canvas, "-vf", vf, "-frames:v", frames, "-r", config.FPS,
                "-c:v", "libx264", "-preset", config.CLIP_PRESET, "-crf", config.CLIP_CRF, out])


# ---------------------------------------------------------------------------
# Video clips
# ---------------------------------------------------------------------------
def probe_size(path: Path) -> tuple[int, int]:
    proc = subprocess.run(
        [ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0:s=x", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    try:
        w, h = proc.stdout.strip().split("x")[:2]
        return int(w), int(h)
    except ValueError:
        return 0, 0


def render_video_clip(src: Path, out: Path, dur: float, W: int, H: int, overscan: float,
                      start: float = 0.0) -> None:
    w, h = probe_size(src)
    ar, tar = (w / h if h else W / H), W / H
    if max(ar / tar, tar / ar) <= 1.2:
        fc = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
              f"setsar=1,fps={config.FPS},format=yuv420p[v]")
    else:
        fw, fh = int(W * overscan) // 2 * 2, int(H * overscan) // 2 * 2
        fc = (f"[0:v]split=2[a][b];"
              f"[a]scale={W // 8}:{H // 8}:force_original_aspect_ratio=increase,crop={W // 8}:{H // 8},"
              f"boxblur=4:2,scale={W}:{H},eq=brightness=-0.12[bg];"
              f"[b]scale={fw}:{fh}:force_original_aspect_ratio=decrease,"
              f"crop='min(iw,{W})':'min(ih,{H})'[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={config.FPS},format=yuv420p[v]")
    run_ffmpeg(["-stream_loop", "-1", "-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}", "-filter_complex", fc,
                "-map", "[v]", "-an", "-r", config.FPS, "-c:v", "libx264",
                "-preset", config.CLIP_PRESET, "-crf", config.CLIP_CRF, out])


# ---------------------------------------------------------------------------
# Crossfade joining
# ---------------------------------------------------------------------------
def xfade_join(clips: list[Path], durs: list[float], out: Path, tag: str,
               T: float = config.CROSSFADE) -> tuple[Path, float]:
    """Join clips with crossfades. Clip k (k>0) starts at sum(durs[:k]) - k*T.
    Large lists are joined in groups so memory stays flat."""
    if len(clips) == 1:
        return clips[0], durs[0]
    if len(clips) > config.XFADE_GROUP:
        parts, pdurs = [], []
        for g in range(0, len(clips), config.XFADE_GROUP):
            p, d = xfade_join(clips[g:g + config.XFADE_GROUP], durs[g:g + config.XFADE_GROUP],
                              config.CLIPS_DIR / f"{tag}_g{g:03d}.mp4", f"{tag}_g{g:03d}", T)
            parts.append(p)
            pdurs.append(d)
        return xfade_join(parts, pdurs, out, tag + "_top", T)
    args: list = []
    for c in clips:
        args += ["-i", c]
    chains = [f"[{i}:v]settb=AVTB,fps={config.FPS},format=yuv420p,setpts=PTS-STARTPTS[v{i}]"
              for i in range(len(clips))]
    acc, prev = durs[0], "v0"
    for i in range(1, len(clips)):
        label = f"x{i}"
        chains.append(f"[{prev}][v{i}]xfade=transition=fade:duration={T}:offset={acc - T:.3f}[{label}]")
        acc += durs[i] - T
        prev = label
    run_ffmpeg(args + ["-filter_complex", ";".join(chains), "-map", f"[{prev}]", "-r", config.FPS,
                       "-c:v", "libx264", "-preset", config.CLIP_PRESET, "-crf", config.CLIP_CRF, out])
    return out, acc


# ---------------------------------------------------------------------------
# Final mix
# ---------------------------------------------------------------------------
def pick_ambient() -> Path | None:
    files = [p for p in config.AMBIENT_DIR.glob("*") if p.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a", ".flac")]
    return random.choice(files) if files else None


def final_mux(video: Path, total: float, out: Path, fmt: str = "short") -> None:
    rel_subs = config.CAPTIONS_FILE.relative_to(config.ROOT).as_posix()
    vf = f"[0:v]{config.VINTAGE_FILTER},subtitles='{rel_subs}'"
    fonts_dir = config.ASSETS_DIR / "fonts"
    if fonts_dir.is_dir() and any(fonts_dir.iterdir()):
        vf += f":fontsdir='{fonts_dir.relative_to(config.ROOT).as_posix()}'"
    vf += ",format=yuv420p[v]"
    args: list = ["-i", video, "-i", config.VOICE_FILE]
    ambient = pick_ambient()
    pad = max(0.0, total - probe_duration(config.VOICE_FILE))
    if ambient:
        args += ["-stream_loop", "-1", "-i", ambient]
        af = (f"[1:a]apad=pad_dur={pad + 0.5:.2f}[vo];"
              f"[2:a]aformat=channel_layouts=mono,volume={config.AMBIENT_VOLUME_DB}dB,"
              f"afade=t=in:d=1.5,afade=t=out:st={max(0, total - 1.8):.2f}:d=1.8[amb];"
              f"[vo][amb]amix=inputs=2:duration=first:normalize=0[a]")
        log.info("Ambient bed: %s", ambient.name)
    else:
        af = f"[1:a]apad=pad_dur={pad + 0.5:.2f}[a]"
    run_ffmpeg(args + [
        "-filter_complex", f"{vf};{af}", "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
        "-r", config.FPS, "-c:v", "libx264", "-preset", config.FINAL_PRESET, "-crf", config.FINAL_CRF,
        "-maxrate", config.FINAL_MAXRATE[fmt], "-bufsize", f"{int(config.FINAL_MAXRATE[fmt][:-1]) * 2}M",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", config.AUDIO_BITRATE, "-ar", "48000",
        "-movflags", "+faststart", out,
    ])


# ---------------------------------------------------------------------------
# Thumbnail
# ---------------------------------------------------------------------------
def _font(size: int):
    from PIL import ImageFont

    path = find_font(config.FONT_CANDIDATES_BOLD)
    if path:
        return ImageFont.truetype(path, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _thumb_candidates(manifest: dict, limit_assets: int = 6) -> list[Path]:
    """Stills and sampled film frames from the opening segments."""
    assets = manifest.get("assets", {})
    order = list(dict.fromkeys(a for seg in manifest.get("segments", []) for a in seg["assets"]))
    out: list[Path] = []
    for n, aid in enumerate(order[:limit_assets]):
        a = assets.get(aid, {})
        src = config.ROOT / a.get("file", "")
        if not src.exists():
            continue
        if a.get("kind") == "image":
            out.append(src)
            continue
        dur = probe_duration(src) or 8
        for k, frac in enumerate((0.2, 0.45, 0.7)):
            frame = config.CLIPS_DIR / f"thumbcand_{n}_{k}.jpg"
            try:
                run_ffmpeg(["-ss", f"{dur * frac:.2f}", "-i", src, "-frames:v", "1", "-q:v", "2", frame])
                out.append(frame)
            except RuntimeError:
                pass
    return out


def _thumb_score(path: Path) -> float:
    """Prefer clear, well-exposed frames with real structure (people, buildings, vehicles).
    Film grain and snow texture look 'sharp' to a naive edge detector, so edges are
    measured after smoothing and only in the centre, where the subject usually is."""
    from PIL import Image, ImageFilter, ImageStat

    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((320, 320))
        w, h = im.size
        centre = im.crop((int(w * 0.15), int(h * 0.15), int(w * 0.85), int(h * 0.85)))
        gray = centre.convert("L")
        smooth = gray.filter(ImageFilter.GaussianBlur(2))           # kills grain/noise
        structure = ImageStat.Stat(smooth.filter(ImageFilter.FIND_EDGES)).mean[0]
        stat = ImageStat.Stat(gray)
        contrast, bright = stat.stddev[0], stat.mean[0]
        r, g, b = (ImageStat.Stat(c).mean[0] for c in centre.split())
        colour = abs(r - g) + abs(g - b)
        # share of mid-tones: frames that are mostly black or blown-out white score low
        hist = gray.histogram()
        mid = sum(hist[40:216]) / max(1, sum(hist))
    exposure = 1.0 - min(1.0, abs(bright - 120) / 120)
    return (structure * 4 + contrast + colour * 0.5) * (0.3 + exposure) * (0.4 + mid)


def _rich_text(draw, xy, words: list[tuple[str, tuple]], font, stroke: int, shadow: int) -> None:
    """Draw a line of (word, colour) pairs with outline + drop shadow."""
    x, y = xy
    space = draw.textlength(" ", font=font)
    for word, colour in words:
        draw.text((x + shadow, y + shadow), word, font=font, fill=(0, 0, 0), stroke_width=stroke,
                  stroke_fill=(0, 0, 0))
        draw.text((x, y), word, font=font, fill=colour, stroke_width=stroke, stroke_fill=(0, 0, 0))
        x += draw.textlength(word, font=font) + space


def _layout_words(draw, text: str, font, max_w: int) -> list[list[tuple[str, bool]]]:
    """Wrap '*starred*' text into lines of (word, emphasised) pairs."""
    tokens = [(w.strip("*"), w.startswith("*") or w.endswith("*")) for w in text.split()]
    if tokens and not any(e for _, e in tokens):  # emphasise the last word by default
        tokens[-1] = (tokens[-1][0], True)
    lines, cur = [], []
    for tok in tokens:
        trial = " ".join(t for t, _ in cur + [tok])
        if cur and draw.textlength(trial, font=font) > max_w:
            lines.append(cur)
            cur = [tok]
        else:
            cur.append(tok)
    if cur:
        lines.append(cur)
    return lines


def make_thumbnail(script: dict, manifest: dict, fmt: str, out: Path) -> Path:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

    size = config.THUMB_SHORT_SIZE if fmt == "short" else config.THUMB_LONG_SIZE
    W, H = size
    config.CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    cands = _thumb_candidates(manifest)
    best = None
    if cands:
        from scripts.vision import pick_frame

        idx = pick_frame(cands, "thumbnail", script.get("title", ""), script.get("hook", ""))
        if idx is not None:
            best = cands[idx]
        else:  # fallback: local score; earlier clips (the hook) get a small bonus
            order = {c: i for i, c in enumerate(cands)}
            best = max(cands, key=lambda c: _thumb_score(c) * (1.25 - 0.25 * order[c] / max(1, len(cands))))
    base = Image.open(best).convert("RGB") if best else Image.new("RGB", size, (60, 48, 36))
    centering = (0.62, 0.4) if fmt == "long" else (0.5, 0.42)  # long: subject right of text
    base = ImageOps.fit(base, size, Image.LANCZOS, centering=centering)
    # punchy grade: auto-contrast, a little more colour, warm archival tint, sharpen
    base = ImageOps.autocontrast(base, cutoff=1)
    base = ImageEnhance.Contrast(base).enhance(1.18)
    base = ImageEnhance.Color(base).enhance(1.25)
    warm = ImageOps.colorize(ImageOps.grayscale(base), black=(10, 6, 2), white=(255, 236, 200))
    base = Image.blend(base, warm, 0.18)
    base = base.filter(ImageFilter.UnsharpMask(radius=2, percent=90, threshold=3))
    # vignette
    vign = Image.new("L", size, 0)
    ImageDraw.Draw(vign).ellipse([-W * 0.2, -H * 0.2, W * 1.2, H * 1.2], fill=255)
    vign = vign.filter(ImageFilter.GaussianBlur(min(W, H) // 5))
    base = Image.composite(base, Image.new("RGB", size, (0, 0, 0)), vign)

    d = ImageDraw.Draw(base)
    year = script.get("year") or ""
    text = (script.get("thumbnail_text") or script.get("screen_hook") or script.get("hook") or "").upper()
    white, yellow, magenta = (255, 255, 255), (255, 224, 0), (230, 20, 180)

    if fmt == "long":
        # dark fade on the left for the text column
        fade = Image.new("L", size, 0)
        fd = ImageDraw.Draw(fade)
        for x in range(W):
            t = max(0.0, 1 - x / (W * 0.68))
            fd.line([(x, 0), (x, H)], fill=int(235 * t ** 1.4))
        base = Image.composite(Image.new("RGB", size, (0, 0, 0)), base, fade)
        d = ImageDraw.Draw(base)
        margin, max_w = int(W * 0.05), int(W * 0.6)
        fs = int(H * 0.2)
        while True:
            font = _font(fs)
            lines = _layout_words(d, text, font, max_w)
            if len(lines) <= 3 or fs < 40:
                break
            fs = int(fs * 0.9)
        line_h = int(fs * 1.05)
        block = line_h * len(lines)
        y = max(int(H * 0.30), (H - block) // 2 + int(H * 0.08))
        if year:
            yf = _font(int(H * 0.13))
            bx = d.textbbox((0, 0), year, font=yf)
            pad = int((bx[3] - bx[1]) * 0.3)
            bw, bh = bx[2] - bx[0] + 2 * pad, bx[3] - bx[1] + 2 * pad
            by = y - bh - int(H * 0.04)
            d.rounded_rectangle([margin + 6, by + 6, margin + bw + 6, by + bh + 6], radius=pad, fill=(0, 0, 0))
            d.rounded_rectangle([margin, by, margin + bw, by + bh], radius=pad, fill=config.THUMB_BADGE_RGB)
            d.text((margin + pad - bx[0], by + pad - bx[1]), year, font=yf, fill=(15, 12, 8))
        for line in lines:
            _rich_text(d, (margin, y), [(w, yellow if e else white) for w, e in line], font,
                       stroke=max(4, fs // 12), shadow=max(4, fs // 14))
            y += line_h
    else:
        # Shorts: white header box (same look as the video) + year badge at the bottom
        margin, pad = int(W * 0.06), int(W * 0.035)
        fs = int(W * 0.105)
        while True:
            font = _font(fs)
            lines = _layout_words(d, text, font, W - 2 * margin - 2 * pad)
            if len(lines) <= 3 or fs < 40:
                break
            fs = int(fs * 0.9)
        line_h = int(fs * 1.15)
        y0 = int(H * 0.11)
        box_h = line_h * len(lines) + 2 * pad
        d.rectangle([margin + 10, y0 + 10, W - margin + 10, y0 + box_h + 10], fill=(0, 0, 0))
        d.rectangle([margin, y0, W - margin, y0 + box_h], fill=white)
        y = y0 + pad
        for line in lines:
            lw = d.textlength(" ".join(w for w, _ in line), font=font)
            x = (W - lw) / 2
            for w, e in line:
                d.text((x, y), w, font=font, fill=magenta if e else (16, 16, 16))
                x += d.textlength(w + " ", font=font)
            y += line_h
        if year:
            yf = _font(int(W * 0.16))
            bx = d.textbbox((0, 0), year, font=yf)
            pad2 = int((bx[3] - bx[1]) * 0.3)
            bw, bh = bx[2] - bx[0] + 2 * pad2, bx[3] - bx[1] + 2 * pad2
            x0, y1 = (W - bw) // 2, int(H * 0.80)
            d.rounded_rectangle([x0 + 8, y1 + 8, x0 + bw + 8, y1 + bh + 8], radius=pad2, fill=(0, 0, 0))
            d.rounded_rectangle([x0, y1, x0 + bw, y1 + bh], radius=pad2, fill=config.THUMB_BADGE_RGB)
            d.text((x0 + pad2 - bx[0], y1 + pad2 - bx[1]), year, font=yf, fill=(15, 12, 8))

    out.parent.mkdir(parents=True, exist_ok=True)
    quality = 92
    while True:
        base.save(out, "JPEG", quality=quality, optimize=True)
        if out.stat().st_size <= config.THUMB_MAX_BYTES or quality <= 50:
            break
        quality -= 8
    log.info("Thumbnail written: %s (from %s)", out, best.name if best else "plain background")
    return out


# ---------------------------------------------------------------------------
# Pipeline step
# ---------------------------------------------------------------------------
def render(fmt: str | None = None) -> Path:
    script = read_json(config.SCRIPT_FILE)
    timing = read_json(config.TIMING_FILE)
    manifest = read_json(config.MANIFEST_FILE)
    if not (script and timing and manifest):
        raise RuntimeError("Missing script/voice/media - run the earlier steps first.")
    fmt = fmt or timing.get("format") or script.get("format") or config.DEFAULT_FORMAT
    spec = config.FORMATS[fmt]
    W, H = spec["width"], spec["height"]
    config.CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    for old in config.CLIPS_DIR.glob("*.mp4"):
        old.unlink()

    slots = segment_slots(script)
    assets = manifest["assets"]
    T = spec.get("crossfade", config.CROSSFADE)
    motions = MOTIONS[fmt]
    shot_paths: list[Path] = []
    shot_durs: list[float] = []
    k = 0
    clip_cursor: dict[str, float] = {}   # next unused offset inside each film clip
    segs = manifest["segments"]
    for si, seg in enumerate(segs):
        ids = seg["assets"] or [next(iter(assets))]
        n = len(ids)
        slot = slots[si] if si < len(slots) else seg["slot"]
        for j, aid in enumerate(ids):
            a = assets[aid]
            screen = slot / n
            is_last = si == len(segs) - 1 and j == n - 1
            dur = screen + T  # overlap consumed by the next crossfade (or tail)
            out = config.CLIPS_DIR / f"shot_{k:03d}.mp4"
            src = config.ROOT / a["file"]
            if a["kind"] == "video":
                length = a.get("_len") or probe_duration(src)
                a["_len"] = length
                start = clip_cursor.get(aid, 0.0)
                if start + dur > length:
                    start = 0.0 if dur >= length else (start + dur) % max(0.1, length - dur)
                clip_cursor[aid] = start + dur
                render_video_clip(src, out, dur, W, H, spec["fg_overscan"], start)
            else:
                canvas = prepare_canvas(src, config.CLIPS_DIR / f"canvas_{fmt}_{aid}.jpg", W, H, spec["fg_overscan"])
                render_still(canvas, out, dur, motions[k % len(motions)], W, H)
            shot_paths.append(out)
            shot_durs.append(dur)
            log.info("Shot %d (%s, %.1fs)%s", k + 1, a["kind"], dur, " [last]" if is_last else "")
            k += 1

    joined, joined_dur = xfade_join(shot_paths, shot_durs, config.CLIPS_DIR / "joined.mp4", "join", T)
    total = min(joined_dur, timing["total"] + config.OUTRO_PAD)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    final_mux(joined, total, config.FINAL_VIDEO, fmt)
    make_thumbnail(script, manifest, fmt, config.THUMBNAIL_FILE)
    log.info("Rendered %s (%.1fs, %dx%d)", config.FINAL_VIDEO, total, W, H)
    return config.FINAL_VIDEO


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--format", choices=list(config.FORMATS), default=None)
    ap.add_argument("--thumbnail-only", action="store_true")
    args = ap.parse_args()
    if args.thumbnail_only:
        script, manifest = read_json(config.SCRIPT_FILE), read_json(config.MANIFEST_FILE)
        make_thumbnail(script, manifest, args.format or script.get("format", "short"), config.THUMBNAIL_FILE)
    else:
        render(args.format)


if __name__ == "__main__":
    main()
