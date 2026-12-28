"""Pick a fascinating 20th-century story with Gemini and write original narration.

Output: temp/script.json with keys
    title, year, theme, topic_key, hook, thumbnail_text,
    narration_segments[{text, visual}], search_queries[], description, tags[]
"""
from __future__ import annotations

import argparse
import difflib
import json
import math
import random
import re
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts import formats  # noqa: E402
from scripts.utils import blocked_terms_in, get_logger, read_json, write_json  # noqa: E402

log = get_logger("script")

SYSTEM_INSTRUCTION = f"""You are the head writer of "{config.CHANNEL_NAME}", a YouTube channel that
brings real archival footage, photographs and old pictures back to life with warm, curious,
original documentary storytelling. Your narration feels like a warm, gentle voice taking the
listener by the hand and walking them back in time: calm, unhurried, full of feeling and
small human details, the kind of voice people find peaceful to listen to at the end of a
long day. You make viewers feel connected to the ordinary people who lived these moments.
Vivid, specific and accurate - never sensational filler, never melodrama. You never invent quotes, names,
numbers or events; when a detail is uncertain you say so ("reportedly", "records suggest").
"""

MOCK_SCRIPT = {
    "title": "1969: The Night 600 Million People Watched One Grainy Picture",
    "year": "1969",
    "theme": "lost_nature_missions",
    "topic_key": "apollo-11-tv-broadcast-1969",
    "hook": "In 1969, one blurry black-and-white picture stopped the entire planet.",
    "thumbnail_text": "ONE *GRAINY* PICTURE",
    "thumbnail_focus": "the astronaut",
    "thumbnail_style": "curiosity",
    "screen_hook": "THE WHOLE WORLD WATCHED ONE *BLURRY* SCREEN",
    "narration_segments": [
        {"text": "In July 1969, one blurry black-and-white picture stopped the entire planet. "
                 "Families crowded around tiny television sets, waiting for a signal from a quarter of a million miles away.",
         "visual": "Apollo 11 launch Saturn V"},
        {"text": "The camera that sent it was a slow-scan device bolted to the side of the lunar module. "
                 "Its pictures were so unusual that ordinary broadcasters could not use them directly.",
         "visual": "Apollo 11 lunar module Eagle"},
        {"text": "So engineers in Australia and California pointed a regular TV camera at a monitor, "
                 "and filmed the screen. That second-hand image is the one the world remembers.",
         "visual": "Parkes radio telescope Apollo"},
        {"text": "When Neil Armstrong stepped onto the dusty surface, the ghostly figure on screen "
                 "was barely more than a shadow. Yet hundreds of millions of people leaned closer.",
         "visual": "Apollo 11 Armstrong lunar surface"},
        {"text": "Back in Houston, mission control was a room of slide rules, headsets and paper "
                 "checklists, guiding two men with computers weaker than a modern calculator.",
         "visual": "Apollo mission control Houston 1969"},
        {"text": "Look closely at those old frames today, and you are seeing more than the Moon. "
                 "You are seeing the moment the whole world shared one picture at the same time. "
                 "So, what moment today will people in 2080 remember watching together?",
         "visual": "Earth seen from Apollo 11"},
    ],
    "raw_title": "1969: Real Footage of the Night the World Watched the Moon",
    "raw_hook": "THE NIGHT THE WORLD *WATCHED*",
    "raw_cards": ["July 1969", "Saturn V lifts off", "Mission control holds its breath",
                  "A grainy picture from the Moon", "600 million people watched"],
    "closing_thought": {"type": "question", "by": "",
                        "text": "What moment today will people in 2080 remember watching together?"},
    "search_queries": ["Apollo 11", "Saturn V launch 1969", "lunar module", "mission control 1969",
                       "Apollo 11 television", "Earthrise"],
    "description": "In July 1969 a grainy, slow-scan television picture travelled from the Moon to "
                   "living rooms across the world. Here is the surprisingly low-tech story of how that "
                   "image reached us, told with public-domain NASA archival material.",
    "tags": ["Apollo 11", "1969", "moon landing", "NASA history", "vintage TV", "space history",
             "archival footage", "20th century", "history documentary"],
}


SHORT_LENGTH_RULE = """LENGTH (Shorts): let the story decide. A simple, single-moment story
  stays tight (about 100-130 words, ~40-50 seconds). A rich story with real twists, people
  and consequences may run longer (up to 200 words, ~1 minute 30). Never pad to fill time:
  every sentence must earn its place, or viewers swipe away."""

# ---------------------------------------------------------------------------
# History helpers
# ---------------------------------------------------------------------------
# Stories made earlier in this same process (e.g. a --daily batch dry run), so the
# three Shorts never repeat each other even before history.json is written.
SESSION_VIDEOS: list[dict] = []


def load_history() -> dict:
    data = read_json(config.HISTORY_FILE, default=None)
    if not isinstance(data, dict):
        data = {"videos": []}
    data.setdefault("videos", [])
    known = {v.get("topic_key") for v in data["videos"]}
    data["videos"] += [v for v in SESSION_VIDEOS if v.get("topic_key") not in known]
    return data


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (text or "").lower()).strip()


