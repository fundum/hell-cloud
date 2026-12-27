"""Every story gets the format that suits its content, so no two videos in a row feel the same.

A story FORMAT decides how the story is told: structure, opening, chapters, ending, pace,
music and the kind of voice. A LOOK decides how it appears: fonts, header, caption colours,
film grade, transitions and chapter cards. The writer picks the format that fits the content
from the ones not used lately; the look, the narrator and the wording of the invitations
then rotate. What was used is kept in state/history.json.

Always kept, in every format: the hook at the top of Shorts, colourful captions, the way to
the full video, an invitation to subscribe, and an emotional, peaceful ending.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.utils import before_film, get_logger  # noqa: E402

log = get_logger("format")


def _c(rgb: str) -> str:
    """'#RRGGBB' -> ASS colour."""
    return f"&H00{rgb[5:7]}{rgb[3:5]}{rgb[1:3]}".upper()


def rgb(color: str) -> tuple[int, int, int]:
    """'#RRGGBB' or an ASS colour -> (r, g, b), for the thumbnails."""
    if color.startswith("#"):
        return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    return int(color[8:10], 16), int(color[6:8], 16), int(color[4:6], 16)


ANDREW, AVA, BRIAN, EMMA = (f"en-US-{n}MultilingualNeural" for n in ("Andrew", "Ava", "Brian", "Emma"))
RYAN, SONIA = "en-GB-RyanNeural", "en-GB-SoniaNeural"

# ---------------------------------------------------------------------------
# How a story can be told
# ---------------------------------------------------------------------------
# fits: when the content suits it · short / long: structure for the writer · chapters: how the
# long video's chapter titles read · pace: shot length factor · themes: natural home, used
# only when the writer's choice can't be used.
# What a video offers its viewer. They take turns, so the channel is not only everyday-life stories.
CONTENT: dict[str, str] = {
    "facts": "TRUE FACTS. Pick ONE filmable subject and give the viewer 4 to 6 (long video: 8 to 12) surprising, "
             "well-documented facts about it, each with a concrete number, name, date or comparison. Put the second "
             "best first and the best last. Every fact teaches something new; no fact is only an opinion or a mood.",
    "event": "SOMETHING THAT REALLY HAPPENED. Pick ONE documented event with a place and a date: what led to it, "
             "what happened moment by moment, and what changed because of it. Information first, feelings second. A "
             "job, a habit or a typical day is NOT an event: name the day it happened.",
    "knowledge": "HISTORY KNOWLEDGE. Answer ONE how, why or where-did-it-come-from question about the 1900s so that "
                 "the viewer understands it: how it worked, why people did it, why it ended. Explain causes simply, "
                 "with real numbers and one everyday comparison.",
    "documentary": "A DOCUMENTARY. Take ONE big real subject of the 1900s (a place, a project, a disaster, an expedition, an "
                   "industry, a species) and document it properly: the situation before, the people and decisions, the "
                   "turning points in dated order, the evidence we still have, and what it left behind. Say what is "
                   "known, and say so when something is disputed. A Short covers its single most telling chapter.",
    "story": "A HUMAN STORY. Tell ONE true story through the people who lived it: what they hoped, did and felt.",
}

# formats made of moods and small daily moments: only for human stories
DAILY_LIFE = ("one_day", "letter", "five_small_things")
# formats that suit the other kinds best (any but DAILY_LIFE when these were all used lately)
SUITS = {
    "facts": ("fact_file", "life_of_a_thing", "promise_and_truth", "then_and_now", "mystery"),
    "event": ("countdown", "mystery", "portrait", "fact_file", "how_and_why"),
    "knowledge": ("how_and_why", "step_by_step", "life_of_a_thing", "then_and_now", "mystery"),
    "documentary": ("countdown", "portrait", "life_of_a_thing", "promise_and_truth", "how_and_why", "fact_file"),
}


STORY_FORMATS: dict[str, dict] = {
    "fact_file": {
        "fits": "several surprising, documented facts about one subject",
        "short": "One fact per segment, each more surprising than the last, and each linked to the one before by a "
                 "'but', a 'because' or a contrast. Never read out numbers like a list. The best fact comes last.",
        "long": "Each chapter opens one surprising fact, proves it with what really happened, and explains why it was "
                "so. The facts build on each other until the last one changes how the viewer sees the whole subject.",
        "chapters": "the fact in a few words, e.g. 'It Weighed Thirty Tons', 'Nobody Owned One'",
        "looks": ["bulletin", "atomic", "newsprint"], "voices": [BRIAN, ANDREW, EMMA],
        "mood": "curious", "pace": 0.92,
        "themes": ["wait_that_was_real", "lost_nature_missions", "voices_everyday_life"],
    },
    "how_and_why": {
        "fits": "a how, why or where-did-it-come-from question about the past",
        "short": "Ask the question at once, give the answer most people would guess, show in one step why it is not "
                 "enough, then explain the real answer simply, cause by cause.",
        "long": "Ask one question and answer it layer by layer: what people see, how it worked underneath, why it was "
                "done that way, what it cost, and why it ended. Each chapter answers one question and raises the next.",
        "chapters": "short questions, e.g. 'Why Ice?', 'Who Paid for It?', 'What Ended It?'",
        "looks": ["typewriter", "gallery", "atomic"], "voices": [RYAN, AVA, BRIAN],
        "mood": "curious", "pace": 0.98,
        "themes": ["wait_that_was_real", "lost_nature_missions", "voices_everyday_life"],
    },
    "one_day": {
        "fits": "everyday life, a job, a school, a street or a home: things ordinary people did every day",
        "short": "Live one ordinary day beside the viewer, from first light to evening, in the present tense "
                 "('You wake before the birds'). Each segment is a later moment of the same day. End at night.",
        "long": "Follow one ordinary day of that time from before dawn to night, in the present tense, with the "
                "viewer inside it. Facts and history arrive through what is touched, eaten, paid and heard. It is a "
                "typical day, never an invented named person.",
        "chapters": "a time of day plus a few words, e.g. '5:30 AM: The First Fire', 'Noon: Bread and Tea'",
        "looks": ["scrapbook", "classic", "gallery"], "voices": [ANDREW, EMMA, SONIA],
        "mood": "warm", "pace": 1.1, "themes": ["voices_everyday_life"],
    },
    "mystery": {
        "fits": "a strange object, a puzzling film, an unexplained job or a habit nobody understands today",
        "short": "Open on the strange sight and say plainly that it looks wrong. Give two or three clues, one per "
                 "segment, let the viewer guess, then reveal the answer in the second-to-last segment.",
        "long": "Start with the odd thing on screen and the question it raises. Give the clues one by one, allow one "
                "reasonable wrong guess, reveal the answer about two thirds in, then show why it made sense to them.",
        "chapters": "clues, e.g. 'The First Clue', 'The Wrong Guess', 'What It Really Was'",
        "looks": ["typewriter", "gallery", "bulletin"], "voices": [BRIAN, RYAN, AVA],
        "mood": "curious", "pace": 1.0, "themes": ["wait_that_was_real"],
    },
    "countdown": {
        "fits": "one event with a clear, documented timeline: a launch, a crossing, a collapse, a first broadcast",
        "short": "Tell it as time running out: each segment opens with the time left or the documented time or date, "
                 "and gets closer to the moment. The moment itself is the second-to-last segment; then one quiet line after.",
        "long": "Build towards one moment. Every chapter is closer to it (years before, months, the last day, the last "
                "minutes), then the moment itself, then the silence afterwards. Use only documented dates and times.",
        "chapters": "time markers, e.g. 'Four Months Before', 'The Last Morning', '7:51 AM'",
        "looks": ["bulletin", "classic", "typewriter"], "voices": [BRIAN, ANDREW, RYAN],
        "mood": "rising", "pace": 0.82, "themes": ["lost_nature_missions"],
    },
    "portrait": {
        "fits": "one real, well-documented person whose choices or feelings carry the story",
        "short": "Begin with one small, true gesture or habit of this person, not a birth date. Then what they wanted, "
                 "the moment it became hard, and what they left behind.",
        "long": "A portrait of one person. Begin with a small true gesture, then who they were before anyone knew "
                "them, what they longed for, the turning point, the price, and what remains of them today.",
        "chapters": "stages of a life in plain words, e.g. 'Before Anyone Knew Her', 'The Hard Winter'",
        "looks": ["gallery", "newsprint", "scrapbook"], "voices": [AVA, SONIA, ANDREW, EMMA],
        "mood": "wistful", "pace": 1.15, "themes": ["voices_everyday_life", "lost_nature_missions"],
    },
    "promise_and_truth": {
        "fits": "predictions, world's fairs, concept cars, adverts and inventions that promised a future",
        "short": "Set the promise against what really happened, turn by turn: one segment for what people were "
                 "promised, the next for the truth. End on the part of the dream that did come true.",
        "long": "Swing between the promise and the truth. Let the viewer fall in love with the promise first, then "
                "show what really worked, what never did, and what quietly came true much later.",
        "chapters": "pairs, e.g. 'The Promise', 'The Truth', 'What Came True'",
        "looks": ["atomic", "classic", "newsprint"], "voices": [ANDREW, BRIAN, AVA],
        "mood": "hopeful", "pace": 0.95, "themes": ["wait_that_was_real"],
    },
    "life_of_a_thing": {
        "fits": "one object, machine, vehicle or building that came, was loved and vanished",
        "short": "Tell the thing's life as if it had one: born, wanted by everybody, growing old, gone. End with "
                 "where one can still be found, or with what replaced it.",
        "long": "The biography of an object: the need it was born from, its first owners, its best years, the day "
                "something better arrived, and where the last ones sleep today. People always hold it, repair it, miss it.",
        "chapters": "ages of a life, e.g. 'Born in a Workshop', 'The Golden Years', 'The Last One'",
        "looks": ["newsprint", "atomic", "scrapbook"], "voices": [RYAN, ANDREW, EMMA],
        "mood": "warm", "pace": 1.0, "themes": ["wait_that_was_real", "voices_everyday_life"],
    },
    "step_by_step": {
        "fits": "a process or hidden system: how a call, a letter, a newspaper or a block of ice reached people",
        "short": "Follow one single thing (one call, one letter, one block of ice) through every pair of hands, step "
                 "by step and without stopping, until it arrives.",
        "long": "Follow one single thing through the whole hidden system, hand to hand, from start to arrival. Stop at "
                "each step for the person who did that work, what it asked of them, and what could go wrong.",
        "chapters": "steps on a journey, e.g. 'It Leaves the Lake', 'Across the City', 'At the Kitchen Door'",
        "looks": ["atomic", "bulletin", "typewriter"], "voices": [BRIAN, EMMA, ANDREW],
        "mood": "curious", "pace": 0.88, "themes": ["wait_that_was_real"],
    },
    "letter": {
        "fits": "something lost and missed: a vanished animal, place, sound or way of life with a tender side",
        "short": "Speak the whole narration as a short letter from today to someone or something in the film "
                 "('Dear stranger on the last tram,'). Tell them what happened after the film ended.",
        "long": "Speak it as a letter from today to someone or something seen in the film. Describe what we can see of "
                "them, what they could not know, and what became of their world. Keep every fact documented; the letter "
                "is clearly the storyteller's own.",
        "chapters": "lines of a letter, e.g. 'I Can See You Waving', 'What You Couldn't Know'",
        "looks": ["typewriter", "scrapbook", "gallery"], "voices": [EMMA, SONIA, ANDREW, AVA],
        "mood": "wistful", "pace": 1.2, "themes": ["lost_nature_missions", "voices_everyday_life"],
    },
    "five_small_things": {
        "fits": "a rich place or occasion full of details: a fair, a beach, a road trip, a city, a space station",
        "short": "Notice four or five small, true details one after another, each more surprising than the last, "
                 "spoken naturally ('Look at the hats first'), with the best one kept for the end.",
        "long": "Walk through the place by way of five small true details most people would miss. Each opens a bigger "
                "piece of the story; the fifth changes how the viewer sees the first.",
        "chapters": "the details themselves, e.g. 'The Hats', 'The Smell of the Pier'",
        "looks": ["atomic", "scrapbook", "newsprint"], "voices": [AVA, ANDREW, SONIA],
        "mood": "hopeful", "pace": 0.92, "themes": ["voices_everyday_life"],
    },
    "then_and_now": {
        "fits": "something we still do or still have today, but completely differently",
        "short": "Hold the same moment up in two times: how it was then, how it is now, back and forth, until the "
                 "viewer feels what was gained and what was quietly lost.",
        "long": "Keep crossing between then and now through the same moments (morning, travel, food, talking to the "
                "people we love). No scolding of the present: weigh gently what was gained and what was lost.",
        "chapters": "shared moments, e.g. 'Calling Home', 'The Way to Work'",
        "looks": ["classic", "newsprint", "atomic"], "voices": [EMMA, BRIAN, RYAN],
        "mood": "warm", "pace": 1.0, "themes": ["voices_everyday_life", "wait_that_was_real"],
    },
}

# ---------------------------------------------------------------------------
# How it can look
# ---------------------------------------------------------------------------
# font sizes are factors of the format's normal size (narrow fonts can be larger)
LOOKS: dict[str, dict] = {
    "classic": {
        "header_font": "Montserrat ExtraBold", "header_file": "Montserrat-ExtraBold.ttf", "header_size": 1.0,
        "box": _c("#FFFFFF"), "text": _c("#101010"), "emphasis": _c("#E614B4"),
        "caption_font": {"short": "Montserrat Black Italic", "long": "Montserrat ExtraBold"}, "caption_size": 1.0,
        "colors": ["#FFF000", "#1EE0FF", "#FF5CA8", "#7CFF5C", "#FF8A3D"], "accent": "#FFC83C",
        "grade": config.VINTAGE_FILTER, "transitions": ["fade"], "backdrop": "blur", "overscan": 1.45, "chapter": "badge",
    },
    "newsprint": {
        "header_font": "Abril Fatface", "header_file": "AbrilFatface-Regular.ttf", "header_size": 1.06,
        "box": _c("#F4ECD8"), "text": _c("#1E1A16"), "emphasis": _c("#B3261E"),
        "caption_font": {"short": "Abril Fatface", "long": "Abril Fatface"}, "caption_size": 1.08, "outline": 0.75,
        "colors": ["#FFD34E", "#FF8C6B", "#F7E7B4", "#8FD3C8"], "accent": "#E9B44C",
        "grade": "eq=saturation=0.7:contrast=1.08:gamma=1.0,vignette=PI/6,noise=alls=5:allf=t",
        "transitions": ["fade", "wipeleft", "fade", "wiperight"], "backdrop": "#E6DAC0", "overscan": 1.32, "chapter": "card",
    },
    "typewriter": {
        "header_font": "Special Elite", "header_file": "SpecialElite-Regular.ttf", "header_size": 1.0,
        "header_dy": 0.1, "outline": 0.55,
        "box": _c("#171513"), "text": _c("#F3EAD7"), "emphasis": _c("#FFB73D"),
        "caption_font": {"short": "Special Elite", "long": "Special Elite"}, "caption_size": 1.06,
        "colors": ["#FFB73D", "#9BE3D3", "#FF9A76", "#F6E27A"], "accent": "#FFB73D",
        "grade": "eq=saturation=0.72:contrast=1.1:gamma=0.95,vignette=PI/4.4,noise=alls=6:allf=t",
        "transitions": ["fadeblack", "fade"], "backdrop": "#14110F", "overscan": 1.45, "chapter": "card",
    },
    "atomic": {
        "header_font": "Alfa Slab One", "header_file": "AlfaSlabOne-Regular.ttf", "header_size": 0.88,
        "box": _c("#0F6E74"), "text": _c("#FFF6E3"), "emphasis": _c("#FFB52E"),
        "caption_font": {"short": "Alfa Slab One", "long": "Montserrat ExtraBold"}, "caption_size": 0.9,
        "colors": ["#FFB52E", "#5FE0D5", "#FF7A5C", "#C9F26B"], "accent": "#FFB52E",
        "grade": "eq=saturation=1.02:contrast=1.05:gamma=1.02,vignette=PI/6.5,noise=alls=3:allf=t",
        "transitions": ["slideleft", "fade", "slideright", "circleopen"], "backdrop": "blur", "overscan": 1.6, "chapter": "badge",
    },
    "bulletin": {
        "header_font": "Anton", "header_file": "Anton-Regular.ttf", "header_size": 1.26,
        "box": _c("#FFD21F"), "text": _c("#121212"), "emphasis": _c("#C8102E"),
        "caption_font": {"short": "Anton", "long": "Anton"}, "caption_size": 1.32,
        "colors": ["#FFE14A", "#FF6B57", "#62D2FF", "#FFFFFF"], "accent": "#FFD21F",
        "grade": "eq=saturation=0.86:contrast=1.12:gamma=1.0,vignette=PI/6,noise=alls=4:allf=t",
        "transitions": ["fade", "smoothleft", "smoothup"], "backdrop": "#101418", "overscan": 1.45, "chapter": "badge",
    },
    "gallery": {
        "header_font": "Abril Fatface", "header_file": "AbrilFatface-Regular.ttf", "header_size": 1.06,
        "box": _c("#2B2622"), "text": _c("#F8EFE0"), "emphasis": _c("#E8B75A"),
        "caption_font": {"short": "Montserrat ExtraBold Italic", "long": "Abril Fatface"}, "caption_size": 0.98,
        "colors": ["#F2C46D", "#F3A6A0", "#A9D6E5", "#D9E8A8"], "accent": "#E8B75A",
        "grade": "eq=saturation=0.88:contrast=1.02:gamma=1.03,vignette=PI/5.2,noise=alls=3:allf=t",
        "transitions": ["fade"], "backdrop": "#2B2622", "overscan": 1.3, "chapter": "card",
    },
    "scrapbook": {
        "header_font": "Special Elite", "header_file": "SpecialElite-Regular.ttf", "header_size": 1.0,
        "header_dy": 0.1,
        "box": _c("#FBF3E2"), "text": _c("#3A2A1C"), "emphasis": _c("#C4501B"),
        "caption_font": {"short": "Montserrat Black Italic", "long": "Montserrat ExtraBold"}, "caption_size": 0.96,
        "colors": ["#FFCF70", "#FF9E8A", "#A8E6CF", "#BFD7FF"], "accent": "#FFCF70",
        "grade": "eq=saturation=0.9:contrast=1.0:gamma=1.05,colorbalance=rs=.05:gs=.01:bs=-.05,vignette=PI/5.5,noise=alls=4:allf=t",
        "transitions": ["fade", "smoothright", "fade", "smoothup"], "backdrop": "#D9C6A5", "overscan": 1.32, "chapter": "badge",
    },
}

# ---------------------------------------------------------------------------
# How the real-footage Short (captions, music and two spoken lines) can be cut
# ---------------------------------------------------------------------------
RAW_FORMATS: dict[str, dict] = {
    "explained": {
        "shots": 7, "seconds": 5.5, "stamp": "REAL ARCHIVAL FILM", "number": False,
        "captions": "Say what the viewer is looking at and add context from the story (who, where, why it mattered, "
                    "a number or a consequence).",
    },
    "guess": {
        "shots": 6, "seconds": 5.5, "stamp": "CAN YOU GUESS?", "number": False,
        "captions": "Make it a guessing game: shots 1 to 3 point at something visible and give a clue without naming "
                    "the answer; shot 4 reveals plainly what it is; the later shots add why it mattered.",
    },
    "slow": {
        "words": 10, "shots": 5, "seconds": 6.6, "stamp": "FROM THE ARCHIVES", "number": False,
        "captions": "Very few words, 4 to 10 per shot, quiet and tender, like a note under a photograph: one small true "
                    "fact each, tied to a detail that is really visible.",
    },
    "numbered": {
        "shots": 6, "seconds": 5.2, "stamp": "{n} MOMENTS ON FILM", "number": True,
        "captions": "Each shot is one of the moments of a list: name the detail worth noticing, then what it tells us "
                    "about that time.",
    },
    "diary": {
        "shots": 6, "seconds": 5.8, "stamp": "A DAY ON FILM", "number": False,
        "captions": "Write in the present tense as if walking through the scene: what is happening right now, what is "
                    "heard or felt nearby, what people there do not know yet. Put a date, a number or a name in each.",
    },
}

# ---------------------------------------------------------------------------
# Words that used to be the same in every video
# ---------------------------------------------------------------------------
SHORT_SIGN_OFFS = [
    "The full story is in the description and on our channel. Subscribe, and come back to the 1900s with us.",
    "There is so much more to it. The full video is in the description and on our channel, and if this moved you, subscribe.",
    "The whole story is waiting in the description and on our channel. Subscribe, and we'll keep a seat for you in the past.",
    "We told all of it in the full video, in the description and on our channel. Subscribe, and walk back there with us again.",
    "Want the rest? The full video is in the description and on our channel. Subscribe, and don't let these people be forgotten.",
    "If you'd like to stay a little longer, the full video is in the description and on our channel. Subscribe for the next journey.",
    "This was only a glimpse. The full video is in the description and on our channel. Subscribe, and remember them with us.",
]
LONG_INVITES = [
    "This is Back to the 1900s. If you love travelling back in time with us, subscribe, so you never miss a journey.",
    "You're watching Back to the 1900s. Subscribe, get comfortable, and let's go there together.",
    "Welcome to Back to the 1900s, where we visit the people time forgot. If that sounds like home, subscribe and stay a while.",
    "Here on Back to the 1900s we go back a little every day. Subscribe, and come along.",
    "This is Back to the 1900s. If your heart still lives in old films, subscribe. You're among friends.",
    "Back to the 1900s is a small door into the past. Subscribe, and we'll leave it open for you.",
]
LONG_SIGN_OFFS = [
    "If this took you back in time, subscribe, tell us what you think in the comments, and come back to the 1900s with us tomorrow.",
    "Tell us in the comments what this brought back for you. Subscribe, and we'll go looking for another lost day tomorrow.",
    "If someone in your family remembers this, share it with them, and tell us their story in the comments. Subscribe, and stay close.",
    "Thank you for spending these minutes in the past with us. Subscribe, leave us a memory in the comments, and rest well.",
    "Somewhere, another reel is waiting to be found. Subscribe, tell us in the comments where we should go next, and we'll see you there.",
    "We'll leave the lamp on for you. Subscribe, write to us in the comments, and come back whenever you miss those days.",
]
SHORT_END_LINES = [
    "FULL VIDEO \u25B6 DESCRIPTION & CHANNEL\nSUBSCRIBE FOR MORE 1900s",
    "THE WHOLE STORY \u25B6 DESCRIPTION\nSUBSCRIBE \u00b7 BACK TO THE 1900s",
    "WATCH THE FULL VIDEO \u25B6 CHANNEL\nSUBSCRIBE FOR LOST STORIES",
    "MORE OF THIS \u25B6 DESCRIPTION & CHANNEL\nSUBSCRIBE AND TRAVEL BACK",
]
TAGLINES = [
    "\u23F3 Step back to {year} with Back to the 1900s: real archival film, one forgotten story at a time.",
    "\U0001F39E {year}, on real film. A story most people have never heard.",
    "\U0001F570 For a few minutes, it is {year} again.",
    "\U0001F4FD Real footage from the archives, and the people of {year} who were in it.",
    "\U0001F56F A small, true story from {year}, told slowly.",
]


# ---------------------------------------------------------------------------
# Choosing
# ---------------------------------------------------------------------------
def _pick(options: list, seed: str):
    return options[int(hashlib.md5(seed.encode()).hexdigest(), 16) % len(options)]


OLD_STYLE = {"look": "classic", "voice": config.VOICE}    # every video made before formats existed


def _recent(history: dict, key: str, fmt: str | None = None, n: int = 40) -> list[str]:
    """Values of a style field in past videos, newest first."""
    out = []
    for v in reversed(history.get("videos", [])[-n:]):
        style = v.get("style") or OLD_STYLE
        if style.get(key) and (fmt is None or style.get("kind", v.get("format")) == fmt):
            out.append(style[key])
    return out


def _least_used(options: list[str], recent: list[str], seed: str) -> str:
    """The option used longest ago (never used first); ties are settled by the story itself."""
    age = {o: recent.index(o) if o in recent else 10_000 for o in options}
    best = max(age.values())
    return _pick([o for o in options if age[o] == best], seed)


def allowed(fmt: str, history: dict, not_these: tuple[str, ...] = (), content: str = "story") -> list[str]:
    """Formats the writer may choose from: not the ones of the last few videos of this length,
    nor the one that told the same story today."""
    blocked = set(_recent(history, "format", fmt)[:config.FORMAT_REST]) | set(not_these)
    if content != "story":
        blocked |= set(DAILY_LIFE)
    best = [k for k in SUITS.get(content, ()) if k not in blocked]
    if best:
        return best
    return [k for k in STORY_FORMATS if k not in blocked] or list(STORY_FORMATS)


def content_kind(history: dict, stories: list[dict] | None = None) -> str:
    """What today's videos offer: the kind not used for longest. The long video follows its Short."""
    if stories:
        kind = (stories[0].get("style") or {}).get("content")
        return kind if kind in CONTENT else "story"
    recent = _recent(history, "content", "short")
    return max(CONTENT, key=lambda k: recent.index(k) if k in recent else len(recent) + 1)


