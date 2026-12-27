"""Choose what the viewer sees: the film editor's step between fetching and rendering.

1. Every film clip is scanned for usable moments (no black, faded or blank stretches).
2. Gemini describes one frame per moment; title cards are dropped, and one frame of real
   suffering or nudity rules out its whole film.
3. Gemini matches the descriptions to the narration, part by part, and picks the opening.
4. Parts that nothing fits get another film search, then are matched again.

Without Gemini the fetch order is kept, still with dark and blank stretches skipped.
"""
from __future__ import annotations

import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts import formats  # noqa: E402
from scripts.utils import before_film, get_logger  # noqa: E402

log = get_logger("story")


class UnsafeFootage(RuntimeError):
    """Nothing is left to show without real death, injury or nudity: this video must not be made."""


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


_BUSY: set[str] = set()      # models out of quota during this run


def _call(parts: list, key: str, cheap_first: bool = False) -> dict | None:
    """One JSON answer from Gemini, trying the models in turn; None when none can answer."""
    from google import genai
    from google.genai import types

    from scripts import generate_script

    client = genai.Client(api_key=config.GEMINI_API_KEY,
                          http_options=types.HttpOptions(timeout=config.VISION_TIMEOUT_MS * 2))
    models = list(dict.fromkeys([generate_script._WORKING_MODEL or config.GEMINI_MODEL, config.GEMINI_MODEL,
                                 *config.GEMINI_FALLBACK_MODELS]))
    if cheap_first:                # looking at frames is easy work: keep the best model's quota for the edit
        models.sort(key=lambda m: "lite" not in m)
    for attempt in range(2):
        for model in [m for m in models if m not in _BUSY] or models:
            try:
                resp = client.models.generate_content(model=model, contents=parts, config=types.GenerateContentConfig(
                    temperature=0.2, max_output_tokens=16384, response_mime_type="application/json"))
                data = generate_script._parse_json(resp.text or "")
                if isinstance(data.get(key), list):
                    return {**data, "model": model}
            except Exception as exc:
                if "RESOURCE_EXHAUSTED" in str(exc):
                    _BUSY.add(model)
                log.warning("Storyboard: %s failed: %s", model, str(exc)[:120])
        if attempt == 0:
            time.sleep(30)         # a per-minute limit clears by itself
            _BUSY.clear()
    return None


def _describe(frames: dict[int, Path], script: dict, size: int = 0) -> dict[int, dict]:
    """What each moment shows: {number: {"see", "era", "score", "flag"}}."""
    from google.genai import types

    ids = list(frames)
    size = size or config.STORYBOARD_BATCH

    def one(batch: list[int]) -> dict[int, dict]:
        parts: list = [
            f"These are {len(batch)} numbered stills from real archival film, for a history documentary "
            f'called "{script.get("title", "")}". Describe each one exactly as it looks; do not guess names.\n'
            '"see": 6-14 plain words: who or what, doing what, where (say "highway", "car interior", "crowd", '
            '"kitchen", "office" and so on).\n'
            '"era": the decade it looks like, e.g. "1950s".\n'
            '"one": true if one single person is the main subject (a portrait, a speaker, somebody at work), else false.\n'
            '"score": 1-10, how clear and eye-catching it is for a viewer.\n'
            '"flag": "" or one of: "text" (title card, credits, mostly words), "unclear" (blurred, too dark, '
            'empty), "unsafe" (real accident wreckage, dead or injured people, bodies, blood, executions, '
            "medical procedures, cruelty, nudity).\n"
            'Return ONLY JSON: {"stills": [{"n": int, "see": str, "era": str, "one": bool, "score": int, "flag": str}]}']
        for i in batch:
            parts += [f"{i}:", types.Part.from_bytes(data=frames[i].read_bytes(), mime_type="image/jpeg")]
        out = {}
        for s in (_call(parts, "stills", cheap_first=True) or {}).get("stills", []):
            n = _ints(s.get("n"), max(batch) + 1) if isinstance(s, dict) else []
            if n and n[0] in batch and str(s.get("see", "")).strip():
                out[n[0]] = {"see": str(s["see"])[:140], "era": str(s.get("era", ""))[:12],
                             "one": s.get("one") is True or str(s.get("one")).lower() == "true",
                             "score": (_ints(s.get("score"), 11) or [5])[0], "flag": str(s.get("flag") or "").lower()}
        return out

    notes: dict[int, dict] = {}
    with ThreadPoolExecutor(3) as ex:
        for got in ex.map(one, [ids[i:i + size] for i in range(0, len(ids), size)]):
            notes.update(got)
    return notes