def is_duplicate(script: dict, history: dict) -> str | None:
    key = _norm(script.get("topic_key", ""))
    title = _norm(script.get("title", ""))
    for v in history.get("videos", []):
        if key and key == _norm(v.get("topic_key", "")):
            return f"topic_key matches past video '{v.get('title')}'"
        if title and difflib.SequenceMatcher(None, title, _norm(v.get("title", ""))).ratio() > 0.85:
            return f"title too similar to past video '{v.get('title')}'"
    return None


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------
def build_prompt(fmt: str, history: dict, avoid_note: str = "", theme: str | None = None,
                 stories: list[dict] | None = None) -> str:
    spec = config.FORMATS[fmt]
    content = formats.content_kind(history, stories)
    options = formats.allowed(fmt, history, _formats_of(stories), content)
    seed = f"{date.today()}{fmt}{len(avoid_note)}"
    w_lo, w_hi = spec["words"]
    s_lo, s_hi = spec["segments"]
    past = [f"- {v.get('title')} [{v.get('topic_key', '')}]"
            for v in history.get("videos", [])[-config.HISTORY_PROMPT_LIMIT:]]
    past_block = "\n".join(past) if past else "- (none yet)"
    people = ("""Centre real, ordinary people (a mother, a mechanic, a child at the window) and their
    hopes, worries and small joys, so viewers see themselves and their own families in them.""" if content == "story"
              else """Lead with information: every segment must teach at least one concrete, documented thing
    (a date, a number, a name, a cause). One or two human touches are enough; do not turn it into a daily-life scene.""")
    themes = "\n".join(f'{i}. "{t["label"]}" (id: {k}): {t["brief"]}'
                       for i, (k, t) in enumerate(config.THEMES.items(), 1))
    kind = ("a vertical YouTube Short (40 seconds to 1 minute 30, as the story needs)" if fmt == "short"
            else "a long-form YouTube documentary (about 8-10 minutes)")
    if stories and len(stories) == 1:
        s = stories[0]
        task = f"""Today is {date.today().isoformat()}. Today's channel Short told this TRUE
story from the past:
"{s["title"]}" - {s.get("hook", "")}
(Short narration, for reference: {" ".join(g.get("text", "") for g in s.get("narration_segments", []))[:1500]})

Write {kind} that is the FULL STORY behind that Short: a deep dive on this ONE story,
for viewers who just watched the Short and want everything. Do not drift to other stories.
Structure it as 4-6 chapters built the way the STORY FORMAT you choose asks for (below), after a
cold-open hook. Add fresh details, context, numbers and human moments the Short
had no room for, and pay off the Short's hook early so returning viewers feel rewarded.
Mark the first segment of every chapter with a "chapter" field: a 2-6 word chapter title in the
style of the chosen format (the cold open's chapter is "Intro").
The title must be a NEW, longer-form title for the same story with the year hook
(e.g. "1947: The Full Story of the Day New York Skied to Work"); it must not copy the Short's title.
Use topic_key "{s.get("topic_key", "story")}-full".
ALSO write fields for a second Short with NO voice-over: the real archival film, edited
with on-screen captions that explain every shot and an original music score:
  "raw_title": 40-65 chars, starts with the year + colon and opens a curiosity gap with a true fact.
    Never call it footage of the subject: the old film may only show the time and place
    (e.g. "1956: The Highway That Was Meant to Drive Your Car");
  "raw_hook": 3-7 word ALL-CAPS header hook with ONE *starred* word (e.g. "LOOK, NO *HANDS*");
  "raw_cards": 6-7 on-screen captions (6-12 words each) that tell the story in order
    without narration: what you see plus context, factual and concrete (e.g. "Detroit,
    1956: engineers test a car with no driver", "The road itself did the steering").
"""
    elif stories:
        listed = "\n".join(f'{i}. "{s["title"]}" - {s.get("hook", "")}' for i, s in enumerate(stories, 1))
        task = f"""Today is {date.today().isoformat()}. Today's channel Shorts told these TRUE
stories from the past:
{listed}

Write {kind} that tells ALL of these stories in much greater depth, as one chapter per
story (same order), with a short cold-open hook before chapter 1 and a closing reflection
that links them. Add fresh details, context and human moments the Shorts had no room for.
Mark the first segment of every chapter with a "chapter" field: a 2-6 word chapter title
(the cold open's chapter is "Intro"). The title should unify the stories with a year or
decade hook (e.g. "1950s-1960s: Three Things Everyone Did That Vanished").
Use topic_key "compilation-{date.today().isoformat()}".
Themes for reference:
{themes}
"""
    else:
        focus = (f'\nLook first in theme "{config.THEMES[theme]["label"]}" (id: {theme}); '
                 'if a clearly better subject lies elsewhere, take it and return the theme id that fits it.'
                 if theme in config.THEMES else "")
        task = f"""Today is {date.today().isoformat()}. Pick the single most fascinating, viral-worthy TRUE
story from the past (ANY year up to 1999: 1650, 1790, 1870 and 1950 are all welcome) for {kind}. You have full creative freedom
across - and may blend - these themes, and may leave them for any better subject of any year up to 1999:
{themes}
{focus}"""
    return task + f"""
WHAT THIS VIDEO OFFERS (the theme only says where to look; this decides the subject and fills the script):
{formats.CONTENT[content]}
ON THIS DAY: today is {date.today():%B %d}. If a genuinely strong story (that fits the rules)
happened on this date or this week in any year up to 1999, prefer it and mention it naturally
("On this day in 1925 ..."); its title may start with the date, e.g. "{date.today():%b %d}, 1925: ...".
Only do this if you are CERTAIN of the exact date (well-documented events); otherwise pick
the best story regardless of date. Never force a weak story just for the date.
MOVING FOOTAGE MATTERS MOST: viewers watch real archival film far longer than still photos,
so prefer stories that surely have public-domain FILM (Prelinger/educational/industrial films,
newsreels, NASA mission footage, expedition reels, home movies).

STORIES FROM BEFORE 1895 happened before film existed. They are shown with LATER film of the same places,
nature, animals, ships, buildings, tools and hand crafts, and with paintings, prints and early photographs.
So choose one whose places and things can still be filmed or were often painted (a volcano, a city fire, a
lighthouse, a voyage, a comet, a clock, a bridge, a species), make every "visual" and "search_queries" phrase
name those things ("sailing ship storm", "Vesuvius eruption", "Great Fire of London") without words like painting, print or
antique, never say or
hint that the event itself was filmed, and never call the title real footage.

Choose something with strong visual potential in PUBLIC-DOMAIN archives (NASA, Wikimedia
Commons, Internet Archive / Prelinger, Library of Congress): photos, newsreels, educational
films, expedition footage.

GUARDRAIL (strict): no politics and no military. Never choose elections, politicians, governments,
policy debates, protests, classified or leaked documents, espionage, propaganda, wars, battles,
armies, soldiers, weapons, warships, bombers or nuclear tests as the subject, and keep them out of
the title, hook, description and tags. Civilian life in wartime IS welcome (home gardens, rationing,
factory work, school drills, letters home), told through ordinary people and without fighting. A few words of context are fine when the story needs them.
Everything else that is true, filmed and in the public domain is open.

{formats.menu(fmt, options)}

Do NOT repeat any of these past stories (pick a clearly different story):
{past_block}
{avoid_note}

WRITING RULES
- TITLE (most important for clicks). First write 5 different "title_options", then set
  "title" to the single strongest one. Every title must:
  * start with the year or decade + colon, e.g. "1958: ...", "1920s: ..." or "1783: ..." (or the
    date + year for on-this-day stories, e.g. "Dec 26, 1925: ...");
  * be 40-65 characters in total (longer gets cut off in search and the Shorts feed);
  * open a curiosity gap: a surprising, specific, concrete detail that makes people need
    the answer, without giving the answer away;
  * use vivid everyday words, a striking contrast (old vs. modern) or a number when it fits;
  * be 100% honest - the video must deliver exactly what the title promises;
  * avoid ALL CAPS words, emojis, hashtags, "you won't believe", "shocking" and question
    marks at the end.
  Strong patterns: {json.dumps(config.TITLE_EXAMPLES[0])}, {json.dumps(config.TITLE_EXAMPLES[1])},
  "1936: The Last Thylacine Was Filmed - Watch What It Did", "1950s: The Kitchen That
  Cooked Dinner Before You Got Home".
- Narration: ORIGINAL storytelling, in the point of view and tense the chosen STORY FORMAT asks for,
  {w_lo}-{w_hi} words total, split into {s_lo}-{s_hi} segments of roughly equal length.
  {SHORT_LENGTH_RULE if fmt == "short" else ""}
  Segment 1 is the HOOK: the very first sentence (max 14 words, spoken in the first few
  seconds) must grab at once with the most surprising concrete detail of the story, in the
  manner of the chosen format (a clue, a time, a gesture, a promise, a line of a letter) -
  no scene-setting, no "imagine", no "in the early 1900s" warm-up.
  {formats.frame(fmt, seed)}
- VOICE & FEELING (every video): take the listener back in time and let them FEEL it.
  * Immerse with the senses{"" if content == "story" else " (briefly, once or twice)"}: what the street sounded like, the smell of coal smoke or fresh
    bread, the weight of a coat, the light in a kitchen, the price of a loaf.
  * {people}
    Only use real names when documented; otherwise describe people without inventing names.
  * Gently connect past and present, in new words every time, and leave room for wonder,
    nostalgia and quiet warmth.
  * Calm, peaceful rhythm: gentle sentences that flow, soft transitions that are never the same
    twice, a pause-worthy line at the end of each chapter. Never shouty, never
    clickbait in the narration, no fear-mongering; emotion comes from truth, not drama.
  {"* Shorts: the hook stays sharp and surprising, then settle into the same warm voice." if fmt == "short" else "* Long videos: take your time; let scenes breathe, and end on a tender, reflective note."}
  Plain spoken English, short sentences, no lists, no stage directions, no emojis,
  no markdown, spell numbers the way a narrator would say them.
- For EVERY segment give a "visual": a short, concrete archive search phrase (2-4 words)
  naming real searchable things that were FILMED - places, objects, vehicles, animals,
  missions, activities - e.g. "Bombay tram", "thylacine Hobart zoo", "Apollo 8 launch",
  "telephone switchboard operators". Avoid abstract words and long phrases.
- "search_queries": 6-10 extra concrete archive search phrases for the whole story.
- "description": 2 short paragraphs (max 900 characters) summarising the story for YouTube.
  No links, no hashtags, no angle brackets.
- "tags": 12-20 lowercase-friendly tags, no "#".
- "thumbnail_text": 2-4 punchy ALL-CAPS words for the thumbnail. Title and thumbnail are a
  CURIOSITY PAIR: together they raise one burning question that only the video answers.
  The thumbnail never repeats the title; it adds the surprising, emotional or "wait, what?"
  part (no year; the year gets its own badge). A short question or exclamation works well.
  Wrap the ONE most striking word in asterisks for yellow emphasis, e.g. title "1931: The
  Woman Who Woke London with Dried Peas" -> thumbnail "HUMAN *ALARM* CLOCK"; title "1950s:
  The Kitchen That Cooked Dinner Before You Got Home" -> "NO *COOK* NEEDED?".
  Honest: never promise something the video does not show.
- "thumbnail_style": the thumbnail look that fits THIS story best:
  "curiosity" = odd object, invention, mystery or big number (giant words + red circle);
  "face" = the story is about a person and their emotion (tight close-up of a real face);
  "editorial" = calm, nostalgic everyday-life story (vintage photo print, serif headline);
  "magazine" = the story centres on ONE real person who is surely clearly filmed (magazine
  cover: bold masthead word, the person popping out of a coloured frame).
  The title names the situation; the thumbnail shows the surprising detail. Both stay honest.
- "thumbnail_masthead": ONE bold word for a magazine-cover masthead (the year, a name or the
  theme, e.g. "1939", "ROBOT", "HOUDINI"); max 10 letters.
- "thumbnail_focus": 1-4 words naming the single most intriguing THING a viewer would see in
  the footage and wonder about (e.g. "the robot", "the woman's helmet", "the tiger"); the
  thumbnail circles it in red.
- "screen_hook": 3-7 word ALL-CAPS hook shown in a header box at the top of the Short for
  the whole video. Punchy and intriguing, like a tabloid headline or "POV:" line, honest to
  the story. Wrap exactly ONE key word in asterisks for colour emphasis.
  e.g. "SHE WOKE LONDON WITH *PEAS*", "POV: YOUR ALARM CLOCK IS A *PERSON*".
- "closing_thought": something that makes the viewer stop and think about the story and their
  own life, and want to answer in the comments. {"The Short's final segment speaks it (see SHORT ENDING) and it also goes in the description." if fmt == "short" else "The final segment speaks it (see CHANNEL FRAME)."}
  {{"type": "question" | "idea" | "quote", "text": str, "by": str}}. Prefer a question
  (e.g. "Would you have trusted a machine to raise your baby?"). Use "quote" ONLY for a real,
  well-documented quote from the story's era with a known speaker (put the speaker in "by");
  never invent or paraphrase a quote. "by" is "" for questions and ideas.
- "year": the year or decade shown in the title, e.g. "1958" or "1920s".
- "topic_key": short kebab-case slug identifying this exact story.
- "wikipedia_topics": 1-3 titles of English Wikipedia articles that document this story. They
  are used to fact-check every claim, so only tell stories you can back this way. Advertising
  films, concept cars and prototypes must be told as what they were (what the film promised),
  never as things that really worked, drove or were sold.

Return ONLY a JSON object with exactly these keys:
{{"title_options": [str, str, str, str, str], "title": str, "year": str, "theme": one of {list(config.THEMES)}, "topic_key": str,
 "story_format": one of {json.dumps(options)},
 "hook": str, "thumbnail_text": str, "thumbnail_style": str, "thumbnail_masthead": str, "thumbnail_focus": str, "screen_hook": str,
 "closing_thought": {{"type": str, "text": str, "by": str}},
 "narration_segments": [{{"text": str, "visual": str, "chapter": str (optional)}}, ...],
 "wikipedia_topics": [str, ...], "search_queries": [str, ...], "description": str, "tags": [str, ...]{', "raw_title": str, "raw_hook": str, "raw_cards": [str, ...]' if stories and len(stories) == 1 else ''}}}"""