def menu(fmt: str, options: list[str]) -> str:
    """The part of the writing prompt that explains the formats on offer."""
    lines = "\n".join(f'  * "{k}" - best for {STORY_FORMATS[k]["fits"]}.\n    HOW: {STORY_FORMATS[k][fmt]}'
                      + (f'\n    CHAPTER TITLES: {STORY_FORMATS[k]["chapters"]}.' if fmt == "long" else "")
                      for k in options)
    return (f"""STORY FORMAT (important: our videos must not all be built the same way)
Look at the content first, then choose the ONE format below that suits it best and return its id
as "story_format". Follow its HOW closely; it decides the structure, the opening after the hook,
the point of view and the order of the segments.
{lines}
Whatever the format: vary how sentences and segments begin, use "imagine" or "picture this" at most
once in the whole script, and do not fall back on the usual order (hook, background, facts, reflection).""")


def frame(fmt: str, seed: str) -> str:
    """The invitations every video carries, worded freshly each time."""
    if fmt == "short":
        return f"""SHORT ENDING: the FINAL segment must leave the viewer moved.
  * Land the story with one emotional, peaceful line that connects that moment in the past to the
    viewer's own life (a tagline, a reflection, or the closing_thought itself; for a quote:
    "As <speaker> put it, ...").
  * Then close, in your own fresh words that suit this story, by saying that the full video is in the
    description and on our channel, and inviting the viewer to subscribe. One or two short sentences,
    nothing after them. For the tone only (do not copy): "{_pick(SHORT_SIGN_OFFS, seed)}\""""
    return f"""CHANNEL FRAME (long videos): the channel takes viewers back in time.
  * Segment 1 is the hook: the most gripping moment or question of the story, told so the viewer must
    know how it ends (an open loop the video pays off later).
  * In segment 2 or 3, where it feels natural for this format, say the channel's name ({config.CHANNEL_NAME})
    and warmly invite the viewer to subscribe, in your own fresh words. For the tone only (do not
    copy): "{_pick(LONG_INVITES, seed)}"
  * The FINAL segment lands an emotional, peaceful reflection that connects the past to the viewer's own
    life, speaks the closing_thought as its own sentence(s) (for a quote: "As <speaker> put it, ..."),
    and ends with a short goodbye in your own words that invites the viewer to subscribe and to write in
    the comments. For the tone only (do not copy): "{_pick(LONG_SIGN_OFFS, seed + "x")}\""""