def _match(script: dict, plan: list[dict], menu: dict[int, str], opening: bool) -> dict:
    """Gemini as the film editor, working from the descriptions:
    {"shots": {part: [n, ...]}, "opening": [n], "weak": {part: "better footage to look for"}}."""
    segs = script["narration_segments"]
    lines = "\n".join(f'PART {p["index"]} needs {p["film"]} shots: "{segs[p["index"]]["text"]}"' for p in plan)
    order = list(menu)
    random.Random(len(order)).shuffle(order)      # no picking simply in order
    data = _call([
        f'You are the film editor of a history documentary: "{script.get("title", "")}" ({script.get("year", "")}).\n'
        "Below is the narration, then the numbered moments of archival film you can use.\n"
        "For every part choose the moments on screen while those words are spoken, in the order of the words.\n"
        "RULES:\n"
        "- Show what is being SAID: the subject itself first, then the same kind of place, object or action from "
        "the same years. Roads and cars for driving, homes for family life, crowds for a show.\n"
        "- Match the FEELING too: warm or hopeful words never get crashes, wreckage, fire, illness or grief.\n"
        "- When the words name a real person, never show an unknown man or woman alone: viewers would think it "
        "is that person. Show the work, the place or the object instead.\n"
        + ("- This happened BEFORE film was invented. Never show cars, trains, modern streets, factories or modern "
           "clothes for it. Use nature, sea, animals, old buildings, ships, hand crafts, fire, tools and re-enactments.\n"
           if before_film(script) else "") +
        "- Never use a scene that would puzzle a viewer hearing those words. Use each moment once at most, and "
        "prefer a high score.\n"
        '- "fit": 0-10, how well that part\'s shots show its words (10 = exactly, 5 = only the mood, 0 = unrelated). '
        "Be strict.\n"
        '- "search": 2-3 plain words to find better public-domain film for the part, naming things a camera can '
        'see, e.g. "highway driving", "family picnic", "road construction".\n'
        + ('- "opening": the most attention-grabbing moment that fits the very first sentence.\n' if opening else "")
        + f"\nNARRATION:\n{lines}\n\nMOMENTS (number: description | decade | score | film):\n"
        + "\n".join(f"{i}: {menu[i]}" for i in order)
        + '\n\nReturn ONLY JSON: {"opening": int, "parts": [{"part": int, "shots": [{"n": int, "why": '
        '"2-6 words"}], "fit": int, "search": str}]}'], "parts")
    out: dict = {"shots": {}, "opening": [], "weak": {}}
    if not data:
        return out
    top, fits = max(menu, default=0) + 1, []
    out["opening"] = [n for n in _ints(data.get("opening"), top) if n in menu] if opening else []
    need = {p["index"]: p["film"] for p in plan}
    for part in data["parts"]:
        k = (_ints(part.get("part"), 10_000) or [None])[0] if isinstance(part, dict) else None
        if k not in need or k in out["shots"]:
            continue
        ns = [s.get("n") if isinstance(s, dict) else s for s in part.get("shots") or []]
        out["shots"][k] = [n for n in _ints(ns, top) if n in menu]
        fit = (_ints(part.get("fit"), 11) or [0])[0]
        fits.append(fit)
        if (fit < config.STORYBOARD_MIN_FIT or len(out["shots"][k]) < need[k]) and str(part.get("search") or "").strip():
            out["weak"][k] = re.sub(r"[^\w\s'-]", " ", str(part["search"])).strip()[:40]
    log.info("Storyboard by %s from %d moments: fit %.1f/10 on average, %d part(s) want better film",
             data["model"], len(menu), sum(fits) / max(1, len(fits)), len(out["weak"]))
    return out


# capitalised words that are places, companies and calendar words rather than people
_NOT_NAMES = set("""The A An And But In On At It Its He She They His Her We You This That There Then When Where What Not No
Nobody Nothing Maybe Still So For From By With Of To As If Or General Motors Ford Company New York City World Worlds Fair
United States America American North South East West Los Angeles San Francisco January February March April May June July
August September October November December Monday Tuesday Wednesday Thursday Friday Saturday Sunday Street Avenue Hotel
University Museum Center Two One Three Back Subscribe Tell""".split())


def full_names(text: str) -> list[str]:
    """People (and now and then a place) named in full, e.g. ["Harley Earl"]."""
    out = []
    for run in re.findall(r"[A-Z][a-z]+(?: [A-Z][a-z]+)+", text):
        words = run.split()
        while words and words[0] in _NOT_NAMES:
            words.pop(0)
        if len(words) >= 2 and words[-1] not in _NOT_NAMES:
            out.append(" ".join(words))
    return list(dict.fromkeys(out))


