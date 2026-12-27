"""Find and download public-domain / open-license archival media for each segment.

Sources (all free JSON APIs, no keys needed):
    Wikimedia Commons, NASA Image and Video Library, Internet Archive, Library of Congress.

Every downloaded item has a verified license (public domain, CC0, CC BY; CC BY-SA only
when ALLOW_CC_BY_SA=true). Items without a clear license are skipped. Credits for the
items actually used go to output/credits.txt and temp/media/manifest.json.
"""
from __future__ import annotations

import argparse
import hashlib
import math
import re
import time
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import quote, urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts import formats  # noqa: E402
from scripts.utils import (  # noqa: E402
    before_film, blocked_terms_in, story_year, download, ffmpeg_bin, get_json, get_logger, has_video_stream, host_blocked,
    probe_duration, read_json, sensitive_footage, strip_html, write_json,
)

log = get_logger("fetch")


@dataclass
class Candidate:
    provider: str
    kind: str                 # "image" | "video"
    title: str
    source_url: str           # human-facing landing page (for credits)
    license: str
    author: str = ""
    media_url: str = ""       # direct file URL (may be resolved lazily)
    extra: dict = field(default_factory=dict)

    @property
    def ident(self) -> str:
        return hashlib.sha1(f"{self.provider}:{self.source_url}:{self.kind}".encode()).hexdigest()[:12]


# ---------------------------------------------------------------------------
# License helpers
# ---------------------------------------------------------------------------
def classify_license(code: str, short: str = "") -> str | None:
    """Return a display label if the license is acceptable, else None."""
    c, s = (code or "").lower().strip(), (short or "").lower().strip()
    both = f"{c} {s}"
    if re.search(r"\b(nc|nd)\b|non-?commercial|no-?deriv|fair use|non-?free|all rights reserved", both):
        return None
    if (c.startswith("pd") or "public domain" in both or s.startswith("pd")
            or "cc0" in both or "no restrictions" in both or "no known copyright" in both):
        return short or "Public domain"
    if "by-sa" in both or "cc by-sa" in both:
        return (short or code.upper()) if config.ALLOW_CC_BY_SA else None
    if c.startswith("cc-by") or s.startswith("cc by") or s.startswith("cc-by"):
        return (short or code.upper()) if config.ALLOW_CC_BY else None
    return None


def classify_license_url(url: str) -> str | None:
    u = (url or "").lower()
    if not u:
        return None
    if "/by-nc" in u or "/by-nd" in u or "-nc" in u or "-nd" in u:
        return None
    if "publicdomain/zero" in u:
        return "CC0 1.0"
    if "publicdomain" in u:
        return "Public Domain"
    m = re.search(r"/licenses/(by(?:-sa)?)/([\d.]+)", u)
    if m:
        kind, ver = m.groups()
        if kind == "by-sa" and not config.ALLOW_CC_BY_SA:
            return None
        if kind == "by" and not config.ALLOW_CC_BY:
            return None
        return f"CC {kind.upper()} {ver}"
    return None


_STOP = {"the", "and", "from", "with", "of", "in", "on", "a", "an", "at", "to", "for", "by",
         "seen", "view", "old", "vintage", "film", "footage", "photo", "early", "first"}


def relevant(query: str, *texts: str, need: int = 1) -> bool:
    """True if the result shares at least `need` meaningful words with the query
    (stops loose full-text matches like an unrelated 1940 film for 'Earth from Apollo')."""
    words = {w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 2 and w not in _STOP}
    if not words:
        return True
    hay = " ".join(t for t in texts if t).lower()
    return sum(1 for w in words if re.search(rf"\b{re.escape(w)}", hay)) >= min(need, len(words))


def simplify(query: str) -> str:
    """'1960s kitchen of the future' -> 'kitchen future' (years and filler removed)."""
    words = [w for w in re.findall(r"[A-Za-z0-9']+", query)
             if not re.fullmatch(r"(19|20)\d\d'?s?|\d+s?", w) and w.lower() not in _STOP]
    simple = " ".join(words[:3])
    return simple if simple.lower() != query.lower() else ""


def _clean_title(t: str) -> str:
    t = re.sub(r"^File:", "", t or "")
    t = re.sub(r"\.(jpe?g|png|tiff?|gif|webm|ogv|mp4|webp)$", "", t, flags=re.I)
    return re.sub(r"\s+", " ", t.replace("_", " ")).strip()[:160]