def finish(script: dict, fmt: str) -> None:
    """Make sure the invitations are really there (some models forget them)."""
    segs, seed = script["narration_segments"], str(script.get("topic_key") or script.get("title"))
    last = segs[-1]["text"].lower()
    if fmt == "short":
        if "subscrib" not in last or not ("description" in last or "channel" in last):
            segs[-1]["text"] = segs[-1]["text"].rstrip() + " " + _pick(SHORT_SIGN_OFFS, seed)
        return
    if "subscrib" not in last:
        segs[-1]["text"] = segs[-1]["text"].rstrip() + " " + _pick(LONG_SIGN_OFFS, seed)
    if len(segs) > 4 and not any("subscrib" in s["text"].lower() for s in segs[:4]):
        segs[1]["text"] = _pick(LONG_INVITES, seed) + " " + segs[1]["text"].lstrip()


def assign(script: dict, fmt: str, history: dict, not_these: tuple[str, ...] = ()) -> dict:
    """Settle the format, look and narrator of a script: script["style"]."""
    seed = str(script.get("topic_key") or script.get("title")) + fmt
    options = allowed(fmt, history, not_these, script.get("content") or "story")
    chosen = str(script.get("story_format") or "").strip().lower()
    if chosen not in STORY_FORMATS or (chosen not in options and not script.get("fixed_format")):
        home = [k for k in options if script.get("theme") in STORY_FORMATS[k]["themes"]] or options
        chosen = _least_used(home, _recent(history, "format", fmt), seed)
    f = STORY_FORMATS[chosen]
    looks, voices = _recent(history, "look"), _recent(history, "voice", fmt)
    # never the look of the video just before, even if this format prefers it
    pool = [x for x in f["looks"] if x not in looks[:2]] or [x for x in f["looks"] if x not in looks[:1]] or f["looks"]
    script["story_format"] = chosen
    script["style"] = {"kind": fmt, "format": chosen, "look": _least_used(pool, looks, seed),
                       "voice": _least_used(f["voices"], voices, seed), "mood": f["mood"],
                       **({"content": script["content"]} if script.get("content") in CONTENT else {})}
    log.info("Format: %s | look: %s | voice: %s | music: %s", chosen, script["style"]["look"],
             script["style"]["voice"], f["mood"])
    return script


