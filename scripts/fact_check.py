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


PROMPT = """You are a meticulous history fact-checker for a YouTube channel about the 20th
century. Check this script BEFORE it is published.

WHAT TO CHECK (facts):
- Years and dates: the year in the title/hook must be when the event happened or when the
  footage was filmed. Decades must be right.
- Names, places, numbers, firsts/records, causes and outcomes.
- Quotes: only real, well-documented quotes with the right speaker. A misattributed or
  invented quote is an error.
- Footage claims: "rare footage", "real footage", "filmed" etc. are fine as framing, but what
  they claim to show must have been possible (e.g. no film of an animal after it went
  extinct, no colour film before it existed, no footage before film was invented).

- Promises shown as reality: a concept car, prototype, advert or promotional film must be
  described as that ("GM's film showed...", "the plan was..."), never as something that
  really worked or was really sold.

HOW TO JUDGE:
- The REFERENCES below are the evidence. If they contradict a claim, it is an error; correct
  it to what they say.
- If the references support a claim, or don't mention it and it is a plausible side detail,
  leave it alone. NEVER replace a claim with a different fact from memory: when a specific
  detail looks doubtful and the references can't settle it, soften or remove it.
- If the CENTRAL claim of the story is not supported by the references and is not widely
  known history, the story is unsupported: reject it.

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
{"verdict": "pass" | "fixed" | "reject",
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


def _wiki(**params) -> dict:
    """One Wikipedia API call; waits and retries when it throttles us."""
    for attempt in range(4):
        r = http().get("https://en.wikipedia.org/w/api.php", params={"action": "query", "format": "json", **params},
                       timeout=20)
        if r.status_code == 200:
            return r.json().get("query", {})
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"HTTP {r.status_code}")


def references(script: dict) -> str:
    """Plain text of the Wikipedia articles on the story (named by the script, else searched)."""
    names = [str(t) for t in script.get("wikipedia_topics") or [] if str(t).strip()][:4]
    title = re.sub(r"^[^:]{0,20}:\s*", "", str(script.get("title", "")))
    found: list[str] = []
    for q in names + [title] + [str(x) for x in (script.get("search_queries") or [])[:2]]:
        if len(found) >= 5:
            break
        try:
            for hit in _wiki(list="search", srsearch=q, srlimit=2).get("search", [])[: 1 if q in names else 2]:
                if hit["title"] not in found:
                    found.append(hit["title"])
        except Exception as exc:
            log.warning("Wikipedia search failed: %s", str(exc)[:120])
    out = []
    for t in found[:5]:
        try:
            pages = _wiki(prop="extracts", explaintext=1, redirects=1, titles=t).get("pages", {})
            for page in pages.values():
                if page.get("extract"):
                    out.append(f"## {page['title']}\n{page['extract'][:14000]}")
        except Exception as exc:
            log.warning("Wikipedia article failed: %s", str(exc)[:120])
    log.info("Fact-check references: %s", ", ".join(found[:5]) or "none found")
    return "\n\n".join(out)


def _prompt(script: dict, refs: str) -> str:
    return (f"{PROMPT}\nREFERENCES (Wikipedia; may include unrelated articles, ignore those):\n"
            f"{refs or '(none found: rely on Google Search if you have it, and be strict)'}\n\nSCRIPT:\n{_payload(script)}")


def _payload(script: dict) -> str:
    keep = {k: script.get(k) for k in TEXT_FIELDS + ("raw_cards", "closing_thought") if script.get(k)}
    keep["segments"] = [{"index": i, "text": s.get("text", "")}
                        for i, s in enumerate(script.get("narration_segments", []))]
    return json.dumps(keep, ensure_ascii=False, indent=1)


def _ask(prompt: str) -> dict:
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
                if data.get("verdict") in ("pass", "fixed", "reject"):
                    log.info("Fact check by %s (%s): %s", model, name, data["verdict"])
                    return data
                raise ValueError(f"no verdict in {str(resp.text)[:120]}")
            except Exception as exc:
                last = exc
                quota = "429" in str(exc)
                log.warning("Fact check with %s (%s) failed: %s", model, name, str(exc)[:160])
                if quota and name == "plain":
                    break                             # this model is out for today
    raise RuntimeError(f"fact check unavailable: {last}")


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
            if data["verdict"] == "pass":
                break
            if data["verdict"] == "reject":
                why = "; ".join(str(it.get("problem", "")) for it in issues)[:300] or "false premise"
                raise FactCheckRejected(f"fact check rejected the story: {why}")
            if rnd == config.FACT_CHECK_ROUNDS and any(it.get("severity") == "major" for it in issues):
                raise FactCheckRejected("fact check still found major errors after corrections")
            script, fixed = _apply(script, data.get("corrections") or {}), True
            log.info("Fact check applied %d correction(s)", len(issues))
        script["fact_check"] = {"verdict": "fixed" if fixed else "pass", "rounds": rnd}
        return script
    except FactCheckRejected:
        raise
    except Exception as exc:
        if config.FACT_CHECK_REQUIRED:
            raise RuntimeError(f"Not publishing an unchecked story: {exc}") from exc
        log.warning("Fact check skipped (%s); publishing unchecked", exc)
        return script