# ---------------------------------------------------------------------------
# Wikimedia Commons
# ---------------------------------------------------------------------------
def search_wikimedia(query: str, kind: str) -> list[Candidate]:
    params = {
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrnamespace": "6",
        "gsrsearch": f"{query} filetype:{'bitmap haslicense:unrestricted' if kind == 'image' else 'video'}",
        "gsrlimit": str(config.SEARCH_RESULTS_PER_QUERY),
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
        "iiextmetadatafilter": "LicenseShortName|License|Artist|Credit|Restrictions|ImageDescription|Categories",
    }
    if kind == "image":
        params["iiurlwidth"] = str(config.WIKIMEDIA_THUMB_WIDTH)
    for wait in (4, 10, 0):
        data = get_json(config.WIKIMEDIA_API_URL, params)
        if (data and not data.get("error")) or host_blocked(config.WIKIMEDIA_API_URL):
            break
        time.sleep(wait)                      # "search is too busy": that is not "nothing found"
    pages = (data or {}).get("query", {}).get("pages", [])
    out = []
    for p in sorted(pages, key=lambda x: x.get("index", 999)):
        info = (p.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = classify_license(meta.get("License", {}).get("value", ""),
                               meta.get("LicenseShortName", {}).get("value", ""))
        title = _clean_title(p.get("title", ""))
        if not lic or blocked_terms_in(title) or sensitive_footage(
                title, *(strip_html(meta.get(k, {}).get("value", "")) for k in ("ImageDescription", "Categories"))):
            continue
        if kind == "image":
            if info.get("mime") in ("image/gif", "image/svg+xml"):
                continue
            if min(info.get("width", 0), info.get("height", 0)) < config.MIN_IMAGE_SIDE:
                continue
        url = info.get("thumburl") if kind == "image" else info.get("url")
        url = url or info.get("url")
        if not url:
            continue
        out.append(Candidate(
            provider="wikimedia", kind=kind, title=title,
            source_url=info.get("descriptionurl", ""), license=lic,
            author=strip_html(meta.get("Artist", {}).get("value", ""))[:120],
            media_url=url,
        ))
    return out


# ---------------------------------------------------------------------------
# NASA Image and Video Library
# ---------------------------------------------------------------------------
_COPYRIGHT_RE = re.compile(r"©|\bcopyright(ed)?\b(?! ?free)|all rights reserved", re.I)


def search_nasa(query: str, kind: str) -> list[Candidate]:
    params = {"q": query, "media_type": kind, "year_end": str(config.NASA_YEAR_END)}
    data = get_json(config.NASA_SEARCH_URL, params)
    items = (data or {}).get("collection", {}).get("items", [])
    out = []
    for item in items[: config.SEARCH_RESULTS_PER_QUERY]:
        d = (item.get("data") or [{}])[0]
        nasa_id, title = d.get("nasa_id"), d.get("title", "")
        text = " ".join(str(d.get(k, "")) for k in ("description", "photographer", "secondary_creator"))
        if not nasa_id or _COPYRIGHT_RE.search(text) or blocked_terms_in(title) or sensitive_footage(title, text):
            continue
        if not relevant(query, title, " ".join(d.get("keywords") or []), str(d.get("description", ""))[:400]):
            continue
        out.append(Candidate(
            provider="nasa", kind=kind, title=title[:160],
            source_url=config.NASA_DETAILS_URL.format(nasa_id=quote(nasa_id)),
            license="Public domain (NASA media, not copyrighted in the US)",
            author=d.get("center") or "NASA", extra={"nasa_id": nasa_id},
        ))
    return out


def resolve_nasa(c: Candidate) -> str:
    data = get_json(config.NASA_ASSET_URL.format(nasa_id=quote(c.extra["nasa_id"])))
    hrefs = [i.get("href", "") for i in (data or {}).get("collection", {}).get("items", [])]
    prefs = (["~large.jpg", "~orig.jpg", "~medium.jpg"] if c.kind == "image"
             else ["~medium.mp4", "~large.mp4", "~orig.mp4", "~small.mp4", ".mp4"])
    for suffix in prefs:
        for h in hrefs:
            if h.lower().endswith(suffix):
                return h.replace("http://", "https://").replace(" ", "%20")
    return ""


# ---------------------------------------------------------------------------
# Internet Archive (Prelinger, newsreels, 78s ...)
# ---------------------------------------------------------------------------
def _archive_query(query: str, kind: str, trusted: bool, years: tuple[int, int] | None = None) -> list[dict]:
    mediatype = "movies" if kind == "video" else "image"
    q = f"({query}) AND mediatype:{mediatype}"
    if years:
        q += f" AND year:[{years[0]} TO {years[1]}] AND licenseurl:*"
    if trusted:
        space = any(k in query.lower() for k in config.SPACE_KEYWORDS)
        cols = [c for c in (config.ARCHIVE_IMAGE_COLLECTIONS if kind == "image" else config.ARCHIVE_TRUSTED_COLLECTIONS)
                if space or c != "nasa"]
        q += " AND collection:(" + " OR ".join(cols) + ")"
    else:
        q += " AND licenseurl:*creativecommons*"
    if kind == "image":
        q += " AND -title:(" + " OR ".join(config.ARCHIVE_IMAGE_EXCLUDE) + ")"
    params = [("q", q), ("rows", str(config.SEARCH_RESULTS_PER_QUERY)), ("output", "json")]
    params += [("fl[]", f) for f in ("identifier", "title", "licenseurl", "creator", "year", "subject",
                                          "description", "collection")]
    data = get_json(config.ARCHIVE_SEARCH_URL, params)
    return (data or {}).get("response", {}).get("docs", [])


def _first(v) -> str:
    if isinstance(v, list):
        return ", ".join(map(str, v))
    return str(v or "")


def search_archive(query: str, kind: str, years: tuple[int, int] | None = None) -> list[Candidate]:
    """Trusted public-domain collections first; open search (licence-checked) as fallback.
    Items in trusted collections still need a clear licence on the item itself, checked
    again when resolving."""
    docs = _archive_query(query, kind, trusted=True, years=years)
    if not years and len(docs) < 3 and kind == "video" and config.ARCHIVE_OPEN_VIDEO_SEARCH:
        seen = {d.get("identifier") for d in docs}
        docs += [d for d in _archive_query(query, kind, trusted=False) if d.get("identifier") not in seen]
    out = []
    for doc in docs:
        ident = str(doc.get("identifier") or "")
        title = _first(doc.get("title"))
        lic = classify_license_url(_first(doc.get("licenseurl")))
        if not ident or ident.lower().startswith(("youtube-", "youtube_")) or "youtube" in title.lower():
            continue  # re-uploads of channel videos: Content ID risk
        try:
            year = int(str(doc.get("year") or "0")[:4])
        except ValueError:
            year = 0
        if (year >= 2000 and not re.search(r"\b19\d\d", title)) or re.search(r"\b20\d\d\b", title):
            continue  # modern uploads / modern footage, not archival material
        cols = doc.get("collection") or []
        if kind == "video" and 1978 <= year < 2000 and not config.ARCHIVE_MODERN_OK & set([cols] if isinstance(cols, str) else cols):
            continue  # too recent for its public-domain label to be trusted
        if sensitive_footage(title, _first(doc.get("subject")), _first(doc.get("description"))):
            log.info("  - skipped sensitive footage: %s", title[:60])
            continue
        if blocked_terms_in(title) or not relevant(query, title, _first(doc.get("subject")),
                                                   _first(doc.get("description"))[:800]):
            continue
        if kind == "image" and re.search(r"\b(" + "|".join(config.ARCHIVE_IMAGE_EXCLUDE) + r")\b", title, re.I):
            continue
        out.append(Candidate(
            provider="archive", kind=kind, title=title[:160],
            source_url=config.ARCHIVE_DETAILS_URL.format(identifier=ident),
            license=f"{lic} ({_first(doc.get('licenseurl'))})" if lic else "",
            author=_first(doc.get("creator"))[:120],
            extra={"identifier": ident, "text": " ".join(
                [title, _first(doc.get("subject")), _first(doc.get("description"))[:800]])},
        ))
    return out


_IA_VIDEO_FORMATS = ["h.264", "h.264 ia", "512kb mpeg4", "mpeg4", "h.264 hd"]


def _ia_length(v) -> float:
    try:
        if isinstance(v, str) and ":" in v:
            parts = [float(x) for x in v.split(":")]
            return sum(p * 60 ** i for i, p in enumerate(reversed(parts)))
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def resolve_archive(c: Candidate) -> str:
    ident = c.extra["identifier"]
    data = get_json(config.ARCHIVE_METADATA_URL.format(identifier=ident))
    if not data:
        return ""
    meta = data.get("metadata") or {}
    lic_url = _first(meta.get("licenseurl"))
    meta_lic = classify_license_url(lic_url)
    if not meta_lic:
        return ""  # licence must be confirmed on the item itself
    c.license = f"{meta_lic} ({lic_url})"
    files = data.get("files", [])
    best = None
    if c.kind == "video":
        for fmt in _IA_VIDEO_FORMATS:
            for f in files:
                if str(f.get("format", "")).lower() == fmt and f.get("name", "").lower().endswith(".mp4"):
                    best = f
                    break
            if best:
                break
        if best:
            c.extra["duration"] = _ia_length(best.get("length"))
            # one small preview frame per 30-60 s of film; the number in the name is the second
            base = f"https://{data['server']}{data['dir']}/" if data.get("server") and data.get("dir") else \
                config.ARCHIVE_DOWNLOAD_URL.format(identifier=ident, filename="")
            stem = re.escape(best["name"].rsplit("/", 1)[-1][:-4])
            found = [(re.search(rf"\.thumbs/{stem}_(\d{{6}})\.jpg$", str(f.get("name", ""))), f) for f in files]
            c.extra["thumbs"] = sorted((int(m.group(1)), base + quote(f["name"])) for m, f in found if m)
    else:
        jpgs = [f for f in files if str(f.get("format", "")).upper() == "JPEG"
                and not f.get("name", "").endswith("_thumb.jpg")
                and int(f.get("size") or 0) < config.MAX_IMAGE_BYTES]
        best = max(jpgs, key=lambda f: int(f.get("size") or 0), default=None)
    if not best:
        return ""
    return config.ARCHIVE_DOWNLOAD_URL.format(identifier=ident, filename=quote(best["name"]))


# ---------------------------------------------------------------------------
# Library of Congress (photos)
# ---------------------------------------------------------------------------
_LOC_OK = re.compile(r"no known restrictions|no known copyright|public domain|no restrictions", re.I)


def _loc_best_image(urls: list[str]) -> str:
    best, best_w = "", -1
    for u in urls or []:
        if not isinstance(u, str) or not u:
            continue
        frag = parse_qs(urlparse(u).fragment)
        w = int((frag.get("w") or ["0"])[0] or 0)
        if w > best_w:
            best, best_w = u, w
    return best.split("#")[0].replace("http://", "https://")


def search_loc(query: str, kind: str) -> list[Candidate]:
    if kind != "image":
        return []
    params = {"q": query, "fo": "json", "c": str(config.SEARCH_RESULTS_PER_QUERY),
              "dates": config.LOC_DATES}
    data = get_json(config.LOC_SEARCH_URL, params)
    out = []
    for r in (data or {}).get("results", []):
        title = r.get("title", "")
        item_url = (r.get("id") or r.get("url") or "").replace("http://", "https://")
        if not item_url or not r.get("image_url") or r.get("access_restricted") or blocked_terms_in(title) \
                or sensitive_footage(title, r.get("description"), r.get("subject")):
            continue
        out.append(Candidate(
            provider="loc", kind="image", title=str(title)[:160], source_url=item_url,
            license="", extra={"item_url": item_url},
        ))
    return out


def resolve_loc(c: Candidate) -> str:
    data = get_json(c.extra["item_url"], {"fo": "json"})
    item = (data or {}).get("item", {})
    rights = item.get("rights_advisory") or item.get("rights") or ""
    if isinstance(rights, list):
        rights = " ".join(map(str, rights))
    if not _LOC_OK.search(str(rights)):
        return ""
    c.license = f"Library of Congress: {strip_html(str(rights))[:120]}"
    creators = item.get("contributor_names") or item.get("creators") or []
    if isinstance(creators, list) and creators:
        c.author = str(creators[0] if isinstance(creators[0], str) else creators[0].get("title", ""))[:120]
    urls = list(item.get("image_url") or [])
    for res in (data or {}).get("resources", []) or []:
        if isinstance(res, dict) and res.get("image"):
            urls.append(res["image"])
    return _loc_best_image(urls)


SEARCHERS = {"wikimedia": search_wikimedia, "nasa": search_nasa,
             "archive": search_archive, "loc": search_loc}
RESOLVERS = {"nasa": resolve_nasa, "archive": resolve_archive, "loc": resolve_loc}
VIDEO_PROVIDERS = {"archive", "wikimedia", "nasa"}


# ---------------------------------------------------------------------------
# Download + normalise
# ---------------------------------------------------------------------------
def _normalise_image(src: Path, dest: Path) -> bool:
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = 300_000_000
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("I;16", "I;16B", "I;16L", "I"):
                im = im.point(lambda x: x * (1 / 256)).convert("L")
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, (20, 18, 16))
                bg.paste(im, mask=im.split()[-1])
                im = bg
            im = im.convert("RGB")
            if min(im.size) < config.MIN_IMAGE_SIDE:
                return False
            if max(im.size) > 4000:
                im.thumbnail((4000, 4000), Image.LANCZOS)
            im.save(dest, "JPEG", quality=92)
        return True
    except Exception as exc:
        log.info("Unreadable image skipped (%s)", exc)
        return False
    finally:
        if src != dest:
            src.unlink(missing_ok=True)