# ---------------------------------------------------------------------------
# Gemini call with retries + model fallback
# ---------------------------------------------------------------------------
_WORKING_MODEL: str | None = None   # the one that answered last
_SPENT: set[str] = set()            # models whose quota is used up for now


def discover_models(client) -> list[str]:
    """Text Flash models this key can use, newest first (full Flash before Flash-Lite)."""
    names = []
    try:
        for m in client.models.list():
            name = m.name.split("/")[-1]
            acts = getattr(m, "supported_actions", None) or []
            if acts and "generateContent" not in acts:
                continue
            if not re.fullmatch(r"gemini-\d+(\.\d+)?-flash(-lite)?", name):
                continue  # skips image/omni/preview/embedding variants
            names.append(name)
    except Exception as exc:
        log.warning("Could not list Gemini models: %s", exc)

    def key(n: str):
        ver = float(re.search(r"gemini-(\d+(?:\.\d+)?)", n).group(1))
        return ("-lite" in n, -ver)

    return sorted(set(names), key=key)


def _call_gemini(prompt: str) -> str:
    if not config.GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is not set (use --mock to test without it).")
    from google import genai
    from google.genai import errors as genai_errors
    from google.genai import types

    global _WORKING_MODEL
    client = genai.Client(api_key=config.GEMINI_API_KEY)
    # best model first, every time: a model that was only busy a moment ago may answer now
    models = [config.GEMINI_MODEL] + [m for m in config.GEMINI_FALLBACK_MODELS if m != config.GEMINI_MODEL]
    models = [m for m in models if m not in _SPENT] or ([_WORKING_MODEL] if _WORKING_MODEL else models)
    discovered = waited = busy = False
    gen_config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        temperature=config.GEMINI_TEMPERATURE,
        response_mime_type="application/json",
        max_output_tokens=16384,
    )
    last_exc: Exception | None = None
    i = 0
    while i < len(models):
        model = models[i]
        i += 1
        for attempt in range(1, config.GEMINI_MAX_RETRIES + 1):
            try:
                log.info("Asking %s (attempt %d)", model, attempt)
                resp = client.models.generate_content(model=model, contents=prompt, config=gen_config)
                text = resp.text or ""
                if text.strip():
                    if model != _WORKING_MODEL:
                        log.info("Using Gemini model: %s", model)
                    _WORKING_MODEL = model
                    return text
                raise RuntimeError("empty response")
            except genai_errors.APIError as exc:
                last_exc = exc
                code = getattr(exc, "code", None)
                log.warning("Gemini %s error %s: %s", model, code, str(exc)[:200])
                if code == 429 and "PerDay" in str(exc):
                    _SPENT.add(model)
                    break  # out of quota for today: waiting does not help
                busy = busy or code in (429, 500, 502, 503, 504)
                if code == 429 and attempt >= 2:
                    break
                if code == 503 and attempt >= 2:
                    break  # model overloaded: switch models instead of waiting
                if code in (429, 500, 502, 503, 504):
                    time.sleep(min(60, 8 * attempt * attempt))
                    continue
                if code in (401, 403) and "model" not in str(exc).lower():
                    raise RuntimeError(f"Gemini rejected the API key: {exc}") from exc
                break  # 400/404: try next model
            except Exception as exc:  # network hiccup or empty body
                last_exc = exc
                log.warning("Gemini %s failed: %s", model, exc)
                time.sleep(5 * attempt)
        if i >= len(models) and not discovered:  # configured names all failed: ask Google
            discovered = True
            extra = [m for m in discover_models(client) if m not in models and m not in _SPENT]
            if extra:
                log.info("Discovered available models: %s", ", ".join(extra[:5]))
                models += extra
        if i >= len(models) and busy and not waited:
            waited = True                 # everything busy at once: one patient second round
            log.info("All models are busy; trying again in a minute")
            time.sleep(60)
            i = 0
    raise RuntimeError(f"All Gemini models failed: {last_exc}")


