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
def xfade_join(clips: list[Path], durs: list[float], out: Path, tag: str) -> tuple[Path, float]:
    """Join clips with crossfades. Clip k (k>0) starts at sum(durs[:k]) - k*T.
    Large lists are joined in groups so memory stays flat."""
    T = config.CROSSFADE
    if len(clips) == 1:
        return clips[0], durs[0]
    if len(clips) > config.XFADE_GROUP:
        parts, pdurs = [], []
        for g in range(0, len(clips), config.XFADE_GROUP):
            p, d = xfade_join(clips[g:g + config.XFADE_GROUP], durs[g:g + config.XFADE_GROUP],
                              config.CLIPS_DIR / f"{tag}_g{g:03d}.mp4", f"{tag}_g{g:03d}")
            parts.append(p)
            pdurs.append(d)
        return xfade_join(parts, pdurs, out, tag + "_top")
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


def make_thumbnail(script: dict, manifest: dict, fmt: str, out: Path) -> Path:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

    size = config.THUMB_SHORT_SIZE if fmt == "short" else config.THUMB_LONG_SIZE
    W, H = size
    assets = manifest.get("assets", {})
    order = [a for seg in manifest.get("segments", []) for a in seg["assets"]]
    src = None
    for a in order:  # first still from the opening segments
        if assets.get(a, {}).get("kind") == "image":
            src = config.ROOT / assets[a]["file"]
            break
    if src is None and order:  # grab a frame from the first clip
        src = config.CLIPS_DIR / "thumb_frame.jpg"
        run_ffmpeg(["-ss", "1", "-i", config.ROOT / assets[order[0]]["file"], "-frames:v", "1", src])
    base = Image.open(src).convert("RGB") if src and Path(src).exists() else Image.new("RGB", size, (70, 55, 40))
    base = ImageOps.fit(base, size, Image.LANCZOS, centering=(0.5, 0.4))
    # warm vintage grade + punchy contrast
    toned = ImageOps.colorize(ImageOps.grayscale(base), black=(18, 12, 6), white=(255, 238, 205))
    base = Image.blend(base, toned, 0.55)
    base = ImageEnhance.Contrast(base).enhance(1.25)
    # bottom gradient + vignette for legible text
    shade = Image.new("L", size, 0)
    sd = ImageDraw.Draw(shade)
    for y in range(H):
        t = max(0.0, (y / H - 0.35) / 0.65)
        sd.line([(0, y), (W, y)], fill=int(215 * t ** 1.3))
    vign = Image.new("L", size, 0)
    ImageDraw.Draw(vign).ellipse([-W * 0.25, -H * 0.25, W * 1.25, H * 1.25], fill=255)
    vign = vign.filter(ImageFilter.GaussianBlur(min(W, H) // 6))
    dark = Image.new("RGB", size, (0, 0, 0))
    base = Image.composite(dark, base, shade)
    base = Image.composite(base, dark, vign)

    d = ImageDraw.Draw(base)
    margin = int(W * 0.05)
    # year badge
    year = script.get("year") or ""
    if year:
        yf = _font(int(H * (0.11 if fmt == "short" else 0.2)))
        bx = d.textbbox((0, 0), year, font=yf)
        bw, bh = bx[2] - bx[0], bx[3] - bx[1]
        pad = int(bh * 0.28)
        x0 = (W - bw) // 2 - pad if fmt == "short" else margin
        y0 = int(H * 0.08) if fmt == "short" else margin
        d.rounded_rectangle([x0 + 8, y0 + 8, x0 + bw + 2 * pad + 8, y0 + bh + 2 * pad + 8],
                            radius=pad, fill=(0, 0, 0))
        d.rounded_rectangle([x0, y0, x0 + bw + 2 * pad, y0 + bh + 2 * pad], radius=pad,
                            fill=config.THUMB_BADGE_RGB)
        d.text((x0 + pad - bx[0], y0 + pad - bx[1]), year, font=yf, fill=(20, 16, 12))
    # hook text
    text = (script.get("thumbnail_text") or script.get("hook") or "").upper()
    max_w = int(W * (0.88 if fmt == "short" else 0.72))
    fs = int(H * (0.075 if fmt == "short" else 0.15))
    while True:
        font = _font(fs)
        lines = _wrap(d, text, font, max_w)
        if len(lines) <= 3 or fs < 30:
            break
        fs = int(fs * 0.9)
    line_h = int(fs * 1.08)
    y = H - margin - line_h * len(lines) - (int(H * 0.12) if fmt == "short" else 0)
    for line in lines:
        lw = d.textlength(line, font=font)
        x = (W - lw) / 2 if fmt == "short" else margin
        d.text((x, y), line, font=font, fill=(255, 255, 255), stroke_width=max(3, fs // 14),
               stroke_fill=(0, 0, 0))
        y += line_h
    out.parent.mkdir(parents=True, exist_ok=True)
    quality = 92
    while True:
        base.save(out, "JPEG", quality=quality, optimize=True)
        if out.stat().st_size <= config.THUMB_MAX_BYTES or quality <= 50:
            break
        quality -= 8
    log.info("Thumbnail written: %s", out)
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
    T = config.CROSSFADE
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

    joined, joined_dur = xfade_join(shot_paths, shot_durs, config.CLIPS_DIR / "joined.mp4", "join")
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