def _remote_trim(url: str, dest: Path, known_duration: float = 0.0, at: float = 0.2,
                 start: float | None = None, seconds: float = 0.0) -> bool:
    """Grab a short silent clip from a remote film without downloading all of it.
    at: where to start, as a fraction of the film's length (or `start`, in seconds)."""
    dur = known_duration or probe_duration(url, timeout=45)
    clip = seconds or config.VIDEO_CLIP_SECONDS
    if dur and dur < 3:
        return False
    # skip title cards / leaders: start ~20% in
    if start is None:
        start = max(0.0, min(dur * at, dur - clip - 1)) if dur else 5.0
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
           "-rw_timeout", "30000000", "-user_agent", config.USER_AGENT,
           "-ss", f"{start:.2f}", "-i", url, "-t", f"{clip:.2f}", "-an",
           "-vf", "scale='min(1920,iw)':-2,fps=30,format=yuv420p",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(dest)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=config.REMOTE_TRIM_TIMEOUT)
    except subprocess.TimeoutExpired:
        log.info("Remote clip timed out: %s", url[:100])
        dest.unlink(missing_ok=True)
        return False
    if proc.returncode != 0 or not dest.exists() or not has_video_stream(dest):
        dest.unlink(missing_ok=True)
        return False
    if probe_duration(dest) < 2.0:
        dest.unlink(missing_ok=True)
        return False
    return True


