"""Fact-check a script before it is rendered and published.

Gemini compares every factual claim (years, names, places, numbers, quotes, what the footage
can really show) with the Wikipedia articles on the subject, plus Google Search when the quota
allows. The articles matter: from memory alone a small model "corrects" true facts into wrong
ones. Atmosphere, reflections and questions are storytelling and are left alone. Small errors
are corrected in place; a false or unsupported premise rejects the story so a new one is written.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.utils import get_logger, http  # noqa: E402

log = get_logger("factcheck")

# Fields a correction may change (everything else in the script is left as written).
TEXT_FIELDS = ("title", "year", "hook", "screen_hook", "thumbnail_text", "thumbnail_masthead",
               "description", "raw_title", "raw_hook")


class FactCheckRejected(ValueError):
    """The story's core premise is false or can't be supported."""


PROMPT = """You are a meticulous history fact-checker for a YouTube channel about the past
(any year up to 1999). Check this script BEFORE it is published.

WHAT TO CHECK (facts):
- Years and dates: the year in the title/hook must be when the event happened or when the
  footage was filmed. Decades must be right.
- Names, places, numbers, firsts/records, causes and outcomes.
- Exaggerated size, distance, time or amount, even inside a poetic sentence ("millions of
  miles away" for the Moon, which is about 240,000 miles; "thousands of years" for decades).
  Read every segment once just for these.
- Quotes: only real, well-documented quotes with the right speaker. A misattributed or
  invented quote is an error.
- Footage claims: "rare footage", "real footage", "filmed" etc. are fine as framing, but what
  they claim to show must have been possible (e.g. no film of an animal after it went
  extinct, no colour film before it existed, no footage before film was invented). A story from before
  about 1895 may be told with later film of its places and with paintings; it is only wrong when the
  script says the event itself was filmed.

- Promises shown as reality: a concept car, prototype, advert or promotional film must be
  described as that ("GM's film showed...", "the plan was..."), never as something that
  really worked or was really sold.

HOW TO JUDGE:
- The REFERENCES below are the evidence. If they contradict a claim, it is an error; correct
  it to what they say.
- If the references support a claim, or don't mention it and it is a plausible side detail,
  leave it alone. NEVER replace a claim with a different fact from memory: when a specific
  detail looks doubtful and the references can't settle it, soften or remove it.
- If no sentence in the references documents the CENTRAL claim itself, the story is
  unsupported: reject it. An article on the general subject (electricity, railways, cinema)
  does not prove that one particular house, train or show existed.

- YEARS are flexible: a year that is a few years off, or that the references can't settle, is NEVER a
  reason to reject a true story. Put the right year in everywhere (title, year, hook, segments) when
  the references give it; otherwise write "around 1905" or "the early 1900s". The verdict is "fixed".

WHAT NOT TO CHECK (storytelling, leave alone):
- Sensory atmosphere and scene-setting ("imagine the smell of coal smoke"), emotional
  reflections, questions to the viewer, the channel line and sign-off, and general
  descriptions of what ordinary life was like, as long as they are plausible for the era.
- Clearly hedged statements ("perhaps", "many believe", "legend says").

VERDICT:
- "pass": no factual errors.
- "fixed": there were errors, but small, precise corrections make everything true. Provide
  the corrected text; keep the same style, tone and length.
- "reject": the core premise of the story is false or unsupported (the main event did not
  happen, happened decades differently, or the promised footage cannot exist).

Return ONLY a JSON object:
{"central_claim": str,   (the event the TITLE is about: who/what, where, when)
 "evidence": str,        (ONE sentence copied word for word from the REFERENCES that documents that
                          same specific event, person, object or place - not just the general topic;
                          "" when there is none)
 "evidence_names": [str, ...],  (the proper names, places or objects that appear in BOTH the script
                          and that sentence)
 "verdict": "pass" | "fixed" | "reject",
 "issues": [{"claim": str, "problem": str, "fix": str, "severity": "major" | "minor"}],
 "corrections": {
   "title": str, "year": str, "hook": str, "screen_hook": str, "thumbnail_text": str,
   "description": str, "raw_title": str, "raw_hook": str, "raw_cards": [str, ...],
   "closing_thought": {"type": str, "text": str, "by": str},
   "segments": [{"index": int, "text": str}]
 }}
Include in "corrections" ONLY the fields that change ("segments" uses the 0-based segment
index and the full corrected segment text). Omit "corrections" when the verdict is pass.
"major" = a viewer would be told something untrue about the story; "minor" = a nuance.
Do not list claims that are correct.
"""


_WIKI_CACHE: dict[str, dict] = {}


def _wiki(**params) -> dict:
    """One Wikipedia API call (cached); waits as long as asked when it throttles us."""
    key = json.dumps(params, sort_keys=True)
    if key in _WIKI_CACHE:
        return _WIKI_CACHE[key]
    for attempt in range(5):
        r = http().get("https://en.wikipedia.org/w/api.php", params={"action": "query", "format": "json", **params},
                       timeout=20)
        if r.status_code == 200:
            _WIKI_CACHE[key] = r.json().get("query", {})
            return _WIKI_CACHE[key]
        asked = r.headers.get("Retry-After", "")
        time.sleep(min(30, int(asked)) + 1 if asked.isdigit() else 5 * (attempt + 1))
    raise RuntimeError(f"HTTP {r.status_code}")


def references(script: dict) -> str:
    """Plain text of the Wikipedia articles on the story (named by the script, else searched)."""
    names = [str(t) for t in script.get("wikipedia_topics") or [] if str(t).strip()][:4]
    title = re.sub(r"^[^:]{0,20}:\s*", "", str(script.get("title", "")))
    found: list[str] = []
    failed = 0
    extra = [] if names else [str(x) for x in (script.get("search_queries") or [])[:2]]
    for q in names + [title] + extra:
        if len(found) >= 4:
            break
        try:
            for hit in _wiki(list="search", srsearch=q, srlimit=2).get("search", [])[: 1 if q in names else 2]:
                if hit["title"] not in found:
                    found.append(hit["title"])
        except Exception as exc:
            failed += 1
            log.warning("Wikipedia search failed: %s", str(exc)[:120])
    out = []
    for t in found[:4]:
        try:
            pages = _wiki(prop="extracts", explaintext=1, redirects=1, titles=t).get("pages", {})
            for page in pages.values():
                if page.get("extract"):
                    out.append(f"## {page['title']}\n{page['extract'][:14000]}")
        except Exception as exc:
            failed += 1
            log.warning("Wikipedia article failed: %s", str(exc)[:120])
    log.info("Fact-check references: %s", ", ".join(found[:4]) or "none found")
    if failed and len(out) < 2:   # an outage is not evidence against a story
        raise RuntimeError("the reference articles could not be loaded")
    return "\n\n".join(out)


def _prompt(script: dict, refs: str) -> str:
    return (f"{PROMPT}\nREFERENCES (Wikipedia; may include unrelated articles, ignore those):\n"
            f"{refs or '(none found: rely on Google Search if you have it, and be strict)'}\n\nSCRIPT:\n{_payload(script)}")


def _payload(script: dict) -> str:
    keep = {k: script.get(k) for k in TEXT_FIELDS + ("raw_cards", "closing_thought") if script.get(k)}
    keep["segments"] = [{"index": i, "text": s.get("text", "")}
                        for i, s in enumerate(script.get("narration_segments", []))]
    return json.dumps(keep, ensure_ascii=False, indent=1)


def _ask(prompt: str, valid=lambda d: d.get("verdict") in ("pass", "fixed", "reject")) -> dict:
    """One fact-check call: grounded with Google Search first, plain JSON as the fallback."""
    from google import genai
    from google.genai import types

    from scripts import generate_script

    client = genai.Client(api_key=config.GEMINI_API_KEY,
                          http_options=types.HttpOptions(timeout=config.FACT_CHECK_TIMEOUT_MS))
    first = generate_script._WORKING_MODEL or config.GEMINI_MODEL
    models = [first] + [m for m in [config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS if m != first]
    configs = []
    if config.FACT_CHECK_GROUNDED:
        configs.append(("grounded", types.GenerateContentConfig(
            temperature=0.1, max_output_tokens=8192,
            tools=[types.Tool(google_search=types.GoogleSearch())])))
    configs.append(("plain", types.GenerateContentConfig(
        temperature=0.1, max_output_tokens=8192, response_mime_type="application/json")))
    last: Exception | None = None
    for model in models:
        for name, cfg in configs + configs[-1:]:      # plain JSON gets a second try (cut-off answers)
            try:
                resp = client.models.generate_content(model=model, contents=prompt, config=cfg)
                data = generate_script._parse_json(resp.text or "")
                if valid(data):
                    data["_grounded"] = name == "grounded"
                    log.info("Fact check by %s (%s): %s", model, name, data.get("verdict", "second opinion"))
                    return data
                raise ValueError(f"no verdict in {str(resp.text)[:120]}")
            except Exception as exc:
                last = exc
                quota = "429" in str(exc)
                log.warning("Fact check with %s (%s) failed: %s", model, name, str(exc)[:160])
                if quota and name == "plain":
                    break                             # this model is out for today
    raise RuntimeError(f"fact check unavailable: {last}")


def _supported(data: dict, script: dict, refs: str) -> bool:
    """The quoted evidence must really be in the articles and name something from the story."""
    norm = lambda t: re.sub(r"[^a-z0-9]+", " ", str(t).lower()).strip()
    quote, hay = norm(data.get("evidence")), norm(refs)
    if data.get("_grounded"):                      # found through Google Search instead
        return len(quote) > 20
    words = quote.split()
    runs = [" ".join(words[i:i + 5]) for i in range(len(words) - 4)]
    if not any(r in hay for r in runs):
        log.info("  quoted evidence is not in the articles: %r", str(data.get("evidence", ""))[:200])
        return False
    told = set(norm(_payload(script)).split())
    names = {norm(w) for w in re.findall(r"\b[A-Z][\w'-]{2,}", str(data.get("evidence", "")))[0:]}
    names |= {w for n in data.get("evidence_names") or [] for w in norm(n).split() if len(w) > 2}
    generic = set("the and this that these those his her its their was were for from with united states america american "
                  "americans new york london england english britain british europe european january february march "
                  "april may june july august september october november december first world war electric electricity "
                  "home homes house".split())
    shared = (names & told & set(words)) - generic
    if not shared:
        # "It also featured a guidance system...": the name stands just before the quoted sentence.
        # Accepted only when the quote itself tells the same specific thing as the story.
        same = {w for w in words if len(w) > 5} & told - generic
        i = next((hay.find(r) for r in runs if r in hay), -1)
        near = set(hay[max(0, i - 500):i].split()) if i >= 0 else set()
        story = {norm(w) for w in re.findall(r"\b[A-Z][\w'-]{3,}", str(data.get("central_claim", "")))} - generic
        if len(same) >= 3 and len(story & near & told) >= 1:
            shared = story & near
    if not shared:
        log.info("  the evidence names nothing from the story: %r", str(data.get("evidence", ""))[:200])
    return bool(shared)


JUDGE = """A fact-checker wants to change some wording in a history script. Small models often
"correct" things that were right, so check each change against the REFERENCES.
For every pair, find the sentences in the references about that exact detail (search for the
names and numbers of BOTH versions) and answer:
- "old": the references support the OLD wording, or support both, or the change is not needed
- "new": the references clearly support the NEW wording and contradict the OLD one
- "neither": the references settle neither version
Return ONLY JSON: {"answers": [{"id": int, "quote": str (the deciding sentence, copied), "answer": "old" | "new" | "neither"}]}
"""


def _second_opinion(script: dict, corr: dict, refs: str) -> dict:
    """Keep only the corrections the references really support."""
    segs = script.get("narration_segments", [])
    pairs: list[tuple[str, object, str, str]] = []
    for k in TEXT_FIELDS:
        if isinstance(corr.get(k), str) and corr[k].strip() and corr[k].strip() != str(script.get(k, "")).strip():
            pairs.append(("field", k, str(script.get(k, "")), corr[k]))
    for s in corr.get("segments") or []:
        if str(s.get("index", "")).isdigit() and int(s["index"]) < len(segs) and s.get("text"):
            old = segs[int(s["index"])].get("text", "")
            if old.strip() != str(s["text"]).strip():
                pairs.append(("segment", int(s["index"]), old, str(s["text"])))
    if not pairs or not refs:
        return corr
    listing = "\n".join(f"id {i}\n  OLD: {o}\n  NEW: {n}" for i, (_, _, o, n) in enumerate(pairs))
    data = _ask(f"{JUDGE}\nREFERENCES:\n{refs}\n\nCHANGES:\n{listing}", lambda d: isinstance(d.get("answers"), list))
    answers = {int(a["id"]): a.get("answer") for a in data["answers"] if str(a.get("id", "")).isdigit()}
    facts = lambda t: set(re.findall(r"\b(?:[A-Z][a-z]+|\d[\d,.]*)\b", t))
    out = {k: v for k, v in corr.items() if k not in TEXT_FIELDS and k != "segments"}
    out["segments"] = []
    for i, (kind, key, old, new) in enumerate(pairs):
        ans = answers.get(i, "old")
        # nothing settles it: only accept wording that is softer, never a different fact
        ok = ans == "new" or (ans == "neither" and not facts(new) - facts(old))
        log.info("  %s correction to %s %s", "accepted" if ok else "refused", kind, key)
        if ok and kind == "field":
            out[key] = new
        elif ok:
            out["segments"].append({"index": key, "text": new})
    return out


def _apply(script: dict, corr: dict) -> dict:
    for k in TEXT_FIELDS:
        v = corr.get(k)
        if isinstance(v, str) and v.strip():
            script[k] = v.strip()
    if isinstance(corr.get("raw_cards"), list) and corr["raw_cards"]:
        script["raw_cards"] = [str(c).strip() for c in corr["raw_cards"] if str(c).strip()]
    ct = corr.get("closing_thought")
    if isinstance(ct, dict) and ct.get("text"):
        script["closing_thought"] = ct
    segs = script.get("narration_segments", [])
    for s in corr.get("segments") or []:
        try:
            i = int(s.get("index"))
        except (TypeError, ValueError):
            continue
        if 0 <= i < len(segs) and str(s.get("text", "")).strip():
            segs[i]["text"] = str(s["text"]).strip()
    if corr.get("title"):  # the corrected title wins over Gemini's original options
        script["title_options"] = [script["title"]]
    return script


def verify(script: dict, fmt: str) -> dict:
    """Returns the (possibly corrected) script; raises FactCheckRejected for a false premise.
    If the checker itself is unreachable, FACT_CHECK_REQUIRED decides: refuse or warn."""
    if not config.FACT_CHECK or not config.GEMINI_API_KEY:
        return script
    try:
        refs = references(script)
        fixed = False
        for rnd in range(1, config.FACT_CHECK_ROUNDS + 1):
            data = _ask(_prompt(script, refs))
            issues = data.get("issues") or []
            for it in issues:
                log.info("  fact issue (%s): %s -> %s", it.get("severity", "?"),
                         str(it.get("claim", ""))[:90], str(it.get("fix", ""))[:90])
            if data["verdict"] == "pass" and refs:
                if not _supported(data, script, refs):
                    raise FactCheckRejected("no source documents this story: " + str(data.get("central_claim", ""))[:160])
                log.info("  evidence: %s", str(data.get("evidence", ""))[:160])
            if data["verdict"] == "pass":
                break
            if data["verdict"] == "reject":
                why = "; ".join(str(it.get("problem", "")) for it in issues)[:300] or "false premise"
                raise FactCheckRejected(f"fact check rejected the story: {why}")
            corr = _second_opinion(script, data.get("corrections") or {}, refs)
            if not any(corr.get(k) for k in TEXT_FIELDS + ("segments",)):
                log.info("Fact check: no change was needed after a second look")
                break
            script, fixed = _apply(script, corr), True
        else:
            if any(it.get("severity") == "major" for it in issues):
                raise FactCheckRejected("fact check still found major errors after corrections")
        script["fact_check"] = {"verdict": "fixed" if fixed else "pass", "rounds": rnd}
        return script
    except FactCheckRejected:
        raise
    except Exception as exc:
        if config.FACT_CHECK_REQUIRED:
            raise RuntimeError(f"Not publishing an unchecked story: {exc}") from exc
        log.warning("Fact check skipped (%s); publishing unchecked", exc)
        return script
