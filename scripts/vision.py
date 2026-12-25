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
    client = genai.Client(api_key=config.GEMINI_API_KEY)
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