def materialize(c: Candidate, stem: str) -> Path | None:
    if not c.media_url and c.provider in RESOLVERS:
        c.media_url = RESOLVERS[c.provider](c)
    if not c.media_url or not c.license:
        return None
    if c.kind == "image":
        raw = config.MEDIA_DIR / f"{stem}.download"
        dest = config.MEDIA_DIR / f"{stem}.jpg"
        if download(c.media_url, raw, config.MAX_IMAGE_BYTES) and _normalise_image(raw, dest):
            return dest
        return None
    dest = config.MEDIA_DIR / f"{stem}.mp4"
    return dest if _remote_trim(c.media_url, dest, float(c.extra.get("duration") or 0)) else None


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------
def segment_slots(script: dict) -> list[float]:
    """Seconds of screen time per segment (from voice timing, or estimated)."""
    timing = read_json(config.TIMING_FILE)
    segs = script["narration_segments"]
    if timing and len(timing.get("segments", [])) == len(segs):
        t = timing["segments"]
        slots = [t[i + 1]["start"] - t[i]["start"] for i in range(len(t) - 1)]
        slots.append(t[-1]["end"] - t[-1]["start"] + config.OUTRO_PAD)
        return slots
    return [len(s["text"].split()) / 2.6 + config.SEGMENT_GAP for s in segs]