def assign_raw(long_script: dict, history: dict) -> dict:
    """Style of the real-footage Short: another cut and another look than the videos before it."""
    seed = str(long_script.get("topic_key")) + "raw"
    looks = [(long_script.get("style") or {}).get("look", "")] + _recent(history, "look")
    kind = _least_used(list(RAW_FORMATS), _recent(history, "format", "raw"), seed)
    if long_script.get("story_format") == "mystery" and "guess" not in _recent(history, "format", "raw")[:3]:
        kind = "guess"
    pool = [x for x in LOOKS if x not in looks[:2]]
    mood = STORY_FORMATS.get(long_script.get("story_format"), {}).get("mood", "warm")
    style = {"kind": "raw", "format": kind, "look": _least_used(pool, looks, seed), "voice": "", "mood": mood}
    log.info("Raw Short format: %s | look: %s", kind, style["look"])
    return style


# ---------------------------------------------------------------------------
# Using it
# ---------------------------------------------------------------------------
def look(style: dict | None) -> dict:
    return LOOKS.get((style or {}).get("look", ""), LOOKS["classic"])


def spec(fmt: str, style: dict | None = None) -> dict:
    """config.FORMATS[fmt] adjusted to the video's format and look."""
    base, lk = config.FORMATS[fmt], look(style)
    pace = STORY_FORMATS.get((style or {}).get("format", ""), {}).get("pace", 1.0)
    out = {**base, "look": lk,
           "shot_max": round(base["shot_max"] * pace, 2),
           "title_font_size": int(base["title_font_size"] * lk["header_size"]),
           "caption_font": lk["caption_font"][fmt],
           "caption_font_size": int(base["caption_font_size"] * lk["caption_size"]),
           "caption_outline": max(1, round(base["caption_outline"] * lk.get("outline", 1.0))),
           "backdrop": lk["backdrop"]}
    if fmt == "short":
        out["fg_overscan"] = lk["overscan"]
        out["header_bottom"] = 0.235 if lk["overscan"] < 1.4 else base["header_bottom"]
    return out


def end_line(seed: str) -> str:
    return _pick(SHORT_END_LINES, seed) if config.SHORT_END_LINE else ""


def tagline(script: dict) -> str:
    # nothing older than film can be promised "on real film"
    lines = [t for t in TAGLINES if "film" not in t and "footage" not in t] if before_film(script) else TAGLINES
    return _pick(lines, str(script.get("topic_key") or script.get("title"))).format(
        year=script.get("year") or "the past")
