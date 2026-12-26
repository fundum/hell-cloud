"""Choose what the viewer sees: the film editor's step between fetching and rendering.

Every film clip is scanned for usable moments (no black, faded or blank stretches). Gemini
then looks at one frame per moment next to the narration and picks, for each sentence, the
moments that show what is being said; title cards and unrelated scenes are dropped and the
most striking moment opens the video. Without Gemini the fetch order is kept, still with
dark and blank stretches skipped.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.utils import get_logger  # noqa: E402

log = get_logger("story")
STEP = 0.5   # seconds between sampled frames


def frame_ok(gray) -> bool:
    """Bright enough and with enough contrast to be worth looking at."""
    return config.FRAME_MIN_LUMA <= float(gray.mean()) <= config.FRAME_MAX_LUMA and \
        float(gray.std()) >= config.FRAME_MIN_CONTRAST


def scan(path: Path) -> list[bool]:
    """frame_ok for every STEP seconds of a clip."""
    import cv2

    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or config.FPS
    every = max(1, round(fps * STEP))
    out, i = [], 0
    while cap.grab():
        if i % every == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            gray = cv2.cvtColor(cv2.resize(frame, (160, 120), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            out.append(frame_ok(gray[10:110, 14:146]))      # ignore the film gate at the edges
        i += 1
    cap.release()
    return out


def moments(path: Path, dur: float) -> list[float]:
    """Start times of back-to-back shots of `dur` seconds that stay usable all the way."""
    try:
        good = scan(path)
    except Exception as exc:
        log.warning("Could not scan %s: %s", path.name, exc)
        return [0.0]
    need = max(1, round(dur / STEP))
    out, i = [], 0
    while i + need <= len(good):
        window = good[i:i + need + 1]
        if all(window):
            out.append(round(i * STEP, 2))
            i += need
        else:
            i += len(window) - window[::-1].index(False)    # jump past the last bad frame
    return out


def _grab(path: Path, t: float, out: Path) -> bool:
    import cv2

    cap = cv2.VideoCapture(str(path))
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, frame = cap.read()
    cap.release()
    if ok:
        h, w = frame.shape[:2]
        k = 384 / max(h, w)
        cv2.imwrite(str(out), cv2.resize(frame, (max(1, int(w * k)), max(1, int(h * k)))))
    return bool(ok)


def _ask(script: dict, plan: list[dict], frames: list[Path]) -> dict | None:
    """Gemini as the film editor: {"opening": n, "shots": {"0": [n, ...]}, "bad": [n, ...]}."""
    if not config.GEMINI_API_KEY or not frames:
        return None
    from google import genai
    from google.genai import types

    from scripts import generate_script

    segs = script["narration_segments"]
    lines = "\n".join(f'{p["index"]}: needs {p["film"]} shots. Narration: "{segs[p["index"]]["text"][:420]}"'
                      for p in plan)
    parts: list = [
        f'You are the film editor of a history documentary: "{script.get("title", "")}" ({script.get("year", "")}).\n'
        f"Below are {len(frames)} numbered moments of real archival film. Choose which moment is on screen "
        "while each part of the narration is spoken.\n"
        "RULES:\n"
        "- Match what is being SAID: the subject itself first, then the same kind of place, object, action "
        "or mood from the same era.\n"
        "- Prefer movement, faces, clear subjects and striking images; vary the scenes.\n"
        "- Use each moment once at most. Order each part's shots as the words are spoken.\n"
        '- "bad": moments that must not be used: title cards, credits or full-screen text, black, blurred or '
        "unreadable frames, scenes from a clearly different era or that would confuse this story.\n"
        '- "opening": the single most attention-grabbing moment that fits the first sentence.\n\n'
        f"NARRATION PARTS:\n{lines}\n\n"
        'Return ONLY JSON: {"opening": int, "shots": {"<part>": [int, ...]}, "bad": [int, ...]}']
    for i, p in enumerate(frames):
        parts += [f"{i}:", types.Part.from_bytes(data=p.read_bytes(), mime_type="image/jpeg")]
    client = genai.Client(api_key=config.GEMINI_API_KEY,
                          http_options=types.HttpOptions(timeout=config.VISION_TIMEOUT_MS * 3))
    first = generate_script._WORKING_MODEL or config.GEMINI_MODEL
    for model in [first] + [m for m in [config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS if m != first]:
        try:
            resp = client.models.generate_content(model=model, contents=parts, config=types.GenerateContentConfig(
                temperature=0.2, max_output_tokens=8192, response_mime_type="application/json"))
            data = generate_script._parse_json(resp.text or "")
            if isinstance(data.get("shots"), dict):
                log.info("Storyboard by %s from %d moments (%d rejected)", model, len(frames),
                         len(data.get("bad") or []))
                return data
        except Exception as exc:
            log.warning("Storyboard with %s failed: %s", model, str(exc)[:150])
    return None


def _ints(v, n: int) -> list[int]:
    out = []
    for x in v if isinstance(v, list) else [v]:
        try:
            if 0 <= int(x) < n and int(x) not in out:
                out.append(int(x))
        except (TypeError, ValueError):
            pass
    return out


def arrange(plan: list[dict], assets: dict, script: dict, fmt: str) -> bool:
    """Re-plan the film shots of every segment in place: `assets` + matching `starts`.
    Returns True when Gemini chose them (the opening is then chosen too)."""
    spec = config.FORMATS[fmt]
    longest = max(p["slot"] / max(1, len(p["assets"])) for p in plan) + spec.get("crossfade", config.CROSSFADE)
    cands: list[tuple[str, float]] = []
    for a in [a for a, r in assets.items() if r["kind"] == "video"]:
        cands += [(a, t) for t in moments(config.ROOT / assets[a]["file"], longest)[:config.MAX_CLIP_CUTS]]
    if not cands:
        log.warning("No clean film moments found; keeping the fetch order")
        return False
    for p in plan:
        p["film"] = sum(1 for a in p["assets"] if assets[a]["kind"] == "video")

    # one frame per moment; films about the story first when there are too many to show
    cands.sort(key=lambda c: (not assets[c[0]].get("topic"),))
    limit = config.STORYBOARD_FRAMES[fmt]
    shown, frames = [], []
    config.CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    for c in cands[:limit]:
        f = config.CLIPS_DIR / f"story_{len(shown):03d}.jpg"
        if _grab(config.ROOT / assets[c[0]]["file"], c[1] + longest * 0.45, f):
            shown.append(c)
            frames.append(f)
    data = _ask(script, plan, frames) or {}
    n = len(shown)
    bad = {shown[i] for i in _ints(data.get("bad") or [], n)}
    used: set[tuple[str, float]] = set()
    chosen: dict[int, list[tuple[str, float]]] = {}
    opening = [shown[i] for i in _ints(data.get("opening"), n)] if data else []
    for k, p in enumerate(plan):
        picks = [shown[i] for i in _ints((data.get("shots") or {}).get(str(p["index"])) or [], n)]
        if k == 0:
            picks = opening + [c for c in picks if c not in opening]
        picks = [c for c in picks if c not in used and (c not in bad or c in opening)][:p["film"]]
        used |= set(picks)
        chosen[k] = picks
    for k, p in enumerate(plan):              # fill what is missing: this part's own clips, then the rest
        own = set(p["assets"])
        while len(chosen[k]) < p["film"]:
            last = chosen[k][-1][0] if chosen[k] else ""
            free = [c for c in cands if c not in used and c not in bad] or [c for c in cands if c not in used]
            if free:
                c = min(free, key=lambda c: (c[0] not in own, not assets[c[0]].get("topic"), c[0] == last))
            else:                             # everything shown once: repeat from far away in the video
                near = {c for j in range(max(0, k - 2), min(len(plan), k + 3)) for c in chosen[j]}
                pool = [c for c in cands if c not in near and c not in bad] or [c for c in cands if c not in bad] or cands
                c = pool[(k * 7 + len(chosen[k])) % len(pool)]
            used.add(c)
            chosen[k].append(c)
        stills = [a for a in p["assets"] if assets[a]["kind"] != "video"]
        p["assets"] = [c[0] for c in chosen[k]] + stills
        p["starts"] = [c[1] for c in chosen[k]] + [None] * len(stills)
        p.pop("film", None)
    total = sum(len(v) for v in chosen.values())
    log.info("Storyboard: %d film shots, %d different moments, %d clean moments available",
             total, len({c for v in chosen.values() for c in v}), len(cands))
    return bool(data)