def provider_order(query: str, kind: str) -> list[str]:
    q = query.lower()
    space = any(k in q for k in config.SPACE_KEYWORDS)
    if kind == "video":
        order = list(config.VIDEO_PROVIDER_ORDER)
    else:
        order = list(config.PROVIDER_ORDER)
    if space:
        order = ["nasa"] + [p for p in order if p != "nasa"]
    return [p for p in order if kind == "image" or p in VIDEO_PROVIDERS]


class Fetcher:
    def __init__(self) -> None:
        self.cache: dict[tuple, list[Candidate]] = {}
        self.tried: set[str] = set()
        self.assets: dict[str, dict] = {}     # id -> asset record
        self.videos = 0
        self.deadline = time.monotonic() + config.FETCH_BUDGET_SECONDS

    @property
    def out_of_time(self) -> bool:
        return time.monotonic() > self.deadline

    def search(self, provider: str, query: str, kind: str) -> list[Candidate]:
        key = (provider, query.lower(), kind)
        if key not in self.cache:
            try:
                self.cache[key] = SEARCHERS[provider](query, kind)
            except Exception as exc:  # a provider outage must never kill the run
                log.warning("%s search failed for %r: %s", provider, query, exc)
                self.cache[key] = []
            log.info("  %-9s %-5s %-38r -> %d licensed hits", provider, kind, query[:38], len(self.cache[key]))
        return self.cache[key]

    def take(self, query: str, kind: str, want: int) -> list[str]:
        got: list[str] = []
        if self.out_of_time:
            return got
        for provider in provider_order(query, kind):
            for c in self.search(provider, query, kind):
                if len(got) >= want or self.out_of_time:
                    return got
                if c.ident in self.tried:
                    continue
                self.tried.add(c.ident)
                path = materialize(c, f"{c.provider}_{c.ident}")
                if path:
                    rec = asdict(c)
                    rec["id"] = c.ident
                    got.append(self._add(rec, path, True))
                    log.info("    + %s [%s] %s", c.kind, c.license[:30], c.title[:60])
            if len(got) >= want:
                break
        return got


    def _add(self, rec: dict, path: Path, topic: bool) -> str:
        rec.update(file=str(path.relative_to(config.ROOT)).replace("\\", "/"), uses=0, topic=topic,
                   length=round(probe_duration(path), 2) if rec["kind"] == "video" else 0)
        self.assets[rec["id"]] = rec
        self.videos += rec["kind"] == "video"
        return rec["id"]

    def more_parts(self, want: int, max_videos: int) -> list[str]:
        """Other parts of the long films already found for this story, spread across films."""
        got: list[str] = []
        films = [a for a in self.assets.values() if a["kind"] == "video" and a.get("topic")
                 and not a.get("part") and a["provider"] == "archive"
                 and float((a.get("extra") or {}).get("duration") or 0) >= config.FILM_PART_MIN_SECONDS]
        for n, at in enumerate(config.FILM_PARTS, 2):
            for a in films:
                if len(got) >= want or self.videos >= max_videos or self.out_of_time:
                    return got
                key = f"{a['id']}p{n}"
                if key in self.tried:
                    continue
                self.tried.add(key)
                dest = config.MEDIA_DIR / f"{a['provider']}_{key}.mp4"
                if _remote_trim(a["media_url"], dest, float(a["extra"]["duration"]), at):
                    got.append(self._add({**a, "id": key, "part": n}, dest, True))
                    log.info("    + part %d of %s", n, a["title"][:60])
        return got

    def era_film(self, words: list[str], years: tuple[int, int], want: int, max_videos: int) -> list[str]:
        """Real film of the same years showing what is being talked about (street, kitchen, train)."""
        got: list[str] = []
        for w in words:
            key = ("era", w, years)
            if key not in self.cache:
                try:
                    self.cache[key] = search_archive(w, "video", years)
                except Exception as exc:
                    log.warning("era film search failed for %r: %s", w, exc)
                    self.cache[key] = []
                log.info("  era film  %-14r %d-%d -> %d licensed hits", w, *years, len(self.cache[key]))
            for c in self.cache[key]:
                if len(got) >= want or self.videos >= max_videos or self.out_of_time:
                    return got
                if c.ident in self.tried:
                    continue
                self.tried.add(c.ident)
                path = materialize(c, f"{c.provider}_{c.ident}")
                if path:
                    rec = asdict(c)
                    rec["id"] = c.ident
                    got.append(self._add(rec, path, False))
                    log.info("    + era film [%s] %s", c.license[:30], c.title[:60])
                    break                              # one film per word: variety
        return got