def _sources(names: dict, limit: int) -> str:
    """The Wikipedia articles a script must be written from ("" when they can't be read)."""
    from scripts.fact_check import references

    try:
        refs = references(names)
    except Exception as exc:
        log.warning("No reference text for the writer: %s", str(exc)[:120])
        return ""
    parts = refs.split("\n\n## ")
    return "\n\n## ".join(p[:limit // max(1, len(parts))] for p in parts) if refs else ""


def bank_story(theme: str | None, history: dict, tried: set[str]) -> dict | None:
    """A story from the tested list (assets/story_bank.json): its sources and films are known to exist."""
    bank = read_json(config.STORY_BANK_FILE, default=[]) or []
    told = _norm(" ".join(f"{v.get('title', '')} {v.get('topic_key', '')} {v.get('bank', '')}".replace("-", " ")
                          for v in history.get("videos", [])))

    def fresh(s: dict) -> bool:
        name = _norm(re.sub(r"\(.*?\)", "", s["wikipedia"][0]))
        return s["story"] not in tried and _norm(s["story"]) not in told and name not in told
    pool = [s for s in bank if fresh(s)]
    pool = [s for s in pool if s["theme"] == theme] or pool
    return random.choice(pool) if pool else None


def _lengthen(script: dict, sources: str) -> dict:
    """Some models stop early on long scripts: have the parts rewritten longer, a few at a time."""
    segs = [s if isinstance(s, dict) else {"text": str(s)} for s in script.get("narration_segments") or []]
    lo, hi = config.FORMATS["long"]["words"]
    count = lambda: sum(len(str(s.get("text", "")).split()) for s in segs)
    if len(segs) < 5:
        return script
    for _ in range(2):
        before = count()
        if before >= lo:
            break
        target = math.ceil((lo + hi) / 2 / len(segs))
        log.info("Long script has %d words; asking for fuller parts (about %d words each)", before, target)
        for i in range(0, len(segs), 4):
            group = {k: segs[k]["text"] for k in range(i, min(i + 4, len(segs)))
                     if len(str(segs[k].get("text", "")).split()) < target * 0.9}
            if not group:
                continue
            prompt = f"""This is part of the narration of a calm, emotional history documentary: "{script.get('title', '')}".
Rewrite each numbered part so that it has {target}-{target + 15} words. Keep its meaning, its place in the story and
its warm, simple spoken style: short sentences, the same point of view and tense as the original. Begin the parts
differently from one another and do not use "imagine" or "picture this". Add detail, scene and feeling, but NO fact
that is not in the part itself or in the SOURCES, and never exaggerate a number, distance, size or time. Do not greet, do not repeat other parts, do not end the story early.

THE WHOLE STORY SO FAR:
{chr(10).join(f"{k}: {s.get('text', '')}" for k, s in enumerate(segs))}

SOURCES:
{sources[:9000] or "(none: add only scene and feeling, no new facts)"}

PARTS TO REWRITE: {json.dumps(group, ensure_ascii=False)}
Return ONLY JSON: {{"parts": {{"<number>": "<new text>"}}}}"""
            try:
                parts = _parse_json(_call_gemini(prompt)).get("parts") or {}
            except (ValueError, AttributeError) as exc:
                log.warning("Could not lengthen parts %s: %s", list(group), exc)
                continue
            for k in group:
                new = re.sub(r"\s+", " ", str(parts.get(str(k), "") if isinstance(parts, dict) else "")).strip()
                if len(new.split()) > len(group[k].split()) and len(new.split()) < target * 2.2:
                    segs[k]["text"] = new
        if count() < before * 1.05:
            break
    script["narration_segments"] = segs
    return script


def _parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def pick_title(script: dict) -> str:
    """Keep Gemini's chosen title if it fits; otherwise the best-fitting option."""
    clean = lambda t: re.sub(r"\s+", " ", re.sub(r"[<>#]", "", str(t))).strip().rstrip("?")
    chosen = clean(script.get("title", ""))
    options = [clean(t) for t in (script.get("title_options") or []) if str(t).strip()]
    good = lambda t: 30 <= len(t) <= 70 and re.match(
        r"^(1\d\d\ds?|[A-Z][a-z]{2,8}\.? \d{1,2}, 1\d\d\d)", t)
    if chosen and good(chosen):
        return chosen[:100]
    for t in options:
        if good(t):
            return t[:100]
    return (chosen or (options[0] if options else ""))[:100]


def validate(script: dict, fmt: str) -> dict:
    """Normalise fields and raise ValueError when the script is unusable."""
    required = ["title", "hook", "narration_segments", "description", "tags"]
    for key in required:
        if not script.get(key):
            raise ValueError(f"missing '{key}'")
    segs = []
    for s in script["narration_segments"]:
        if isinstance(s, str):
            s = {"text": s, "visual": ""}
        text = re.sub(r"\s+", " ", str(s.get("text", ""))).strip()
        if text:
            seg = {"text": text, "visual": str(s.get("visual", "")).strip()}
            if s.get("chapter"):
                seg["chapter"] = str(s["chapter"]).strip()[:60]
            segs.append(seg)
    if len(segs) < 3:
        raise ValueError("too few narration segments")
    script["narration_segments"] = segs
    words = sum(len(s["text"].split()) for s in segs)
    lo, hi = config.FORMATS[fmt]["words"]
    if words < lo * 0.6 or words > hi * 1.6:
        raise ValueError(f"narration length {words} words is far outside {lo}-{hi}")
    if fmt == "short" and words > hi * 1.12:  # keep Shorts under ~1:30
        raise ValueError(f"Short narration too long: {words} words; keep it under {hi}")
    formats.finish(script, fmt)
    if fmt == "long" and words < lo * 0.8:  # keep long videos past 8 minutes (mid-roll ads)
        raise ValueError(f"narration too short for an 8+ minute video: {words} words; write at least {lo}")
    script["title"] = pick_title(script)
    script["description"] = re.sub(r"[<>]", "", str(script["description"])).strip()
    tags = script.get("tags") or []
    if isinstance(tags, str):
        tags = tags.split(",")
    script["tags"] = [re.sub(r"[<>,#]", "", str(t)).strip() for t in tags if str(t).strip()]
    queries = script.get("search_queries") or []
    script["search_queries"] = [str(q).strip() for q in queries if str(q).strip()]
    for s in segs:  # make sure every segment has something to search for
        if not s["visual"]:
            s["visual"] = script["search_queries"][0] if script["search_queries"] else script["title"]
    year = str(script.get("year") or "").strip()
    if not year:
        m = re.search(r"\b(1\d\d0s|1\d\d\d)\b", script["title"])
        year = m.group(1) if m else ""
    script["year"] = year
    if script.get("theme") not in config.THEMES:
        script["theme"] = "open_archive"
    script["topic_key"] = str(script.get("topic_key") or script["title"]).strip()
    script["thumbnail_text"] = str(script.get("thumbnail_text") or script["hook"])[:60]
    style = str(script.get("thumbnail_style") or "").strip().lower()
    script["thumbnail_style"] = style if style in config.THUMB_STYLES else "curiosity"
    mast = re.sub(r"[^A-Za-z0-9' -]", "", str(script.get("thumbnail_masthead") or "")).strip().upper()
    script["thumbnail_masthead"] = (mast.split()[0] if mast else "")[:12] or script.get("year", "")
    script["thumbnail_focus"] = re.sub(r"[<>{}\\]", "", str(script.get("thumbnail_focus") or "")).strip()[:60]
    hook = re.sub(r"[<>{}\\]", "", str(script.get("screen_hook") or script["thumbnail_text"])).strip()
    script["screen_hook"] = " ".join(hook.split()[:9]).upper()
    ct = script.get("closing_thought")
    if isinstance(ct, str):
        ct = {"type": "question" if ct.strip().endswith("?") else "idea", "text": ct}
    if not isinstance(ct, dict) or not str(ct.get("text", "")).strip():
        ct = {}
    if ct:
        kind = str(ct.get("type", "")).lower()
        by = re.sub(r"[<>{}\\]", "", str(ct.get("by") or "")).strip()[:60]
        if kind == "quote" and not by:  # an unattributed "quote" is not allowed
            kind = "idea"
        said = re.sub(r"[<>{}\\]", "", re.sub(r"\s+", " ", str(ct["text"]))).strip()
        if len(said) > 200:                    # never cut in the middle of a sentence
            said = said[:200].rpartition(". ")[0]
            said = said + "." if said else ""
        ct = {"type": kind if kind in ("question", "idea", "quote") else "idea",
              "text": said, "by": by if kind == "quote" else ""} if said else {}
    script["closing_thought"] = ct
    clean = lambda v, n: re.sub(r"[<>{}\\]", "", re.sub(r"\s+", " ", str(v or ""))).strip()[:n]
    script["raw_title"] = clean(script.get("raw_title"), 95)
    script["raw_hook"] = " ".join(clean(script.get("raw_hook"), 80).split()[:8]).upper()
    cards = script.get("raw_cards") or []
    script["raw_cards"] = [clean(c, 90) for c in (cards if isinstance(cards, list) else []) if clean(c, 90)][:7]
    script["format"] = fmt
    script["word_count"] = words
    hits = blocked_terms_in(script["title"], script["hook"], script["description"], script["tags"])
    if hits:
        raise ValueError(f"guardrail: topic touches blocked terms {hits}")
    return script


def checked(script: dict, fmt: str) -> dict:
    """Fact-check a valid script: small errors are corrected, a false premise raises ValueError."""
    from scripts.fact_check import verify

    script = verify(script, fmt)
    if script.get("fact_check", {}).get("verdict") == "fixed":
        keep = {k: script[k] for k in ("theme", "source_topics", "fact_check", "bank", "story_format", "style", "content",
                                       "true_films")
                if k in script}
        script = validate(script, fmt)
        script.update(keep)
    return script


def _formats_of(stories: list[dict] | None) -> tuple[str, ...]:
    """Formats that told the same story today: the long video is not built like its Short."""
    return tuple(s["story_format"] for s in stories or [] if s.get("story_format"))


def load(path: Path, fmt: str, stories: list[dict] | None = None) -> dict:
    """Use a hand-written or corrected script instead of drafting one; it passes the same
    validation and fact check. Its "story_format", if it names one, is kept."""
    script = validate(read_json(path), fmt)
    script["fixed_format"] = bool(script.get("story_format"))
    script = checked(formats.assign(script, fmt, load_history(), _formats_of(stories)), fmt)
    write_json(config.SCRIPT_FILE, script)
    SESSION_VIDEOS.append({"title": script["title"], "topic_key": script["topic_key"], "format": fmt,
                           "style": script["style"]})
    log.info("Script loaded: %s (%d words)", script["title"], script["word_count"])
    return script


def generate(fmt: str = config.DEFAULT_FORMAT, mock: bool = False, attempts: int = 5,
             theme: str | None = None, stories: list[dict] | None = None) -> dict:
    """theme: force one of config.THEMES (shorts). stories: for a long-form video,
    the day's short stories to expand into chapters."""
    history = load_history()
    if mock:
        # The sample is short-length; validate it as such whatever the format.
        script = validate(json.loads(json.dumps(MOCK_SCRIPT)), "short")
        script["format"] = fmt
        if theme in config.THEMES:
            script["theme"] = theme
        formats.assign(script, fmt, history)
        SESSION_VIDEOS.append({"topic_key": f"mock-{len(SESSION_VIDEOS)}", "format": fmt, "style": script["style"]})
        write_json(config.SCRIPT_FILE, script)
        log.info("Mock script written: %s", script["title"])
        return script

    avoid_note, refused, tried = "", [], set()
    sources = _sources(stories[0], 14000) if stories and len(stories) == 1 else ""
    last_err: Exception | None = None
    for i in range(1, attempts + 1):
        # after two ideas that failed the checks, take a story whose sources and films are known
        tested = bank_story(theme, history, tried) if not stories and i >= config.STORY_BANK_FROM_ATTEMPT else None
        note = avoid_note
        if tested:
            tried.add(tested["story"])
            log.info("Using a tested story: %s", tested["story"])
            facts = _sources({"wikipedia_topics": tested["wikipedia"], "title": tested["wikipedia"][0]}, 12000)
            note = (f'\nTELL THIS STORY, not another one: "{tested["story"]}" (Wikipedia: '
                    f'{", ".join(tested["wikipedia"])}). Real film of it exists.')
            if facts:
                note += ("\nEvery name, date, number and event must come from this SOURCE TEXT; leave out what it "
                         f"does not say. Tell it warmly, never like an encyclopedia entry.\nSOURCE TEXT:\n{facts}")
        elif sources:
            note += ("\nEvery name, date, number and event must come from the Short above or this SOURCE TEXT; "
                     f"leave out what they do not say.\nSOURCE TEXT:\n{sources}")
        try:
            draft = _parse_json(_call_gemini(build_prompt(fmt, history, note, theme, stories)))
            if fmt == "long":
                draft = _lengthen(draft, sources)
            if tested:
                draft["wikipedia_topics"] = tested["wikipedia"]
                draft["search_queries"] = list(dict.fromkeys(tested["films"] + (draft.get("search_queries") or [])))
            draft_theme = draft.get("theme")
            script = validate(draft, fmt)
            if tested:
                script["bank"] = tested["story"]
            if theme in config.THEMES and not stories and draft_theme not in config.THEMES:
                script["theme"] = theme
            if stories and len(stories) == 1:
                script["theme"] = stories[0].get("theme", "deep-dive")
                script["source_topics"] = [stories[0].get("topic_key")]
            elif stories:
                script["theme"] = "compilation"
                script["source_topics"] = [s.get("topic_key") for s in stories]
            if stories and sum(1 for g in script["narration_segments"] if g.get("chapter")) < 3:
                raise ValueError("long video needs a 'chapter' marker on the first segment of each chapter")
            dup = None if stories else is_duplicate(script, history)
            if dup:
                raise ValueError(f"duplicate: {dup}")
            from scripts.fetch_archive import story_films, true_films
            films = story_films(script)
            good = true_films(script, films)
            log.info("Films found: %d, really about it: %s", len(films), "?" if good is None else len(good))
            if fmt == "short" and i < attempts and not tested:  # viewers come for real film, not photos
                if len(films) < config.MIN_STORY_FILMS or (good is not None and len(good) < config.MIN_TRUE_FILMS):
                    raise ValueError("there is no public-domain FILM about that story, only photos; choose one "
                                     "that was surely filmed")
            script["content"] = formats.content_kind(history, stories)
            script["true_films"] = good or []
            script = checked(formats.assign(script, fmt, history, _formats_of(stories)), fmt)
            write_json(config.SCRIPT_FILE, script)
            SESSION_VIDEOS.append({"title": script["title"], "topic_key": script["topic_key"], "format": fmt,
                                   "style": script["style"]})
            log.info("Script ready: %s (%d words, %d segments)", script["title"],
                     script["word_count"], len(script["narration_segments"]))
            return script
        except (ValueError, json.JSONDecodeError) as exc:
            last_err = exc
            log.warning("Attempt %d rejected: %s", i, exc)
            if stories:  # the long video must stay on the day's story; just fix the problem
                avoid_note = (f"\nYour previous answer was rejected ({exc}). Keep the SAME story, "
                              "fix that problem and follow every rule exactly.")
            else:
                refused.append(str(exc)[:220])
                avoid_note = ("\nThese ideas were already rejected:\n- " + "\n- ".join(refused) + "\nPick a "
                              "different, clearly non-political story that is well documented on Wikipedia and was "
                              "surely filmed, and follow every rule exactly.")
    raise RuntimeError(f"Could not get a valid script after {attempts} attempts: {last_err}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--format", choices=list(config.FORMATS), default=config.DEFAULT_FORMAT)
    ap.add_argument("--mock", action="store_true", help="use a built-in sample (no API key)")
    ap.add_argument("--theme", choices=list(config.THEMES), default=None)
    args = ap.parse_args()
    script = generate(args.format, mock=args.mock, theme=args.theme)
    print(json.dumps(script, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
