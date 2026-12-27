"""Look through whole films before downloading anything, then fetch only the chosen seconds.

The Internet Archive publishes a small preview frame for every 30-60 seconds of its films.
Those frames (or a few frames grabbed directly from NASA / Wikimedia films) let the editor
choose from hundreds of moments:

1. search   films about the story, plus everyday film of the same years
2. survey   preview frames of each film, described by Gemini (scripts/storyboard.py)
3. match    moments to the narration; parts that nothing fits get another search
4. fetch    only the seconds that were chosen, starting where the scene is steady

Returns None when it cannot fill the video; fetch_archive then uses its clip-by-clip method.
"""
from __future__ import annotations

import math
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts import fetch_archive as fa  # noqa: E402
from scripts import formats  # noqa: E402
from scripts import storyboard as sb  # noqa: E402
from scripts.utils import before_film, download, ffmpeg_bin, get_logger, story_year  # noqa: E402

log = get_logger("scout")


def find_films(script: dict, fmt: str, f: "fa.Fetcher") -> list["fa.Candidate"]:
    """Films about the story (most often found first), then everyday film of the same years."""
    segs = script["narration_segments"]
    phrases = list(dict.fromkeys(q for q in script.get("search_queries", []) + [s.get("visual", "") for s in segs] if q))
    phrases = list(dict.fromkeys(phrases + [fa.simplify(q) for q in phrases if fa.simplify(q)]))[:config.SCOUT_QUERIES]
    jobs = [(p, q) for q in phrases for p in fa.provider_order(q, "video")]
    years = fa.era_years(script)
    said = [w for s in segs for w in re.findall(r"[a-z]{4,}", s.get("visual", "").lower()) if w not in fa._STOP]
    words = [w for w, _ in Counter(said).most_common(8)] + config.ERA_FILM_WORDS
    words = list(dict.fromkeys(words))[:12]
    if before_film(script):                  # streets and cars of the 1900s would be wrong here
        words = []

    def era(w: str) -> list:
        try:
            return fa.search_archive(w, "video", years)
        except Exception:
            return []
    with ThreadPoolExecutor(4) as ex:
        found = list(ex.map(lambda j: f.search(j[0], j[1], "video"), jobs))
        everyday = list(ex.map(era, words))
    hits, films = Counter(), {}
    for cands in found:
        for c in cands:
            hits[c.source_url] += 1
            films.setdefault(c.source_url, c)
    for u in script.get("true_films") or []:        # judged to show the subject itself: always looked through
        if u in films:
            hits[u] += 1000
    story = [films[u] for u, _ in hits.most_common(config.SCOUT_FILMS[fmt])]
    for c in story:
        c.extra["topic"] = True
    seen, extra = {c.source_url for c in story}, []
    for k in range(3):                       # one film per word and round: variety
        for cands in everyday:
            c = next((c for c in cands if c.source_url not in seen), None)
            if c and len(extra) < config.SCOUT_ERA_FILMS[fmt]:
                seen.add(c.source_url)
                extra.append(c)
    return story + extra