def era_years(script: dict) -> tuple[int, int]:
    """The years whose everyday film fits this story (wider where little film survives)."""
    y = story_year(script) or 1950
    if before_film(script):
        return 1895, 1965                # old crafts, places and re-enactments; the editor keeps modern life out
    return (1895, 1922) if y < 1920 else (max(1910, y - 6), min(1999, y + 6))


def story_films(script: dict, most: int = 40) -> dict[str, str]:
    """{url: title and description} of licensed films that may be about this story (before the voice is
    recorded; titles or descriptions must share two words with the story's search phrases)."""
    names: dict[str, str] = {}
    for q in list(dict.fromkeys(script.get("search_queries", []) + [s.get("visual", "") for s in
                                script.get("narration_segments", [])]))[:14]:
        if not q:
            continue
        for provider in provider_order(q, "video"):
            try:
                hits = SEARCHERS[provider](q, "video")
            except Exception:
                continue
            for c in hits:
                if relevant(q, c.extra.get("text") or c.title, need=2):
                    names.setdefault(c.source_url, f"{c.title} - {str(c.extra.get('text') or '')[:260]}")
        if len(names) >= most:
            break
    return names


def true_films(script: dict, films: dict[str, str]) -> list[str] | None:
    """Urls of the films that really show the story's own subject; None when Gemini cannot say."""
    from scripts.storyboard import _call, _ints

    urls = list(films)
    if not urls:
        return []
    told = " ".join(s.get("text", "") for s in script.get("narration_segments", []))[:2500]
    d = _call([
        f'We make a history video: "{script.get("title", "")}". Narration: {told}\n\nThese archive films were found '
        "(title - description):\n" + "\n".join(f"{i}: {films[u]}" for i, u in enumerate(urls))
        + "\n\nWhich of them surely SHOW the story's own main subject: that very event, person, machine, place, film, "
        "animal or kind of work, from the right period? A film that only shares a word or a mood does not count "
        "(a rocket launch is not a 1902 movie about the Moon; a street of the same years is not the story). Be strict.\n"
        'Return ONLY JSON: {"films": [int, ...]}'], "films", cheap_first=True)
    return None if d is None else [urls[n] for n in dict.fromkeys(_ints(d["films"], len(urls)))]


