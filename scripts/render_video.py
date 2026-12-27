"""Assemble output/final.mp4 and output/thumbnail.jpg with FFmpeg + Pillow.

- Stills: subtle Ken Burns zoom/pan (rendered from a 2x canvas to avoid jitter).
- Archival clips: cover-cropped, or fitted over a blurred copy when aspect ratios differ.
- Smooth crossfades, light vintage grain + vignette, burned-in .ass captions.
- Narration (already silence-trimmed + loudnorm'd) mixed with optional ambient at -24 dB.
"""
from __future__ import annotations

import argparse
import random
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts import formats  # noqa: E402
from scripts.fetch_archive import segment_slots  # noqa: E402
from scripts.utils import (  # noqa: E402
    check_streams, ffmpeg_bin, ffprobe_bin, find_font, get_logger, probe_duration, read_json, run_ffmpeg,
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


def picture_area(src: Path, start: float, dur: float, w: int, h: int) -> tuple[int, int, int, int]:
    """(width, height, x, y) of the real picture, without black bars baked into the file. The whole
    frame unless the bars are plain: on both sides, about equal, and leaving a large picture."""
    whole = (w, h, 0, 0)
    try:
        log_text = subprocess.run(
            [ffmpeg_bin(), "-hide_banner", "-nostats", "-ss", f"{start:.2f}", "-t", f"{min(dur, 6):.2f}", "-i", str(src),
             "-vf", "fps=3,cropdetect=limit=26:round=2:skip=0:reset=0", "-an", "-f", "null", "-"],
            capture_output=True, text=True, errors="replace", timeout=60).stderr
        cw, ch, x, y = map(int, re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", log_text)[-1])
    except (IndexError, ValueError, OSError, subprocess.SubprocessError):
        return whole
    left, right, top, bottom = x, w - cw - x, y, h - ch - y
    if cw * ch < 0.4 * w * h or min(left, right, top, bottom) < 0:
        return whole                                             # a dark scene, not bars
    trim_x = left + right >= 0.012 * w and abs(left - right) <= 0.04 * w
    trim_y = top + bottom >= 0.012 * h and abs(top - bottom) <= 0.04 * h
    soft = 2                                                     # bar edges are blurry: shave a little more
    if trim_x:
        cw, x = cw - 2 * soft, x + soft
    else:
        cw, x = w, 0
    if trim_y:
        ch, y = ch - 2 * soft, y + soft
    else:
        ch, y = h, 0
    return cw // 2 * 2, ch // 2 * 2, x, y


def render_video_clip(src: Path, out: Path, dur: float, W: int, H: int, overscan: float,
                      start: float = 0.0, backdrop: str = "blur") -> None:
    w, h = probe_size(src)
    trim = ""
    if w and h:
        area = picture_area(src, start, dur, w, h)
        if area != (w, h, 0, 0):
            (w, h), trim = area[:2], "crop={}:{}:{}:{},".format(*area)
    ar, tar = (w / h if h else W / H), W / H
    if max(ar / tar, tar / ar) <= 1.2:
        fc = (f"[0:v]{trim}scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
              f"setsar=1,fps={config.FPS},format=yuv420p[v]")
    else:
        if H > W and ar > 1:     # very wide films must not become a thin strip in a Short
            overscan = max(overscan, min(1.9, config.SHORT_FILM_HEIGHT * H * ar / W))
        fw, fh = int(W * overscan) // 2 * 2, int(H * overscan) // 2 * 2
        # behind the film: the same picture blurred, or a plain colour of the video's look
        bg = (f"boxblur=4:2,scale={W}:{H},eq=brightness=-0.12" if not backdrop.startswith("#") else
              f"scale={W}:{H},drawbox=c=0x{backdrop[1:]}:t=fill")
        fc = (f"[0:v]{trim}split=2[a][b];"
              f"[a]scale={W // 8}:{H // 8}:force_original_aspect_ratio=increase,crop={W // 8}:{H // 8},"
              f"{bg}[bg];"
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
               T: float = config.CROSSFADE, transitions: list[str] | None = None) -> tuple[Path, float]:
    """Join clips with crossfades. Clip k (k>0) starts at sum(durs[:k]) - k*T.
    Large lists are joined in groups so memory stays flat."""
    if len(clips) == 1:
        return clips[0], durs[0]
    if len(clips) > config.XFADE_GROUP:
        parts, pdurs = [], []
        for g in range(0, len(clips), config.XFADE_GROUP):
            p, d = xfade_join(clips[g:g + config.XFADE_GROUP], durs[g:g + config.XFADE_GROUP],
                              config.CLIPS_DIR / f"{tag}_g{g:03d}.mp4", f"{tag}_g{g:03d}", T, transitions)
            parts.append(p)
            pdurs.append(d)
        return xfade_join(parts, pdurs, out, tag + "_top", T, transitions)
    args: list = []
    for c in clips:
        args += ["-i", c]
    chains = [f"[{i}:v]settb=AVTB,fps={config.FPS},format=yuv420p,setpts=PTS-STARTPTS[v{i}]"
              for i in range(len(clips))]
    acc, prev = durs[0], "v0"
    for i in range(1, len(clips)):
        label = f"x{i}"
        kind = (transitions or ["fade"])[(i - 1) % len(transitions or ["fade"])]
        chains.append(f"[{prev}][v{i}]xfade=transition={kind}:duration={T}:offset={acc - T:.3f}[{label}]")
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
    script = read_json(config.SCRIPT_FILE) or {}
    style = script.get("style") or {}
    vf = f"[0:v]{formats.look(style)['grade']},subtitles='{rel_subs}'"
    fonts_dir = config.ASSETS_DIR / "fonts"
    if fonts_dir.is_dir() and any(fonts_dir.iterdir()):
        vf += f":fontsdir='{fonts_dir.relative_to(config.ROOT).as_posix()}'"
    vf += ",format=yuv420p[v]"
    args: list = ["-i", video, "-i", config.VOICE_FILE]
    ambient = pick_ambient()
    pad = max(0.0, total - probe_duration(config.VOICE_FILE))
    music = None
    if config.NARRATION_MUSIC:  # soft original score under the voice (scripts/music.py)
        try:
            from scripts.music import compose

            music = compose(total + 1, script.get("topic_key", "story") + fmt,
                            config.TEMP_DIR / "narration_music.m4a", style.get("mood", "warm"))
        except Exception as exc:
            log.warning("Music bed skipped: %s", exc)
    beds = []   # (input index, volume dB)
    if ambient:
        args += ["-stream_loop", "-1", "-i", ambient]
        beds.append((len(beds) + 2, config.AMBIENT_VOLUME_DB))
        log.info("Ambient bed: %s", ambient.name)
    if music:
        args += ["-i", music]
        beds.append((len(beds) + 2, config.NARRATION_MUSIC_DB))
    if beds:
        af = f"[1:a]apad=pad_dur={pad + 0.5:.2f}[vo];"
        for k, (idx, db) in enumerate(beds):
            af += (f"[{idx}:a]aformat=channel_layouts=mono,volume={db}dB,"
                   f"afade=t=in:d=1.5,afade=t=out:st={max(0, total - 1.8):.2f}:d=1.8[b{k}];")
        af += "[vo]" + "".join(f"[b{k}]" for k in range(len(beds)))
        af += f"amix=inputs={len(beds) + 1}:duration=first:normalize=0[a]"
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
        w, h = probe_size(src)
        area = picture_area(src, 0, dur, w, h) if w and h else (0, 0, 0, 0)    # no black bars in thumbnails
        crop = ["-vf", "crop={}:{}:{}:{}".format(*area)] if area != (w, h, 0, 0) else []
        for k, frac in enumerate((0.2, 0.45, 0.7)):
            frame = config.CLIPS_DIR / f"thumbcand_{n}_{k}.png"   # lossless: upscaled later
            try:
                run_ffmpeg(["-ss", f"{dur * frac:.2f}", "-i", src, *crop, "-frames:v", "1", frame])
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


def _fit_focus(img, size: tuple[int, int], focus, target: tuple[float, float], span: float):
    """Crop/scale `img` to `size` so the focus box centre lands at `target` (fractions) and
    the box spans about `span` of the output width (zooming in at most 2x). Returns the
    image and the focus box in output pixels (or None)."""
    from PIL import Image

    W, H = size
    w, h = img.size
    scale = max(W / w, H / h)                     # "cover"
    if focus:
        fw = (focus[2] - focus[0]) * w * scale
        if fw > 0:
            scale *= min(2.0, max(1.0, span * W / fw))
        cx = (focus[0] + focus[2]) / 2 * w * scale
        cy = (focus[1] + focus[3]) / 2 * h * scale
    else:
        cx, cy = w * scale / 2, h * scale * 0.42
    sw, sh = int(round(w * scale)), int(round(h * scale))
    left = int(min(max(cx - target[0] * W, 0), sw - W))
    top = int(min(max(cy - target[1] * H, 0), sh - H))
    out = img.resize((sw, sh), Image.LANCZOS).crop((left, top, left + W, top + H))
    box = None
    if focus:
        box = (focus[0] * sw - left, focus[1] * sh - top, focus[2] * sw - left, focus[3] * sh - top)
    return out, box


def _red_circle(d, box, W: int, H: int, width: int) -> tuple[float, float, float]:
    """Hand-drawn style red ring around `box` (black edge for contrast). Returns centre + radius."""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    r = max(x1 - x0, y1 - y0) / 2 * 1.25 + width
    r = min(r, min(W, H) * 0.42)
    for extra, colour in ((width // 2 + 3, (0, 0, 0)), (0, config.THUMB_RED_RGB)):
        d.ellipse([cx - r - extra / 2, cy - r - extra / 2, cx + r + extra / 2, cy + r + extra / 2],
                  outline=colour, width=width + extra)
    return cx, cy, r


def _arrow(d, start: tuple[float, float], end: tuple[float, float], width: int) -> None:
    """Thick red arrow from start to end (black outline)."""
    import math

    (x0, y0), (x1, y1) = start, end
    ang = math.atan2(y1 - y0, x1 - x0)
    head = width * 2.6
    bx, by = x1 - head * math.cos(ang), y1 - head * math.sin(ang)
    left = (bx + head * 0.75 * math.cos(ang + math.pi / 2), by + head * 0.75 * math.sin(ang + math.pi / 2))
    right = (bx + head * 0.75 * math.cos(ang - math.pi / 2), by + head * 0.75 * math.sin(ang - math.pi / 2))
    for extra, colour in ((6, (0, 0, 0)), (0, config.THUMB_RED_RGB)):
        d.line([(x0, y0), (bx, by)], fill=colour, width=width + extra)
        d.polygon([(x1 + extra * math.cos(ang), y1 + extra * math.sin(ang)), left, right], fill=colour,
                  outline=(0, 0, 0) if extra else None)


def _brand_tag(d, W: int, H: int, size: int) -> None:
    """Small 'BACK TO THE 1900s' tag in the top-right corner (the duration stamp sits bottom-right)."""
    font = _font(size)
    text = config.CHANNEL_NAME.upper()
    bx = d.textbbox((0, 0), text, font=font)
    pad = int(size * 0.45)
    w, h = bx[2] - bx[0] + 2 * pad, bx[3] - bx[1] + 2 * pad
    x1, y0 = W - int(W * 0.025), int(H * 0.04)
    d.rounded_rectangle([x1 - w, y0, x1, y0 + h], radius=pad, fill=(18, 14, 10), outline=config.THUMB_BADGE_RGB,
                        width=max(2, size // 9))
    d.text((x1 - w + pad - bx[0], y0 + pad - bx[1]), text, font=font, fill=config.THUMB_BADGE_RGB)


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
    style = script.get("thumbnail_style") if script.get("thumbnail_style") in config.THUMB_STYLES else "curiosity"
    focus = None
    if best and (config.THUMB_FOCUS_CIRCLE or style == "face"):
        from scripts.vision import find_focus

        focus = find_focus(best, script.get("title", ""), script.get("thumbnail_focus", ""),
                           face=style in ("face", "magazine"))
    if best:
        from scripts.enhance import hd_frame

        src = hd_frame(best, size)
    else:
        src = Image.new("RGB", size, (60, 48, 36))
    log.info("Thumbnail style: %s", style)
    if fmt == "long" and style == "editorial":
        return _save_thumb(_layout_editorial(src, focus, script, size), out, best, False)
    if fmt == "long" and style == "magazine":
        return _save_thumb(_layout_magazine(src, focus, script, size), out, best, False)
    if fmt == "short" and style == "editorial":
        return _save_thumb(_layout_editorial_v(src, focus, script, size), out, best, False)
    if fmt == "short" and style == "magazine":
        return _save_thumb(_layout_magazine_v(src, focus, script, size), out, best, False)
    if fmt == "long":  # subject on the right, text column on the left
        base, box = _fit_focus(src, size, focus, (0.70, 0.48) if style == "face" else (0.72, 0.52),
                               0.42 if style == "face" else 0.26)
    else:
        base, box = _fit_focus(src, size, focus, (0.5, 0.58), 0.6 if style == "face" else 0.5)
    if not config.THUMB_FOCUS_CIRCLE:
        box = None  # zoomed on the subject, but no red ring
    # punchy grade: auto-contrast, richer colour, warm archival tint, sharpen
    base = ImageOps.autocontrast(base, cutoff=1)
    base = ImageEnhance.Contrast(base).enhance(1.22)
    base = ImageEnhance.Color(base).enhance(1.35)
    warm = ImageOps.colorize(ImageOps.grayscale(base), black=(10, 6, 2), white=(255, 236, 200))
    base = Image.blend(base, warm, 0.16)
    base = ImageEnhance.Brightness(base).enhance(1.05)
    base = base.filter(ImageFilter.UnsharpMask(radius=2, percent=110, threshold=3))
    # vignette
    vign = Image.new("L", size, 0)
    ImageDraw.Draw(vign).ellipse([-W * 0.2, -H * 0.2, W * 1.2, H * 1.2], fill=255)
    vign = vign.filter(ImageFilter.GaussianBlur(min(W, H) // 5))
    base = Image.composite(base, Image.new("RGB", size, (0, 0, 0)), vign)

    d = ImageDraw.Draw(base)
    year = script.get("year") or ""
    text = (script.get("thumbnail_text") or script.get("screen_hook") or script.get("hook") or "").upper()
    # the video's own look: same font, box and colours as the header inside the video
    lk = formats.look(script.get("style"))
    classic = lk is formats.LOOKS["classic"]
    white, yellow = (255, 255, 255), (255, 224, 0) if classic else formats.rgb(lk["accent"])
    badge = config.THUMB_BADGE_RGB if classic else formats.rgb(lk["accent"])
    lettering = lambda size: _look_font(lk, size)

    if fmt == "long":
        # dark fade on the left for the text column
        fade = Image.new("L", size, 0)
        fd = ImageDraw.Draw(fade)
        for x in range(W):
            t = max(0.0, 1 - x / (W * 0.62))
            fd.line([(x, 0), (x, H)], fill=int(240 * t ** 1.3))
        base = Image.composite(Image.new("RGB", size, (0, 0, 0)), base, fade)
        d = ImageDraw.Draw(base)
        margin, max_w = int(W * 0.05), int(W * 0.5)
        fs = int(H * 0.2)
        while True:
            font = lettering(fs)
            lines = _layout_words(d, text, font, max_w)
            if len(lines) <= 3 or fs < 40:
                break
            fs = int(fs * 0.9)
        line_h = int(font.size * 1.05)
        block = line_h * len(lines)
        y = max(int(H * 0.30), (H - block) // 2 + int(H * 0.08))
        text_top = y
        if year:
            yf = _font(int(H * 0.13))
            bx = d.textbbox((0, 0), year, font=yf)
            pad = int((bx[3] - bx[1]) * 0.3)
            bw, bh = bx[2] - bx[0] + 2 * pad, bx[3] - bx[1] + 2 * pad
            by = y - bh - int(H * 0.04)
            d.rounded_rectangle([margin + 6, by + 6, margin + bw + 6, by + bh + 6], radius=pad, fill=(0, 0, 0))
            d.rounded_rectangle([margin, by, margin + bw, by + bh], radius=pad, fill=badge)
            d.text((margin + pad - bx[0], by + pad - bx[1]), year, font=yf, fill=(15, 12, 8))
        widest = 0
        for line in lines:
            _rich_text(d, (margin, y), [(w, yellow if e else white) for w, e in line], font,
                       stroke=max(4, fs // 12), shadow=max(4, fs // 14))
            widest = max(widest, d.textlength(" ".join(w for w, _ in line), font=font))
            y += line_h
        if box:
            ring = max(8, int(H * 0.018))
            cx, cy, r = _red_circle(d, box, W, H, ring)
            sx, sy = margin + widest + int(W * 0.025), text_top + block / 2
            import math
            dist = math.hypot(cx - sx, cy - sy)
            if style != "face" and dist - r > W * 0.08 and cx > sx:  # room for an arrow
                ex = cx - (cx - sx) / dist * (r + ring * 1.5)
                ey = cy - (cy - sy) / dist * (r + ring * 1.5)
                _arrow(d, (sx, sy), (ex, ey), max(8, int(H * 0.02)))
        _brand_tag(d, W, H, int(H * 0.04))
    else:
        if box:  # ring first, so the header box stays on top
            _red_circle(d, box, W, H, max(10, int(W * 0.018)))
        # Shorts: white header box (same look as the video) + year badge at the bottom
        margin, pad = int(W * 0.06), int(W * 0.035)
        fs = int(W * 0.105)
        while True:
            font = lettering(fs)
            lines = _layout_words(d, text, font, W - 2 * margin - 2 * pad)
            if len(lines) <= 3 or fs < 40:
                break
            fs = int(fs * 0.9)
        line_h = int(font.size * 1.15)
        cap = font.getbbox("H")                       # centre the capitals in their line
        lift = (line_h - (cap[3] - cap[1])) / 2 - cap[1]
        y0 = int(H * 0.11)
        box_h = line_h * len(lines) + 2 * pad
        d.rectangle([margin + 10, y0 + 10, W - margin + 10, y0 + box_h + 10], fill=(0, 0, 0))
        d.rectangle([margin, y0, W - margin, y0 + box_h], fill=formats.rgb(lk["box"]))
        y = y0 + pad
        for line in lines:
            lw = d.textlength(" ".join(w for w, _ in line), font=font)
            x = (W - lw) / 2
            for w, e in line:
                d.text((x, y + lift), w, font=font, fill=formats.rgb(lk["emphasis"] if e else lk["text"]))
                x += d.textlength(w + " ", font=font)
            y += line_h
        if year:
            yf = _font(int(W * 0.16))
            bx = d.textbbox((0, 0), year, font=yf)
            pad2 = int((bx[3] - bx[1]) * 0.3)
            bw, bh = bx[2] - bx[0] + 2 * pad2, bx[3] - bx[1] + 2 * pad2
            x0, y1 = (W - bw) // 2, int(H * 0.80)
            d.rounded_rectangle([x0 + 8, y1 + 8, x0 + bw + 8, y1 + bh + 8], radius=pad2, fill=(0, 0, 0))
            d.rounded_rectangle([x0, y1, x0 + bw, y1 + bh], radius=pad2, fill=badge)
            d.text((x0 + pad2 - bx[0], y1 + pad2 - bx[1]), year, font=yf, fill=(15, 12, 8))
        _brand_tag(d, W, H, int(W * 0.032))

    return _save_thumb(base, out, best, bool(box))


def _save_thumb(img, out: Path, best: Path | None, circled: bool) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    quality = 92
    while True:
        img.save(out, "JPEG", quality=quality, optimize=True)
        if out.stat().st_size <= config.THUMB_MAX_BYTES or quality <= 50:
            break
        quality -= 8
    log.info("Thumbnail written: %s (from %s%s)", out, best.name if best else "plain background",
             ", focus circled" if circled else "")
    return out


def _look_font(look: dict, size: int):
    """The header font of a video's look (scripts/formats.py)."""
    from PIL import ImageFont

    try:
        return ImageFont.truetype(str(config.ASSETS_DIR / "fonts" / look["header_file"]), int(size * look["header_size"]))
    except OSError:
        return _font(size)


def _serif(size: int):
    from PIL import ImageFont

    try:
        font = ImageFont.truetype(str(config.SERIF_FONT_FILE), size)
        try:
            font.set_variation_by_name("Black")
        except Exception:  # noqa: BLE001 - static font file
            pass
        return font
    except OSError:
        return _font(size)


def _paper(size: tuple[int, int], base=(246, 241, 232), edge=(228, 218, 200), seed: str = "x"):
    """Warm off-white paper: gentle gradient plus fine fibre noise."""
    from PIL import Image, ImageFilter

    paper = Image.new("RGB", size, base)
    grad = Image.linear_gradient("L").rotate(90).resize(size)
    paper = Image.composite(Image.new("RGB", size, edge), paper, grad.point(lambda v: v * 0.5))
    noise = Image.effect_noise(size, 22).convert("RGB")
    return Image.blend(paper, noise, 0.05).filter(ImageFilter.GaussianBlur(0.6))


def _layout_magazine(src, focus, script: dict, size: tuple[int, int]):
    """Magazine cover / pop-out: masthead at the top, the person cut out and breaking out of a
    coloured rounded box (head overlapping the masthead), hook words on the left."""
    from PIL import Image, ImageDraw, ImageEnhance, ImageOps

    from scripts.enhance import cutout

    W, H = size
    accent = config.MAGAZINE_ACCENTS.get(script.get("theme"), (170, 30, 32))
    canvas = _paper(size).convert("RGBA")
    d = ImageDraw.Draw(canvas)
    bx0, by0, bx1, by1 = int(W * 0.47), int(H * 0.36), int(W * 0.96), H + 40
    bcx = (bx0 + bx1) // 2
    d.rounded_rectangle([bx0 + 8, by0 + 10, bx1 + 8, by1], radius=int(H * 0.05), fill=(0, 0, 0, 60))
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=int(H * 0.05), fill=accent + (255,))
    # masthead (drawn before the subject so the head overlaps it)
    mast = script.get("thumbnail_masthead") or script.get("year") or ""
    if mast:
        fs = int(H * 0.30)
        while fs > 30:
            mf = _serif(fs)
            mb = d.textbbox((0, 0), mast, font=mf)
            if mb[2] - mb[0] <= (bx1 - bx0) * 1.02:
                break
            fs = int(fs * 0.92)
        d.text((bcx - (mb[2] - mb[0]) // 2 - mb[0], int(H * 0.02) - mb[1]), mast, font=mf,
               fill=tuple(max(0, int(c * 0.75)) for c in accent) + (255,))
    # subject: cut-out popping out of the box, or the photo clipped inside it
    work = src.copy()
    work.thumbnail((1600, 1600))
    cut = cutout(work)
    grade = lambda im: ImageEnhance.Color(ImageEnhance.Contrast(im).enhance(1.12)).enhance(1.15)
    if cut is not None:
        alpha = cut.split()[3]
        sb = alpha.getbbox()
        subj = cut.crop(sb)
        target_h = int(H * 0.92)
        if focus:  # scale from the face: face about 20% of the height, top of head near 10%
            fh = (focus[3] - focus[1]) * work.size[1]
            scale = (H * 0.20) / max(fh, 1)
            scale = min(scale, target_h * 1.25 / subj.size[1])
        else:
            scale = target_h / subj.size[1]
        subj = subj.resize((max(1, int(subj.size[0] * scale)), max(1, int(subj.size[1] * scale))), Image.LANCZOS)
        rgb = grade(subj.convert("RGB"))
        rgb.putalpha(subj.split()[3])
        sx = bcx - subj.size[0] // 2
        if focus:  # centre the face over the box
            fcx = ((focus[0] + focus[2]) / 2 * work.size[0] - sb[0]) * scale
            sx = int(bcx - fcx)
        sy = max(int(H * 0.08), H - subj.size[1])
        canvas.alpha_composite(rgb, (max(-subj.size[0] // 3, min(sx, W - subj.size[0] // 2)), sy))
    else:
        pw, ph = bx1 - bx0 - int(W * 0.04), H - by0 - int(H * 0.08)
        photo, _ = _fit_focus(src, (pw, ph), focus, (0.5, 0.42), 0.4)
        photo = grade(photo).convert("RGBA")
        mask = Image.new("L", photo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, pw, ph], radius=int(H * 0.035), fill=255)
        canvas.paste(photo, (bx0 + int(W * 0.02), by0 + int(H * 0.04)), mask)
    d = ImageDraw.Draw(canvas)
    # left column: year badge, hook words, brand
    margin, ink = int(W * 0.05), (24, 20, 16)
    year = script.get("year") or ""
    y = int(H * 0.40)
    if year and year != mast:
        yf = _font(int(H * 0.075))
        yb = d.textbbox((0, 0), year, font=yf)
        pad = int((yb[3] - yb[1]) * 0.35)
        d.rounded_rectangle([margin, int(H * 0.24), margin + yb[2] - yb[0] + 2 * pad, int(H * 0.24) + yb[3] - yb[1] + 2 * pad],
                            radius=pad, fill=config.THUMB_BADGE_RGB)
        d.text((margin + pad - yb[0], int(H * 0.24) + pad - yb[1]), year, font=yf, fill=(15, 12, 8))
    text = (script.get("thumbnail_text") or script.get("hook") or "").upper()
    fs = int(H * 0.12)
    while True:
        font = _font(fs)
        lines = _layout_words(d, text, font, int(W * 0.38))
        if len(lines) <= 3 or fs < 30:
            break
        fs = int(fs * 0.9)
    for line in lines:
        x = margin
        for w, e in line:
            d.text((x, y), w, font=font, fill=accent if e else ink)
            x += d.textlength(w + " ", font=font)
        y += int(fs * 1.08)
    d.text((margin, H - int(H * 0.10)), config.CHANNEL_NAME.upper(), font=_font(int(H * 0.032)), fill=(110, 90, 60))
    return canvas.convert("RGB")


def _place_cutout(canvas, cut, work_size, focus, box_cx: int, top_y: int, bottom_y: int,
                  face_frac: float, grade) -> None:
    """Paste an RGBA person cut-out so the head starts near top_y, centred on box_cx."""
    from PIL import Image

    W, H = canvas.size
    sb = cut.split()[3].getbbox()
    subj = cut.crop(sb)
    target_h = bottom_y - top_y
    if focus:
        fh = (focus[3] - focus[1]) * work_size[1]
        scale = min((H * face_frac) / max(fh, 1), target_h * 1.25 / subj.size[1])
    else:
        scale = target_h / subj.size[1]
    scale = min(scale, W * 0.9 / subj.size[0])  # keep the person inside the frame width
    subj = subj.resize((max(1, int(subj.size[0] * scale)), max(1, int(subj.size[1] * scale))), Image.LANCZOS)
    rgb = grade(subj.convert("RGB"))
    rgb.putalpha(subj.split()[3])
    sx = box_cx - subj.size[0] // 2
    if focus:
        fcx = ((focus[0] + focus[2]) / 2 * work_size[0] - sb[0]) * scale
        sx = int(box_cx - fcx)
    sy = max(top_y, bottom_y - subj.size[1])
    canvas.alpha_composite(rgb, (max(-subj.size[0] // 3, min(sx, W - subj.size[0] // 2)), sy))


def _layout_magazine_v(src, focus, script: dict, size: tuple[int, int]):
    """Vertical magazine cover for Shorts: masthead at the top, the person's head overlapping
    it and breaking out of a tall colour box, the hook in a white band near the bottom."""
    from PIL import Image, ImageDraw, ImageEnhance

    from scripts.enhance import cutout

    W, H = size
    accent = config.MAGAZINE_ACCENTS.get(script.get("theme"), (170, 30, 32))
    canvas = _paper(size).convert("RGBA")
    d = ImageDraw.Draw(canvas)
    grade = lambda im: ImageEnhance.Color(ImageEnhance.Contrast(im).enhance(1.12)).enhance(1.15)
    bx0, bx1, by1 = int(W * 0.07), int(W * 0.93), int(H * 0.80)
    # masthead size first: the head is placed to overlap its lower part
    mast = script.get("thumbnail_masthead") or script.get("year") or ""
    mf = mb = None
    mast_bottom = int(H * 0.12)
    if mast:
        fs = int(H * 0.13)
        while fs > 30:
            mf = _serif(fs)
            mb = d.textbbox((0, 0), mast, font=mf)
            if mb[2] - mb[0] <= W * 0.88:
                break
            fs = int(fs * 0.92)
        mast_bottom = int(H * 0.07) + (mb[3] - mb[1])
    work = src.copy()
    work.thumbnail((1600, 1600))
    cut = cutout(work)
    subj = None
    if cut is not None:
        sb = cut.split()[3].getbbox()
        subj = cut.crop(sb)
        head_top = mast_bottom - int(H * 0.045)          # head overlaps the masthead
        scale = (by1 - head_top) / subj.size[1]
        scale = min(scale, W * 1.15 / subj.size[0])      # shoulders may touch the edges
        subj = subj.resize((max(1, int(subj.size[0] * scale)), max(1, int(subj.size[1] * scale))), Image.LANCZOS)
        rgb = grade(subj.convert("RGB"))
        rgb.putalpha(subj.split()[3])
        sx = (W - subj.size[0]) // 2
        if focus:
            fcx = ((focus[0] + focus[2]) / 2 * work.size[0] - sb[0]) * scale
            sx = int(W / 2 - fcx)
        sx = max(W - subj.size[0] - int(W * 0.05), min(sx, int(W * 0.05))) if subj.size[0] > W else \
            max(0, min(sx, W - subj.size[0]))
        sy = by1 - subj.size[1]
        by0 = min(int(H * 0.55), max(int(H * 0.22), sy + int(subj.size[1] * 0.32)))  # box starts at the shoulders
    else:
        by0 = int(H * 0.25)
    d.rounded_rectangle([bx0 + 10, by0 + 12, bx1 + 10, by1 + 12], radius=int(W * 0.05), fill=(0, 0, 0, 60))
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=int(W * 0.05), fill=accent + (255,))
    if mast:
        d.text(((W - (mb[2] - mb[0])) // 2 - mb[0], int(H * 0.07) - mb[1]), mast, font=mf,
               fill=tuple(max(0, int(c * 0.75)) for c in accent) + (255,))
    if subj is not None:
        canvas.alpha_composite(rgb, (sx, sy))
    else:
        pw, ph = bx1 - bx0 - int(W * 0.08), by1 - by0 - int(W * 0.08)
        photo, _ = _fit_focus(src, (pw, ph), focus, (0.5, 0.45), 0.6)
        photo = grade(photo).convert("RGBA")
        mask = Image.new("L", photo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, pw, ph], radius=int(W * 0.035), fill=255)
        canvas.paste(photo, (bx0 + int(W * 0.04), by0 + int(W * 0.04)), mask)
    d = ImageDraw.Draw(canvas)
    _hook_band(d, script, W, H, int(H * 0.815), accent)
    return canvas.convert("RGB")


def _hook_band(d, script: dict, W: int, H: int, y0: int, accent) -> None:
    """White band with the hook (keyword in accent colour) + brand line, for vertical layouts."""
    text = (script.get("thumbnail_text") or script.get("hook") or "").upper()
    margin, pad = int(W * 0.07), int(W * 0.03)
    fs = int(W * 0.085)
    while True:
        font = _font(fs)
        lines = _layout_words(d, text, font, W - 2 * margin - 2 * pad)
        if len(lines) <= 2 or fs < 36:
            break
        fs = int(fs * 0.9)
    line_h = int(fs * 1.12)
    box_h = line_h * len(lines) + 2 * pad
    d.rectangle([margin + 8, y0 + 8, W - margin + 8, y0 + box_h + 8], fill=(0, 0, 0))
    d.rectangle([margin, y0, W - margin, y0 + box_h], fill=(255, 255, 255))
    y = y0 + pad
    for line in lines:
        lw = d.textlength(" ".join(w for w, _ in line), font=font)
        x = (W - lw) / 2
        for w, e in line:
            d.text((x, y), w, font=font, fill=accent if e else (16, 16, 16))
            x += d.textlength(w + " ", font=font)
        y += line_h
    bf = _font(int(W * 0.03))
    brand = config.CHANNEL_NAME.upper()
    d.text(((W - d.textlength(brand, font=bf)) / 2, min(H - int(H * 0.04), y0 + box_h + int(H * 0.02))),
           brand, font=bf, fill=(110, 90, 60))


def _layout_editorial_v(src, focus, script: dict, size: tuple[int, int]):
    """Vertical editorial for Shorts: year + serif headline on paper, tilted photo print below."""
    import random

    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

    W, H = size
    rnd = random.Random(script.get("topic_key", "x"))
    canvas = _paper(size, base=(236, 224, 198), edge=(214, 196, 160)).convert("RGBA")
    d = ImageDraw.Draw(canvas)
    ink, accent = (34, 26, 18), (150, 40, 30)
    margin = int(W * 0.08)
    year = script.get("year") or ""
    y = int(H * 0.08)
    if year:
        yf = _serif(int(H * 0.05))
        d.text((margin, y), year, font=yf, fill=accent)
        yb = d.textbbox((margin, y), year, font=yf)
        y = yb[3] + int(H * 0.015)
        d.line([(margin, y), (margin + int(W * 0.2), y)], fill=accent, width=max(4, W // 200))
        y += int(H * 0.025)
    text = (script.get("thumbnail_text") or script.get("hook") or "").replace("*", "")
    fs = int(H * 0.06)
    while True:
        font = _serif(fs)
        lines = _wrap(d, text.title() if text.isupper() else text, font, W - 2 * margin)
        if len(lines) <= 3 or fs < 36:
            break
        fs = int(fs * 0.9)
    for line in lines:
        d.text((margin, y), line, font=font, fill=ink)
        y += int(fs * 1.12)
    # photo print in the lower part
    top = y + int(H * 0.03)
    pw = int(W * 0.80)
    ph = max(int(H * 0.3), min(int(H * 0.5), int(H * 0.9) - top))
    photo, _ = _fit_focus(src, (pw, ph), focus, (0.5, 0.45), 0.5)
    photo = ImageOps.autocontrast(photo, cutoff=1)
    photo = ImageEnhance.Color(photo).enhance(0.85)
    sepia = ImageOps.colorize(ImageOps.grayscale(photo), black=(30, 20, 10), white=(250, 238, 214))
    photo = Image.blend(photo, sepia, 0.35)
    border = int(W * 0.022)
    printed = ImageOps.expand(photo, border=border, fill=(250, 247, 240))
    printed = ImageOps.expand(printed, border=(0, 0, 0, border * 3), fill=(250, 247, 240))
    room = int(H * 0.90) - top  # keep the print clear of the brand line
    if printed.size[1] > room * 0.94:
        k = room * 0.94 / printed.size[1]
        printed = printed.resize((int(printed.size[0] * k), int(printed.size[1] * k)), Image.LANCZOS)
    rot = printed.convert("RGBA").rotate(rnd.uniform(-4.0, -1.5), resample=Image.BICUBIC, expand=True)
    shadow = Image.new("RGBA", rot.size, (0, 0, 0, 0))
    shadow.putalpha(rot.split()[3].point(lambda a: int(a * 0.45)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(16))
    x0 = (W - rot.size[0]) // 2
    canvas.alpha_composite(shadow, (x0 + 14, top + 18))
    canvas.alpha_composite(rot, (x0, top))
    bf = _font(int(W * 0.03))
    brand = config.CHANNEL_NAME.upper()
    d = ImageDraw.Draw(canvas)
    d.text(((W - d.textlength(brand, font=bf)) / 2, H - int(H * 0.05)), brand, font=bf, fill=(110, 90, 60))
    return canvas.convert("RGB")


def _layout_editorial(src, focus, script: dict, size: tuple[int, int]):
    """Quiet vintage look: the frame as a tilted photo print on warm paper, serif headline."""
    import random

    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

    W, H = size
    rnd = random.Random(script.get("topic_key", "x"))
    # warm paper: cream gradient + fine fibre noise
    paper = Image.new("RGB", size, (236, 224, 198))
    grad = Image.linear_gradient("L").rotate(90).resize(size)
    paper = Image.composite(Image.new("RGB", size, (214, 196, 160)), paper, grad.point(lambda v: v * 0.55))
    noise = Image.effect_noise(size, 22).convert("RGB")
    paper = Image.blend(paper, noise, 0.06).filter(ImageFilter.GaussianBlur(0.6))
    # the photo print (right side), gently graded, white border, soft shadow, slight tilt
    pw, ph = int(W * 0.46), int(H * 0.66)
    photo, _ = _fit_focus(src, (pw, ph), focus, (0.5, 0.45), 0.4)
    photo = ImageOps.autocontrast(photo, cutoff=1)
    photo = ImageEnhance.Color(photo).enhance(0.85)
    sepia = ImageOps.colorize(ImageOps.grayscale(photo), black=(30, 20, 10), white=(250, 238, 214))
    photo = Image.blend(photo, sepia, 0.35)
    border = int(W * 0.014)
    printed = ImageOps.expand(photo, border=border, fill=(250, 247, 240))
    printed = ImageOps.expand(printed, border=(0, 0, 0, border * 3), fill=(250, 247, 240))  # polaroid lip
    angle = rnd.uniform(-4.5, -2.0)
    rot = printed.convert("RGBA").rotate(angle, resample=Image.BICUBIC, expand=True)
    shadow = Image.new("RGBA", rot.size, (0, 0, 0, 0))
    shadow.putalpha(rot.split()[3].point(lambda a: int(a * 0.45)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    x0, y0 = W - rot.size[0] - int(W * 0.04), (H - rot.size[1]) // 2 + int(H * 0.01)
    canvas = paper.convert("RGBA")
    canvas.alpha_composite(shadow, (x0 + 12, y0 + 16))
    canvas.alpha_composite(rot, (x0, y0))
    d = ImageDraw.Draw(canvas)
    ink, accent = (34, 26, 18), (150, 40, 30)
    margin, max_w = int(W * 0.06), int(W * 0.38)
    year = script.get("year") or ""
    if year:
        yf = _serif(int(H * 0.085))
        d.text((margin, int(H * 0.12)), year, font=yf, fill=accent)
        yb = d.textbbox((margin, int(H * 0.12)), year, font=yf)
        d.line([(margin, yb[3] + int(H * 0.025)), (margin + int(W * 0.12), yb[3] + int(H * 0.025))],
               fill=accent, width=max(3, H // 180))
    text = (script.get("thumbnail_text") or script.get("hook") or "").replace("*", "")
    fs = int(H * 0.13)
    while True:
        font = _serif(fs)
        lines = _wrap(d, text.title() if text.isupper() else text, font, max_w)
        if len(lines) <= 4 or fs < 36:
            break
        fs = int(fs * 0.9)
    y = int(H * 0.30)
    for line in lines:
        d.text((margin, y), line, font=font, fill=ink)
        y += int(fs * 1.12)
    bf = _font(int(H * 0.032))
    d.text((margin, H - int(H * 0.11)), config.CHANNEL_NAME.upper(), font=bf, fill=(110, 90, 60))
    return canvas.convert("RGB")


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
    spec = formats.spec(fmt, script.get("style"))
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
                planned = (seg.get("starts") or [])[j:j + 1]
                start = planned[0] if planned and planned[0] is not None else clip_cursor.get(aid, 0.0)
                if start + dur > length + 0.3:
                    start = 0.0 if dur >= length else (start + dur) % max(0.1, length - dur)
                clip_cursor[aid] = start + dur
                render_video_clip(src, out, dur, W, H, spec["fg_overscan"], start, spec["backdrop"])
            else:
                canvas = prepare_canvas(src, config.CLIPS_DIR / f"canvas_{fmt}_{aid}.jpg", W, H, spec["fg_overscan"])
                render_still(canvas, out, dur, motions[k % len(motions)], W, H)
            shot_paths.append(out)
            shot_durs.append(dur)
            log.info("Shot %d (%s, %.1fs)%s", k + 1, a["kind"], dur, " [last]" if is_last else "")
            k += 1

    joined, joined_dur = xfade_join(shot_paths, shot_durs, config.CLIPS_DIR / "joined.mp4", "join", T,
                                    spec["look"]["transitions"])
    total = min(joined_dur, timing["total"] + config.OUTRO_PAD)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    final_mux(joined, total, config.FINAL_VIDEO, fmt)
    check_streams(config.FINAL_VIDEO, total)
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
