"""Ask Gemini (vision) to pick the best frame for a thumbnail or opening shot.

One request per decision with small JPEG previews. Returns None on any problem so
callers fall back to the local image-statistics score.
"""
from __future__ import annotations

import io
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.utils import get_logger  # noqa: E402

log = get_logger("vision")

PURPOSES = {
    "thumbnail": ("the YouTube THUMBNAIL. Choose the frame that would make the most people click: "
                  "a clear, recognisable subject (people's faces, a striking machine, animal or scene), "
                  "good exposure, strong composition, and clearly connected to the story."),
    "opening": ("the FIRST SHOT of a YouTube Short, shown while the narrator says the hook. Choose "
                "the frame that instantly grabs attention and matches the story: clear subject, "
                "visible action or a striking scene, not dark, blurry or abstract."),
}


def _preview(path: Path) -> bytes:
    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((512, 512))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        return buf.getvalue()


def pick_frame(paths: list[Path], purpose: str, title: str, hook: str = "") -> int | None:
    """Index of the best frame in `paths`, or None if Gemini can't decide."""
    if len(paths) < 2 or not config.GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types

        from scripts import generate_script
    except ImportError:
        return None
    order = list(range(len(paths)))[:12]
    random.shuffle(order)              # removes "always pick #1" position bias
    shown = [paths[i] for i in order]
    parts: list = [
        f'Story: "{title}". {hook}\n'
        f"Below are {len(shown)} candidate frames from public-domain archival film, numbered "
        f"from 1. Pick the single best frame for {PURPOSES[purpose]}\n"
        "First write one line per frame: '<number>: <4-8 word description>, <score 1-10>'. "
        "Then a final line exactly 'BEST: <number>'."
    ]
    for i, p in enumerate(shown, 1):
        try:
            parts += [f"Frame {i}:", types.Part.from_bytes(data=_preview(p), mime_type="image/jpeg")]
        except Exception:
            parts += [f"Frame {i}: (unreadable)"]
    client = genai.Client(api_key=config.GEMINI_API_KEY,
                          http_options=types.HttpOptions(timeout=config.VISION_TIMEOUT_MS))
    first = generate_script._WORKING_MODEL or config.GEMINI_MODEL
    models = [first] + [m for m in [config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS if m != first]
    for model in models:
        try:
            resp = client.models.generate_content(
                model=model, contents=parts,
                config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=2048),
            )
            text = resp.text or ""
            m = re.search(r"BEST:\s*(\d+)", text, re.I) or re.search(r"(\d+)\s*$", text.strip())
            if m and 1 <= int(m.group(1)) <= len(shown):
                pick = int(m.group(1)) - 1
                line = next((l for l in text.splitlines() if l.strip().startswith(f"{pick + 1}:")), "")
                log.info("Gemini (%s) picked for the %s: %s", model, purpose, line.strip()[:90])
                return order[pick]
        except Exception as exc:
            log.warning("Vision pick with %s failed: %s", model, str(exc)[:150])
    return None