def _fallback_card(script: dict) -> dict:
    """Last resort when every archive is unreachable: a sepia title card."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    from scripts.utils import find_font

    path = config.MEDIA_DIR / "fallback_card.jpg"
    img = Image.new("RGB", (2400, 1600), (92, 72, 50))
    img = img.filter(ImageFilter.GaussianBlur(2))
    d = ImageDraw.Draw(img)
    font_path = find_font(config.FONT_CANDIDATES_BOLD)
    font = ImageFont.truetype(font_path, 260) if font_path else ImageFont.load_default()
    text = script.get("year") or "19XX"
    box = d.textbbox((0, 0), text, font=font)
    d.text(((2400 - box[2]) / 2, (1600 - box[3]) / 2), text, font=font, fill=(240, 220, 180))
    img.save(path, "JPEG", quality=90)
    return {"id": "fallback", "provider": "generated", "kind": "image", "title": "Title card",
            "source_url": "", "license": "Original (generated)", "author": config.CHANNEL_NAME,
            "file": str(path.relative_to(config.ROOT)).replace("\\", "/"), "uses": 0}


def fetch(script: dict | None = None, fmt: str | None = None) -> dict:
    script = script or read_json(config.SCRIPT_FILE)
    if not script:
        raise RuntimeError("No script found; run scripts/generate_script.py first.")
    fmt = fmt or script.get("format") or config.DEFAULT_FORMAT
    config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    spec = formats.spec(fmt, script.get("style"))
    slots = segment_slots(script)
    extra_q = script.get("search_queries", [])
    f = Fetcher()
    from scripts import scout
    from scripts.storyboard import UnsafeFootage, arrange
    try:
        film = scout.film_plan(script, fmt, slots, f)
    except UnsafeFootage:
        raise
    except Exception as exc:
        log.warning("Scouting whole films failed (%s); fetching clip by clip", str(exc)[:200])
        film = None
    if film:
        return _finish(film, f, script, fmt)
    f = Fetcher()
    plan = []
    clip_load: dict[str, int] = {}   # shots assigned to each film clip so far
    # keywords from the title as a last search for footage, e.g. "Robot Smoked Cigarettes"
    title_core = re.sub(r"^1\d\d\ds?\s*[:\-]\s*", "", script.get("title", ""))
    title_q = [q for q in (simplify(title_core), " ".join(title_core.split()[:3])) if q]
    years = era_years(script)
    shot_len = spec["shot_max"] + spec.get("crossfade", config.CROSSFADE)
    total_shots = sum(max(1, math.ceil(x / spec["shot_max"])) for x in slots)
    stills_left = int(total_shots * (config.OLD_STILL_SHARE if before_film(script) else config.MAX_STILL_SHARE.get(fmt, 0.0)))

    def cuts_left(a: str) -> int:
        """Fresh cuts still in a clip (the same seconds are never shown twice by choice)."""
        fresh = max(1, int((f.assets[a].get("length") or 0) / shot_len))
        return min(config.MAX_CLIP_CUTS, fresh) - clip_load.get(a, 0)

    for i, seg in enumerate(script["narration_segments"]):
        n_shots = max(1, math.ceil(slots[i] / spec["shot_max"]))
        log.info("Segment %d/%d: %d shot(s), visual %r", i + 1, len(slots), n_shots, seg["visual"])
        queries = [seg["visual"]] + [extra_q[(i + k) % len(extra_q)] for k in range(2) if extra_q]
        queries = [q for q in queries if q]
        queries += [simplify(q) for q in queries]  # looser variants when exact phrases miss
        queries = list(dict.fromkeys(q for q in queries if q))
        ids: list[str] = []
        # 1) moving footage first - each clip covers up to SHOTS_PER_CLIP shots.
        #    Try the segment's phrases, then every search phrase of the whole story.
        want_clips = math.ceil(n_shots / config.SHOTS_PER_CLIP)
        story_q = extra_q + [simplify(q) for q in extra_q] + title_q
        video_queries = list(dict.fromkeys(q for q in queries + story_q if q))
        clips: list[str] = []
        for q in video_queries:
            room = min(want_clips - len(clips), config.MAX_VIDEOS[fmt] - f.videos)
            if room <= 0 or f.out_of_time:
                break
            clips += f.take(q, "video", room)
        def fill() -> None:
            """Give this segment cuts from `clips`, alternating between them."""
            while len(ids) < n_shots:
                usable = [a for a in clips if cuts_left(a) > 0]
                if not usable:
                    return
                a = min(usable, key=lambda a: (ids.count(a), a == (ids[-1] if ids else ""), clips.index(a)))
                ids.append(a)
                clip_load[a] = clip_load.get(a, 0) + 1

        def spare(topic: bool) -> list[str]:
            return sorted((a for a, r in f.assets.items() if r["kind"] == "video" and a not in clips
                           and bool(r.get("topic")) == topic and cuts_left(a) > 0),
                          key=lambda a: clip_load.get(a, 0))

        def more(found: list[str]) -> None:
            clips.extend(a for a in found if a not in clips)
            fill()

        fill()
        # 2) still short? unused cuts of films about this story, then other parts of those
        #    films, then real film of the same years that matches what is being said
        if len(ids) < n_shots:
            more(spare(True))
        if len(ids) < n_shots:
            more(f.more_parts(math.ceil((n_shots - len(ids)) / 3), config.MAX_VIDEOS[fmt]))
        if len(ids) < n_shots:
            said = [w for w in re.findall(r"[a-z]{4,}", seg["visual"].lower()) if w not in _STOP]
            words_ = list(dict.fromkeys(said + config.ERA_FILM_WORDS[i % 5:] + config.ERA_FILM_WORDS[:i % 5]))
            more(f.era_film(words_, years, math.ceil((n_shots - len(ids)) / 2), config.MAX_VIDEOS[fmt]))
        if len(ids) < n_shots:
            more(spare(False))
        # 3) photos: a small allowance, only when the film above ran out
        for q in queries:
            room = min(n_shots - len(ids), stills_left)
            if room <= 0:
                break
            got = f.take(q, "image", room)
            stills_left -= len(got)
            ids += got
        if len(ids) < n_shots:
            log.info("  segment %d: %d/%d shots are film", i + 1,
                     sum(1 for a in ids if f.assets[a]["kind"] == "video"), n_shots)
        plan.append({"index": i, "slot": round(slots[i], 3), "shots": n_shots, "assets": ids})

    # a few more parts of the story's own films, so the editor step has moments to choose from
    f.more_parts(config.EXTRA_FILM_PARTS[fmt], config.MAX_VIDEOS[fmt] + config.EXTRA_FILM_PARTS[fmt])
    if not any(a["kind"] == "video" for a in f.assets.values()):
        log.warning("No film found at all; this video would be photos only")
        for p in plan:  # last safety net: better than nothing on screen
            for q in [script["narration_segments"][p["index"]]["visual"]] + extra_q:
                if len(p["assets"]) >= 2:
                    break
                p["assets"] += f.take(q, "image", 2 - len(p["assets"]))
    if not f.assets:
        log.warning("No archival media found at all; using a generated title card.")
        card = _fallback_card(script)
        f.assets[card["id"]] = card

    # Fill shortfalls by reusing footage.
    pool = list(f.assets)
    for p in plan:
        ids = p["assets"]
        for a in ids:
            f.assets[a]["uses"] += 1
        while len(ids) < p["shots"]:
            own = list(dict.fromkeys(ids))
            # prefer film; a clip can serve more shots than a still before it feels repetitive
            def limit(a: str) -> int:
                return config.MAX_CLIP_CUTS if f.assets[a]["kind"] == "video" else config.MAX_ASSET_REUSE + 1
            films = [a for a in pool if f.assets[a]["kind"] == "video"]
            choices = sorted(list(dict.fromkeys(own + films)) or pool,
                             key=lambda a: (f.assets[a]["kind"] != "video", f.assets[a]["uses"]))
            cand = next((a for a in choices if f.assets[a]["uses"] < limit(a)), None)
            if cand is None:  # a repeated film cut still beats a photo
                cand = min(films or pool, key=lambda a: f.assets[a]["uses"])
            ids.append(cand)
            f.assets[cand]["uses"] += 1


    def more(words: str) -> list[str]:
        """Extra film for a part of the story that nothing fits: same years first, then any."""
        return f.era_film([words], era_years(script), 1, 10_000) + f.take(words, "video", 1)

    f.deadline = max(f.deadline, time.monotonic() + config.STORYBOARD_FETCH_SECONDS)
    try:
        directed = arrange(plan, f.assets, script, fmt, more)
    except UnsafeFootage:
        raise
    except Exception as exc:  # the edit is an improvement, never a reason to lose the video
        log.warning("Storyboard skipped: %s", exc)
        directed = False
    if not directed and not any(p.get("starts") for p in plan):
        open_on_best_clip(plan, f.assets, script)
    return _finish(plan, f, script, fmt)


def _finish(plan: list[dict], f: Fetcher, script: dict, fmt: str) -> dict:
    """Write the manifest and the credits for the footage that is really used."""
    used = {a for p in plan for a in p["assets"]}
    assets = {k: v for k, v in f.assets.items() if k in used}
    manifest = {"format": fmt, "segments": plan, "assets": assets}
    write_json(config.MANIFEST_FILE, manifest)
    write_credits(script, assets)
    shown = [assets[a] for p in plan for a in p["assets"]]
    film = sum(1 for a in shown if a["kind"] == "video")
    log.info("Media ready: %d unique assets; shots: %d film (%d about the story, %d of the era), %d photos",
             len(assets), film, sum(1 for a in shown if a["kind"] == "video" and a.get("topic")),
             sum(1 for a in shown if a["kind"] == "video" and not a.get("topic")), len(shown) - film)
    return manifest


def open_on_best_clip(plan: list[dict], assets: dict, script: dict | None = None) -> None:
    """Make the very first shot the most striking film clip: the first frames decide
    whether viewers keep watching. Scores the frame that will actually be shown first."""
    from scripts.render_video import _thumb_score
    from scripts.utils import run_ffmpeg

    if not plan or not plan[0]["assets"]:
        return
    # candidates: clips used in the first half of the video (keeps the story order sane)
    half = plan[: max(1, (len(plan) + 1) // 2)]
    clips = list(dict.fromkeys(a for p in half for a in p["assets"] if assets[a]["kind"] == "video"))
    if not clips:
        return
    config.CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    scores = {}
    for a in clips:
        frame = config.CLIPS_DIR / f"open_{a}.jpg"
        try:
            run_ffmpeg(["-ss", "0.5", "-i", config.ROOT / assets[a]["file"], "-frames:v", "1", frame])
            scores[a] = _thumb_score(frame)
        except Exception:
            continue
    if not scores:
        return
    best = max(scores, key=scores.get)
    if script and len(scores) > 1:  # let Gemini judge which opening frame grabs attention
        from scripts.vision import pick_frame

        ids = list(scores)
        idx = pick_frame([config.CLIPS_DIR / f"open_{a}.jpg" for a in ids], "opening",
                         script.get("title", ""), script.get("hook", ""))
        if idx is not None:
            best = ids[idx]
    first = plan[0]["assets"]
    if first[0] == best:
        return
    if best in first:
        first.remove(best)
        first.insert(0, best)
    else:
        first[0] = best
    log.info("Opening shot: %s (most striking clip)", assets[best]["title"][:60])


def credit_lines(assets: dict) -> list[str]:
    lines, seen = [], set()
    names = {"wikimedia": "Wikimedia Commons", "nasa": "NASA Image and Video Library",
             "archive": "Internet Archive", "loc": "Library of Congress"}
    for a in assets.values():
        if a["provider"] == "generated" or a["source_url"] in seen:
            continue
        seen.add(a["source_url"])
        author = f" by {a['author']}" if a.get("author") else ""
        lines.append(f'- "{a["title"]}"{author} | {names.get(a["provider"], a["provider"])} | '
                     f'{a["license"]} | {a["source_url"]}')
    return lines


def write_credits(script: dict, assets: dict) -> None:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    body = [f"Archival media credits - {script.get('title', '')}",
            "All items below are public domain or openly licensed (source_url | title | license).",
            "Narration: original script. Voice: synthetic (Microsoft Edge neural TTS).", ""]
    body += credit_lines(assets) or ["- (no external media used)"]
    config.CREDITS_FILE.write_text("\n".join(body) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--format", choices=list(config.FORMATS), default=None)
    args = ap.parse_args()
    fetch(fmt=args.format)


if __name__ == "__main__":
    main()