def people_named(script: dict) -> set[str]:
    """Surnames of the people the narration names, e.g. {"Earl", "Geddes"}. A place or product may slip
    in; that only means no portrait is shown there."""
    return {n.split()[-1] for seg in script.get("narration_segments", []) for n in full_names(seg.get("text", ""))}


def wrong_face(text: str, names: set[str], note: dict, title: str) -> bool:
    """True when a picture of one person would be taken for somebody the words name."""
    said = {n for n in names if re.search(rf"\b{n}\b", text)}
    return bool(said and note.get("one") and not any(n.lower() in title.lower() for n in said))


def _film(rec: dict) -> str:
    """The film a clip was cut from (a long film gives several clips)."""
    return rec.get("source_url") or rec.get("title") or rec["file"]


def _name(rec: dict) -> str:
    """The film's plain name: the same film is often in the archive twice."""
    return re.sub(r"[^a-z]", "", re.sub(r"\(.*?\)", "", str(rec.get("title") or "").lower())) or _film(rec)


def _ints(v, n: int) -> list[int]:
    out = []
    for x in v if isinstance(v, list) else [v]:
        try:
            if 0 <= int(x) < n and int(x) not in out:
                out.append(int(x))
        except (TypeError, ValueError):
            pass
    return out


def _look(path: Path):
    """A tiny normalised picture, to recognise the same scene twice."""
    import cv2

    g = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if g is None:
        return None
    g = cv2.resize(g, (32, 24), interpolation=cv2.INTER_AREA).astype("float32")
    return (g - g.mean()) / (g.std() + 1e-6)


class Reel:
    """Every clean moment found, what it shows, and which ones may be used."""

    def __init__(self, assets: dict, script: dict, seconds: float, limit: int) -> None:
        self.assets, self.script, self.seconds, self.limit = assets, script, seconds, limit
        self.shots: list[tuple[str, float]] = []      # (asset id, start)
        self.notes: dict[int, dict] = {}
        self.twins: set[int] = set()                  # the same scene as an earlier moment
        self.unsafe: set[int] = set()
        self._looks: dict[str, list] = {}
        self.names = people_named(script)

    def add(self, ids: list[str]) -> None:
        new: dict[int, Path] = {}
        config.CLIPS_DIR.mkdir(parents=True, exist_ok=True)
        for a in ids:
            path = config.ROOT / self.assets[a]["file"]
            for t in moments(path, self.seconds)[:config.MAX_CLIP_CUTS]:
                n = len(self.shots)
                f = config.CLIPS_DIR / f"story_{n:03d}.jpg"
                if not _grab(path, t + self.seconds * 0.45, f):
                    continue
                self.shots.append((a, t))
                look, seen = _look(f), self._looks.setdefault(_name(self.assets[a]), [])
                if look is not None and any(float((look * s).mean()) > config.SAME_SCENE for s in seen):
                    self.twins.add(n)
                    continue
                if look is not None:
                    seen.append(look)
                if len(self.notes) + len(new) < self.limit:
                    new[n] = f
        if config.GEMINI_API_KEY and new:
            self.notes.update(_describe(new, self.script))
        self._drop_unsafe()

    def _drop_unsafe(self) -> None:
        """One unsafe moment rules out its whole film: the other scenes come from the same reel."""
        hit = {n for n, d in self.notes.items() if d["flag"] == "unsafe"}
        films = {_film(self.assets[self.shots[n][0]]) for n in hit}
        self.unsafe = {n for n, (a, _) in enumerate(self.shots) if _film(self.assets[a]) in films}
        if films:
            log.warning("Unsafe footage dropped: %s", ", ".join(sorted(
                {str(self.assets[self.shots[n][0]].get("title") or self.shots[n][0]) for n in hit})))

    def usable(self) -> list[int]:
        return [n for n in range(len(self.shots)) if n not in self.unsafe and n not in self.twins
                and (not self.notes or (n in self.notes and self.notes[n]["flag"] not in ("text", "unclear")))]

    def suits(self, n: int, part: int) -> bool:
        """False when this moment shows a stranger while the part names a real person."""
        text = self.script["narration_segments"][part].get("text", "")
        return not wrong_face(text, self.names, self.notes.get(n, {}),
                              str(self.assets[self.shots[n][0]].get("title") or ""))

    def spare(self) -> list[int]:
        """Only when nothing better is left. Text and unsafe footage never come back."""
        return [n for n in range(len(self.shots)) if n not in self.unsafe
                and self.notes.get(n, {}).get("flag") != "text"]

    def menu(self, without: set[int] = frozenset()) -> dict[int, str]:
        out = {}
        for n in self.usable():
            if n in self.notes and n not in without:
                d, rec = self.notes[n], self.assets[self.shots[n][0]]
                out[n] = f'{d["see"]} | {d["era"]} | {d["score"]} | {str(rec.get("title", ""))[:40]}'
        return out