def find_focus(path: Path, title: str, focus: str = "",
               face: bool = False) -> tuple[float, float, float, float] | None:
    """Bounding box (x0, y0, x1, y1, as 0-1 fractions) of the most intriguing object in the
    frame, for the red thumbnail circle; None when unsure or the box is implausible."""
    if not config.GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types

        from scripts import generate_script
    except ImportError:
        return None
    want = f'the {focus.removeprefix("the ").strip()}' if focus else "the most intriguing object or person"
    if face:
        want = (f"the clearest, most expressive human FACE ({want} if visible), tightly boxed from "
                "forehead to chin")
    prompt = (f'Story: "{title}".\nIn this archival frame, find {want}: the single thing a viewer '
              "would look at and wonder about. If it is not clearly visible, choose the most "
              "intriguing clearly visible subject instead (a face, a person, a machine, an animal).\n"
              'Reply with ONLY JSON: {"box_2d": [ymin, xmin, ymax, xmax], "label": "<2-4 words>"} '
              "with coordinates normalised to 0-1000. Reply {} if nothing is clear.")
    client = genai.Client(api_key=config.GEMINI_API_KEY,
                          http_options=types.HttpOptions(timeout=config.VISION_TIMEOUT_MS))
    first = generate_script._WORKING_MODEL or config.GEMINI_MODEL
    models = [first] + [m for m in [config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS if m != first]
    for model in models:
        try:
            resp = client.models.generate_content(
                model=model,
                contents=[prompt, types.Part.from_bytes(data=_preview(path), mime_type="image/jpeg")],
                config=types.GenerateContentConfig(temperature=0.1, max_output_tokens=512),
            )
            m = re.search(r"\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]", resp.text or "")
            if not m:
                log.info("Gemini (%s) found no clear focus object", model)
                return None
            y0, x0, y1, x1 = (int(v) / 1000 for v in m.groups())
            w, h = x1 - x0, y1 - y0
            if not (0.03 <= w <= 0.8 and 0.03 <= h <= 0.9) or w * h > 0.45:
                log.info("Focus box rejected as implausible: %s", m.group(0))
                return None
            label = re.search(r'"label"\s*:\s*"([^"]+)"', resp.text or "")
            log.info("Gemini (%s) focus: %s %s", model, label.group(1) if label else "", m.group(0))
            return (x0, y0, x1, y1)
        except Exception as exc:
            log.warning("Focus search with %s failed: %s", model, str(exc)[:150])
    return None


def rank_frames(paths: list[Path], title: str, story: str, n: int) -> list[int] | None:
    """Indices of the `n` most important frames for telling this story without narration
    (best first), or None when Gemini can't decide."""
    if len(paths) <= n or not config.GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types

        from scripts import generate_script
    except ImportError:
        return None
    order = list(range(len(paths)))[:30]
    random.shuffle(order)              # no position bias
    shown = [paths[i] for i in order]
    parts: list = [
        f'Story: "{title}". {story[:600]}\n'
        f"Below are {len(shown)} frames from public-domain archival film, numbered from 1. "
        f"We are making a {n}-shot Short of RAW footage with no narration, so the shots must tell "
        "the story on their own. Rank the most IMPORTANT moments: the key subject and action of "
        "the story, striking or emotional moments, clear and well-exposed. Skip title cards, text, "
        "black/blank frames, near-duplicates and anything unrelated to the story. Never pick real accident "
        "wreckage, dead or injured people, blood, cruelty or nudity: score those 0 and leave them out of TOP.\n"
        "First write one line per frame: '<number>: <4-8 word description>, <score 1-10>'. "
        f"Then a final line exactly 'TOP: <n1>, <n2>, ...' with the best {n} numbers, best first."
    ]
    for i, p in enumerate(shown, 1):
        try:
            parts += [f"Frame {i}:", types.Part.from_bytes(data=_preview(p), mime_type="image/jpeg")]
        except Exception:
            parts += [f"Frame {i}: (unreadable)"]
    client = genai.Client(api_key=config.GEMINI_API_KEY,
                          http_options=types.HttpOptions(timeout=config.VISION_TIMEOUT_MS * 2))
    first = generate_script._WORKING_MODEL or config.GEMINI_MODEL
    models = [first] + [m for m in [config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS if m != first]
    for model in models:
        try:
            resp = client.models.generate_content(
                model=model, contents=parts,
                config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=4096),
            )
            m = re.search(r"TOP:\s*([\d,\s]+)", resp.text or "", re.I)
            if not m:
                continue
            picks = []
            for tok in re.findall(r"\d+", m.group(1)):
                k = int(tok) - 1
                if 0 <= k < len(shown) and order[k] not in picks:
                    picks.append(order[k])
            if picks:
                log.info("Gemini (%s) ranked %d key moments for the raw Short", model, len(picks))
                return picks[:n]
        except Exception as exc:
            log.warning("Moment ranking with %s failed: %s", model, str(exc)[:150])
    return None


def caption_frames(paths: list[Path], title: str, story: str, year: str = "", how: str = "",
                   most: int = 12) -> list[str] | None:
    """One short on-screen caption per frame (in order) for a narration-free Short: says what
    the viewer is seeing and adds a fact or bit of context from the story, so every shot is
    explained. None when Gemini is unavailable (the script's raw_cards are the fallback)."""
    if not paths or not config.GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types

        from scripts import generate_script
    except ImportError:
        return None
    parts: list = [
        f'Story: "{title}" ({year}). {story[:1500]}\n'
        f"These {len(paths)} frames are the shots of a narration-free Short of archival film, in "
        "playing order. Write ONE on-screen caption per shot, "
        f"{max(4, most - 6)}-{most} words, never more.\n"
        f"HOW: {how or 'Say what the viewer is looking at and add context from the story.'}\n"
        "EVERY caption must teach one true thing from the story that the picture alone does not tell: a date, a number, "
        "a name, a cause or a consequence, tied to what is on screen. A caption that only describes the picture "
        "(\"men sit at a table\") is not allowed.\n"
        "Never exaggerate, and do not start two captions the same way. Only describe what is really visible; never claim the frame "
        "is something from the story when it is only similar (a rocket is not a cannon): then just say what it is. Never claim it "
        "shows a specific named person or event unless the story makes it clear. Shot 1 sets the "
        "scene. Plain words, no hashtags, no emojis, no quotes.\n"
        f"Return exactly {len(paths)} lines: '<shot number>: <caption>'."
    ]
    for i, p in enumerate(paths, 1):
        try:
            parts += [f"Shot {i}:", types.Part.from_bytes(data=_preview(p), mime_type="image/jpeg")]
        except Exception:
            parts += [f"Shot {i}: (unreadable)"]
    client = genai.Client(api_key=config.GEMINI_API_KEY,
                          http_options=types.HttpOptions(timeout=config.VISION_TIMEOUT_MS * 2))
    first = generate_script._WORKING_MODEL or config.GEMINI_MODEL
    models = [first] + [m for m in [config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS if m != first]
    for model in models:
        try:
            resp = client.models.generate_content(
                model=model, contents=parts,
                config=types.GenerateContentConfig(temperature=0.3, max_output_tokens=2048),
            )
            caps: dict[int, str] = {}
            for line in (resp.text or "").splitlines():
                m = re.match(r"\s*(?:shot\s*)?(\d+)\s*[:.)-]\s*(.+)", line, re.I)
                if m:
                    text = re.sub(r"[\"*#]", "", m.group(2)).strip()
                    if 2 <= len(text.split()) <= most + 2:
                        caps[int(m.group(1))] = text
            out = [caps.get(i, "") for i in range(1, len(paths) + 1)]
            if sum(1 for c in out if c) >= max(2, len(paths) - 1):
                log.info("Gemini (%s) captioned %d raw shots", model, len(paths))
                return out
        except Exception as exc:
            log.warning("Shot captions with %s failed: %s", model, str(exc)[:150])
    return None