def previews(c: "fa.Candidate", want: int, stem: str) -> list[tuple[float, Path]]:
    """(second, small picture) pairs spread over the film."""
    dur = float(c.extra.get("duration") or 0)
    out: list[tuple[float, Path]] = []
    thumbs = [(t, u) for t, u in c.extra.get("thumbs", []) if t >= 8 and (not dur or t < dur - 12)]
    if thumbs:
        step = max(1.0, len(thumbs) / want)
        for t, url in [thumbs[int(i * step)] for i in range(min(want, len(thumbs)))]:
            p = config.CLIPS_DIR / f"{stem}_{int(t):05d}.jpg"
            if download(url, p, 2_000_000):
                out.append((float(t), p))
        return out
    dur = dur or fa.probe_duration(c.media_url, timeout=45)
    if dur < 6:
        return []
    c.extra["duration"] = dur
    n = max(1, min(config.SCOUT_GRABS, int(dur // 8)))
    for i in range(n):
        t = dur * (0.08 + 0.84 * (i + 0.5) / n)
        p = config.CLIPS_DIR / f"{stem}_{int(t):05d}.jpg"
        cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-rw_timeout", "20000000",
               "-user_agent", config.USER_AGENT, "-ss", f"{t:.1f}", "-i", c.media_url, "-frames:v", "1",
               "-vf", "scale=320:-2", str(p)]
        try:
            if subprocess.run(cmd, capture_output=True, timeout=40).returncode == 0 and p.exists():
                out.append((t, p))
        except subprocess.TimeoutExpired:
            break                            # slow host: use what we have
    return out


def steady_start(path: Path, need: float, at: float) -> float | None:
    """Where to start a shot of `need` seconds that shows the moment at `at`: bright enough all the
    way and with as few scene changes as possible (above all none in its first second)."""
    import cv2

    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or config.FPS
    step, every = 0.25, max(1, round(fps * 0.25))
    ok, looks, i = [], [], 0
    while cap.grab():
        if i % every == 0:
            good, frame = cap.retrieve()
            if not good:
                break
            g = cv2.cvtColor(cv2.resize(frame, (160, 120), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            ok.append(sb.frame_ok(g[10:110, 14:146]))
            s = cv2.resize(g, (32, 24), interpolation=cv2.INTER_AREA).astype("float32")
            looks.append((s - s.mean()) / (s.std() + 1e-6))
        i += 1
    cap.release()
    n = math.ceil(need / step)
    cut = [False] + [float((a * b).mean()) < 0.55 for a, b in zip(looks, looks[1:])]
    best = None
    for s in range(0, len(ok) - n + 1):
        if s * step > at + 0.5:
            break
        window = cut[s + 1:s + n]
        if not all(ok[s:s + n]):
            continue
        cost = sum(window) + 2 * sum(window[:4]) + abs(at - 0.75 - s * step) * 0.05
        if best is None or cost < best[0]:
            best = (cost, s * step)
    return best[1] if best else None


class Scout(sb.Reel):
    """A Reel whose moments are still in the archive; `assets` holds one record per film."""

    def __init__(self, script: dict, f: "fa.Fetcher", seconds: float) -> None:
        super().__init__({}, script, seconds, 10_000)
        self.f, self.films = f, {}

    def survey(self, films: list["fa.Candidate"], per_film: int) -> None:
        films = [c for c in films if c.ident not in self.films]
        config.CLIPS_DIR.mkdir(parents=True, exist_ok=True)

        def one(c):
            try:
                c.media_url = c.media_url or fa.RESOLVERS[c.provider](c)
                return (c, previews(c, per_film, f"look_{c.ident}")) if c.media_url and c.license else (c, [])
            except Exception as exc:
                log.warning("Could not look through %s: %s", c.title[:50], str(exc)[:100])
                return c, []
        with ThreadPoolExecutor(6) as ex:
            looked = list(ex.map(one, films))
        import cv2

        new: dict[int, Path] = {}
        for c, frames in looked:
            self.films[c.ident] = c
            self.assets[c.ident] = {**asdict(c), "topic": bool(c.extra.get("topic"))}
            seen = self._looks.setdefault(sb._name(self.assets[c.ident]), [])
            for t, p in frames:
                g = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
                look = sb._look(p)
                if g is None or look is None or not sb.frame_ok(cv2.resize(g, (160, 120))[10:110, 14:146]):
                    continue
                n = len(self.shots)
                self.shots.append((c.ident, t))
                if any(float((look * s).mean()) > config.SAME_SCENE for s in seen):
                    self.twins.add(n)
                    continue
                seen.append(look)
                new[n] = p
        if new:
            self.notes.update(sb._describe(new, self.script, config.SCOUT_BATCH))
        self._drop_unsafe()
        log.info("Looked through %d films: %d moments, %d usable so far", sum(1 for _, x in looked if x),
                 sum(len(x) for _, x in looked), len(self.usable()))

    def get(self, n: int, seconds: float) -> tuple[str, float] | None:
        """Download just this moment: (asset id, start inside the clip)."""
        ident, t = self.shots[n]
        c, lead = self.films[ident], 2.0
        dur = float(c.extra.get("duration") or 0)
        at = max(0.0, t - lead)
        length = seconds + lead + 2.5
        if dur:
            at = max(0.0, min(at, dur - length))
            length = min(length, dur)
        key = f"{ident}t{int(t)}"
        dest = config.MEDIA_DIR / f"{c.provider}_{key}.mp4"
        if not fa._remote_trim(c.media_url, dest, dur, start=at, seconds=length):
            return None
        s = steady_start(dest, seconds, t - at)
        if s is None:
            dest.unlink(missing_ok=True)
            return None
        rec = {**asdict(c), "id": key, "topic": bool(c.extra.get("topic")), "see": self.notes.get(n, {}).get("see", "")}
        rec["extra"] = {k: v for k, v in rec["extra"].items() if k not in ("thumbs", "text")}
        return self.f._add(rec, dest, rec["topic"]), s


def _far_in_time(title: str, script: dict) -> bool:
    """The title's own year is more than 30 years from the story (an older building, a modern copy).
    For stories older than film, prints and photos made up to 1930 are fine."""
    y0 = story_year(script)
    years = [int(y) for y in re.findall(r"(?<!\d)(1\d\d\d|20\d\d)(?!\d)", title)]
    if y0 and years and before_film(script):
        return min(years) > 1930
    return bool(y0 and years and min(abs(y - y0) for y in years) > 30)


def photo_fits(path: Path, title: str, text: str, script: dict) -> str:
    """What the photo shows, or "" when Gemini finds it wrong for these words (or cannot look)."""
    from google.genai import types

    from scripts.vision import _preview

    d = sb._call([
        f'A history documentary, "{script.get("title", "")}" ({script.get("year", "")}), may show this photo while '
        f'these words are spoken:\n"{text}"\nThe archive calls the photo: "{title}".\n'
        "Would a careful editor use it? Answer no when it shows a known person, event, place or product the words "
        "are not about, " + ("when it shows modern life (a painting or print made later is fine), " if before_film(script)
           else "when it is clearly from other years or modern, ") + "when it is mostly text or a document, "
        "unclear, or shows suffering or nudity.\n"
        'Return ONLY JSON: {"photo": [{"see": "6-14 plain words", "fit": 0-10, "use": true or false}]}',
        types.Part.from_bytes(data=_preview(path), mime_type="image/jpeg")], "photo", cheap_first=True)
    got = ((d or {}).get("photo") or [{}])[0]
    good = isinstance(got, dict) and got.get("use") is True and (sb._ints(got.get("fit"), 11) or [0])[0] >= 7
    return str(got.get("see") or "photo")[:140] if good else ""


def _photo(scout: Scout, query: str, need: int, part: int, tag: str) -> str | None:
    """One period photo whose title shares `need` words with the query, checked by Gemini."""
    tries = 0
    for provider in fa.provider_order(query, "image"):
        for c in scout.f.search(provider, query, "image"):
            if tries >= 3 or scout.f.out_of_time:
                return None
            if (c.ident in scout.f.tried or not fa.relevant(query, c.title, need=need)
                    or _far_in_time(c.title, scout.script)):
                continue
            scout.f.tried.add(c.ident)
            tries += 1
            path = fa.materialize(c, f"{c.provider}_{c.ident}")
            see = photo_fits(path, c.title, scout.script["narration_segments"][part].get("text", ""),
                             scout.script) if path else ""
            if not see:
                continue
            log.info("  part %d: photo of %s: %s [%s]", part, tag, c.title[:60], c.license[:30])
            return scout.f._add({**asdict(c), "id": c.ident, "see": see}, path, True)
    return None


def add_photos(scout: Scout, script: dict, plan: list[dict], weak: dict[int, str], fmt: str) -> int:
    """Swap a few film shots for photos: real people when they are named, then parts no film fits."""
    old = before_film(script)
    left = math.ceil(sum(p["shots"] for p in plan) * (config.OLD_STILL_SHARE if old else config.MAX_STILL_SHARE[fmt]))
    segs, added = script["narration_segments"], 0
    jobs, seen = [], set()
    for p in plan:
        text = segs[p["index"]].get("text", "")
        for name in sb.full_names(text):
            if name not in seen:
                seen.add(name)
                jobs.append((p, name, 9, int(text.index(name) / len(text) * p["shots"]), name))
    jobs += [(p, segs[p["index"]].get("visual", ""), 2, p["shots"] - 1, "the scene") for p in plan if p["index"] in weak or old]
    if old:                                   # more pictures: the middle of every part, and the story's own searches
        extra = script.get("search_queries") or []
        topics = [t for t in (re.sub(r"\(.*?\)", "", str(t)).strip() for t in script.get("wikipedia_topics") or []) if t]
        if topics:                            # paintings and prints of the subject itself come first
            jobs = [(p, topics[i % len(topics)], 2, p["shots"] // 2, "the subject") for i, p in enumerate(plan[1:])] + jobs
        jobs += [(p, segs[p["index"]].get("visual", ""), 1, p["shots"] // 2, "the scene") for p in plan if p["shots"] > 2]
        jobs += [(p, q, 2, 0, "the story") for p, q in zip(plan[1:], extra)]
    for p, query, need, at, tag in jobs:
        if added >= left:
            break
        at = max(at, 1 if p is plan[0] else 0)        # the opening shot is always film
        if not query or at >= p["shots"] or p["starts"][at] is None:
            continue
        a = None
        for q in dict.fromkeys([query] if need == 9 else [query, fa.simplify(query)]):
            a = a or (_photo(scout, q, need, p["index"], tag) if q else None)
        if a:
            p["assets"][at], p["starts"][at] = a, None
            added += 1
    return added


def choose(scout: Scout, script: dict, plan: list[dict], fmt: str, again) -> tuple[dict[int, list[int]], dict[int, str]]:
    """Moments for every part, in small groups of parts; weak parts get new films once.
    Also returns the parts that still have no fitting film."""
    chosen: dict[int, list[int]] = {}
    weak: dict[int, str] = {}
    used: set[int] = set()

    def match(parts: list[dict], opening: bool) -> None:
        for i in range(0, len(parts), config.SCOUT_PARTS):
            group = parts[i:i + config.SCOUT_PARTS]
            m = sb._match(script, group, scout.menu(used), opening=opening and i == 0)
            weak.update(m["weak"])
            for p in group:
                k = p["index"]
                ns = m["shots"].get(k, [])
                if opening and i == 0 and p is group[0]:
                    ns = m["opening"] + [n for n in ns if n not in m["opening"]]
                ns = [n for n in ns if n not in used and scout.suits(n, k)][:p["film"]]
                if ns or k not in chosen:
                    chosen[k] = ns
                used.update(chosen[k])
    match(plan, opening=True)
    todo = dict(list(weak.items())[:config.STORYBOARD_SEARCHES[fmt]])
    if todo:
        films = again(list(dict.fromkeys(todo.values())))
        if films:
            scout.survey(films, config.SCOUT_LOOKS[fmt])
            redo = [p for p in plan if p["index"] in todo]
            lead = plan[0]["index"]
            for p in redo:                   # their moments go back into the pool, except the opening
                used -= set(chosen[p["index"]][1 if p["index"] == lead else 0:])
            head = chosen[lead][:1] if lead in todo else []
            for k in todo:
                weak.pop(k)
            match(redo, opening=False)
            if head:
                chosen[lead] = (head + [n for n in chosen[lead] if n not in head])[:plan[0]["film"]]
                used.update(chosen[lead])
    return chosen, weak


def film_plan(script: dict, fmt: str, slots: list[float], f: "fa.Fetcher") -> list[dict] | None:
    """The whole picture track from archival film, or None when it cannot be filled."""
    if not config.SCOUT or not config.GEMINI_API_KEY:
        return None
    spec = formats.spec(fmt, script.get("style"))
    fade = spec.get("crossfade", config.CROSSFADE)
    plan = []
    for i, slot in enumerate(slots):
        n = max(1, math.ceil(slot / spec["shot_max"]))
        plan.append({"index": i, "slot": round(slot, 3), "shots": n, "film": n, "assets": [], "starts": []})
    total = sum(p["shots"] for p in plan)
    scout = Scout(script, f, max(p["slot"] / p["shots"] for p in plan) + fade)
    scout.survey(find_films(script, fmt, f), config.SCOUT_LOOKS[fmt])
    if len(scout.usable()) < total * config.SCOUT_MIN_CHOICE:
        log.info("Only %d usable moments for %d shots; using the clip-by-clip method", len(scout.usable()), total)
        return None

    def again(searches: list[str]) -> list:
        years, out = fa.era_years(script), []
        for q in searches:
            same_years = []
            try:
                same_years = fa.search_archive(q, "video", years)
            except Exception:
                pass
            anywhere = [c for p in fa.provider_order(q, "video") for c in f.search(p, q, "video")]
            out += [c for c in same_years if c.ident not in scout.films][:2]
            out += [c for c in anywhere if c.ident not in scout.films][:2]
        return list({c.source_url: c for c in out}.values())

    chosen, weak = choose(scout, script, plan, fmt, again)
    if sum(len(v) for v in chosen.values()) < total * 0.6:
        log.info("The editor filled only %d of %d shots; using the clip-by-clip method",
                 sum(len(v) for v in chosen.values()), total)
        return None

    # download the chosen seconds; replace the ones that turn out dark, blank or unreachable
    allowed, used = set(scout.usable()), {n for ns in chosen.values() for n in ns}
    want = {p["index"]: p["slot"] / p["shots"] + fade + 0.3 for p in plan}
    got: dict[int, tuple[str, float]] = {}
    failed: Counter = Counter()

    def fetch(job: tuple[int, int]) -> None:
        k, n = job
        r = scout.get(n, want[k])
        if r:
            got[n] = r
        else:
            failed[scout.shots[n][0]] += 1
    for _ in range(4):
        for p in plan:
            k = p["index"]
            while len(chosen[k]) < p["shots"]:
                near = {scout.shots[n][0] for n in chosen[k]}
                free = [n for n in allowed if n not in used and failed[scout.shots[n][0]] < 3 and scout.suits(n, k)]
                if not free:
                    break
                n = min(free, key=lambda n: (scout.shots[n][0] not in near, not scout.assets[scout.shots[n][0]]["topic"],
                                             -scout.notes.get(n, {}).get("score", 0), n))
                used.add(n)
                chosen[k].append(n)
        jobs = [(k, n) for k, ns in chosen.items() for n in ns if n not in got]
        if not jobs:
            break
        with ThreadPoolExecutor(config.SCOUT_DOWNLOADS) as ex:
            list(ex.map(fetch, jobs))
        for k in chosen:
            chosen[k] = [n for n in chosen[k] if n in got]
    pool = [n for ns in chosen.values() for n in ns]
    if len(pool) < total * 0.85:
        log.info("Only %d of %d shots could be downloaded; using the clip-by-clip method", len(pool), total)
        return None
    for i, p in enumerate(plan):
        k, turn = p["index"], 0
        while len(chosen[k]) < p["shots"]:   # last resort: a shot from far away in the video
            fair = [n for n in pool if scout.suits(n, k)] or pool
            chosen[k].append(fair[(i * 7 + len(fair) // 2 + turn) % len(fair)])
            turn += 1
        p["assets"] = [got[n][0] for n in chosen[k]]
        p["starts"] = [got[n][1] for n in chosen[k]]
        p.pop("film", None)
        log.info("  part %d: %s", k, " / ".join(scout.notes.get(n, {}).get("see", "?")[:60] for n in chosen[k]))
    try:
        photos = add_photos(scout, script, plan, weak, fmt)
    except Exception as exc:              # photos are an extra, never a reason to lose the video
        log.warning("Photos skipped: %s", str(exc)[:150])
        photos = 0
    log.info("%d photo(s) added", photos)
    log.info("Picture track: %d shots from %d films, %d different moments, chosen from %d", total,
             len({scout.shots[n][0] for n in pool}), len(set(pool)), len(allowed))
    return plan