def arrange(plan: list[dict], assets: dict, script: dict, fmt: str, more=None) -> bool:
    """Re-plan the film shots of every segment in place: `assets` + matching `starts`.
    `more(words)` may fetch extra film for parts that nothing fits. Returns True when Gemini
    chose the shots (the opening is then chosen too)."""
    spec = formats.spec(fmt, script.get("style"))
    longest = max(p["slot"] / max(1, len(p["assets"])) for p in plan) + spec.get("crossfade", config.CROSSFADE)
    reel = Reel(assets, script, longest, config.STORYBOARD_FRAMES[fmt])
    reel.add(sorted((a for a, r in assets.items() if r["kind"] == "video"), key=lambda a: not assets[a].get("topic")))
    if not reel.shots:
        log.warning("No clean film moments found; keeping the fetch order")
        return False
    if len(reel.unsafe) == len(reel.shots) and not more:
        raise UnsafeFootage("all the footage found shows real suffering or nudity")
    for p in plan:
        p["film"] = sum(1 for a in p["assets"] if assets[a]["kind"] == "video")

    chosen: dict[int, list[int]] = {}
    menu = reel.menu()
    if menu:
        m = _match(script, plan, menu, opening=True)
        chosen = m["shots"]
        first = plan[0]["index"]
        chosen[first] = m["opening"] + [n for n in chosen.get(first, []) if n not in m["opening"]]
        weak = dict(list(m["weak"].items())[:config.STORYBOARD_SEARCHES[fmt]])
        found = [a for q in dict.fromkeys(weak.values()) for a in more(q)] if more and weak else []
        if found:
            reel.add(found)
            taken = {n for k, ns in chosen.items() if k not in weak for n in ns} | set(m["opening"])
            again = _match(script, [p for p in plan if p["index"] in weak], reel.menu(taken), opening=False)["shots"]
            for k, ns in again.items():
                keep = m["opening"] if k == first else []
                chosen[k] = keep + [n for n in ns if n not in keep] or chosen.get(k, [])

    allowed = set(reel.usable())
    if not reel.spare():
        raise UnsafeFootage("all the footage found shows real suffering or nudity")
    used: set[int] = set()
    for p in plan:                            # each moment once, no more than the part needs
        k = p["index"]
        chosen[k] = [n for n in chosen.get(k, []) if n in allowed and n not in used and reel.suits(n, k)][:p["film"]]
        used |= set(chosen[k])
    for i, p in enumerate(plan):              # fill what is missing: this part's own clips, then the rest
        own, k = set(p["assets"]), p["index"]
        while len(chosen[k]) < p["film"]:
            last = reel.shots[chosen[k][-1]][0] if chosen[k] else ""
            free = [n for n in allowed if n not in used]
            if not free:                      # everything shown once: another take, or a repeat from far away
                near = {n for q in plan[max(0, i - 2):i + 3] for n in chosen[q["index"]]}
                rest = [n for n in reel.spare() if n not in near] or reel.spare()
                free = [n for n in rest if n not in used] or [rest[(i * 7 + len(chosen[k])) % len(rest)]]

            def rank(n: int) -> tuple:
                a = reel.shots[n][0]
                return a == last, a not in own, not assets[a].get("topic"), -reel.notes.get(n, {}).get("score", 0), n
            n = min([n for n in free if reel.suits(n, k)] or free, key=rank)
            used.add(n)
            chosen[k].append(n)
        stills = [a for a in p["assets"] if assets[a]["kind"] != "video"]
        p["assets"] = [reel.shots[n][0] for n in chosen[k]] + stills
        p["starts"] = [reel.shots[n][1] for n in chosen[k]] + [None] * len(stills)
        p.pop("film", None)
        log.info("  part %d: %s", k, " / ".join(reel.notes.get(n, {}).get("see", "?")[:48] for n in chosen[k]))
    total = [n for ns in chosen.values() for n in ns]
    log.info("Storyboard: %d film shots, %d different moments, %d usable moments available",
             len(total), len(set(total)), len(allowed))
    return bool(reel.notes)
