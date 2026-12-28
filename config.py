"""Central configuration for the "Back to the 1900s" archival video pipeline.

Everything tunable lives here: channel themes, guardrails, API endpoints,
voice settings and FFmpeg styling. Environment variables override the most
commonly changed values so GitHub Actions can tweak behaviour without edits.
"""
from __future__ import annotations

import os
from pathlib import Path

# Load local secrets from a .env file next to this one (gitignored, never uploaded).
# On GitHub Actions there is no .env; the values come from repository secrets instead.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
except ImportError:  # python-dotenv not installed: plain environment variables still work
    pass

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent
TEMP_DIR = ROOT / "temp"
MEDIA_DIR = TEMP_DIR / "media"
CLIPS_DIR = TEMP_DIR / "clips"
OUTPUT_DIR = ROOT / "output"
STATE_DIR = ROOT / "state"
ASSETS_DIR = ROOT / "assets"
AMBIENT_DIR = ASSETS_DIR / "ambient"

HISTORY_FILE = STATE_DIR / "history.json"
SCRIPT_FILE = TEMP_DIR / "script.json"
VOICE_FILE = TEMP_DIR / "voice.mp3"
CAPTIONS_FILE = TEMP_DIR / "captions.ass"
RAW_CAPTIONS_FILE = TEMP_DIR / "raw_captions.ass"
TIMING_FILE = TEMP_DIR / "voice_timing.json"
MANIFEST_FILE = MEDIA_DIR / "manifest.json"
CREDITS_FILE = OUTPUT_DIR / "credits.txt"
FINAL_VIDEO = OUTPUT_DIR / "final.mp4"
THUMBNAIL_FILE = OUTPUT_DIR / "thumbnail.jpg"
METADATA_FILE = OUTPUT_DIR / "metadata.json"

# ---------------------------------------------------------------------------
# Channel concept
# ---------------------------------------------------------------------------
CHANNEL_NAME = "Back to the 1900s"
CHANNEL_HASHTAG = "#BackToThe1900s"
CHANNEL_TAGLINE = "real archival film, one forgotten story at a time"
# Added to every video's tags (first, so they survive the 500-character limit).
CHANNEL_TAGS = ["back to the 1900s", "history", "time travel history", "old footage",
                "archival footage", "20th century history"]
# One-time channel branding (python scripts/youtube_uploader.py --brand-channel).
CHANNEL_KEYWORDS = ('"back to the 1900s" history "20th century" "archival footage" "old footage" '
                    '"time travel" "forgotten history" "vintage film" documentary "history shorts"')
CHANNEL_DESCRIPTION = (
    "Step back in time. Back to the 1900s brings the past to life with real archival film, "
    "photographs and paintings: true facts, real events, forgotten inventions, lost species, "
    "daring missions and the everyday life of the people who were there.\n\n"
    "New every day: a full documentary, a story Short and a real-footage Short.\n\n"
    "Every story is researched, fact-checked and written by us. All footage is public domain or "
    "openly licensed, with sources credited in every description. Narration uses a synthetic voice.\n\n"
    "Subscribe, and come back to the 1900s with us."
)
# Playlists each video is added to (created automatically if missing).
PLAYLIST_SHORTS = "1900s in 60 Seconds"
PLAYLIST_RAW = "Real Footage: The 1900s, Explained"
PLAYLIST_LONG = "Full Stories: Back to the 1900s"
PLAYLIST_BY_THEME = {
    "voices_everyday_life": "Everyday Life in the 1900s",
    "lost_nature_missions": "Lost Nature & Missions of the 1900s",
    "wait_that_was_real": "Wait, That Was Real? (1900s)",
}

THEMES = {
    "voices_everyday_life": {
        "label": "Voices & Everyday Life",
        "brief": (
            "1900s-1990s street scenes, old daily habits, historical India and world "
            "cultures, oral histories, extinct or endangered languages, forgotten "
            "sounds, markets, trams, festivals, schools, kitchens, fashion, trades; also "
            "how money, food, medicine, language, travel and radio really worked, and "
            "real events that changed ordinary places."
        ),
    },
    "lost_nature_missions": {
        "label": "Lost Nature, Missions & Extinct Species",
        "brief": (
            "16mm expeditions, vanished wildlife and extinct species (thylacine, "
            "passenger pigeon...), Apollo/NASA missions, early ocean and jungle "
            "exploration, polar journeys, Smithsonian field records; also the science "
            "behind them, records, discoveries, storms, eruptions and rescues."
        ),
    },
    "wait_that_was_real": {
        "label": "Wait - That Was Real?",
        "brief": (
            "1960s predictions about the future, disappearing jobs (switchboard "
            "operators, knocker-uppers, ice cutters), bizarre vintage educational "
            "and safety films, pre-internet technology, weird everyday inventions; also "
            "how strange machines worked, odd laws and customs, engineering feats and failures."
        ),
    },
    "open_archive": {
        "label": "Anything From the Archives",
        "brief": (
            "any other true subject of any year up to 1999: old cities, voyages, inventions, sport, music, "
            "cinema, dance, trains, ships, aircraft, bridges, medicine, food, animals, "
            "weather, disasters and rescues, science, art, travel, any country."
        ),
    },
}

TITLE_EXAMPLES = [
    "1958: What a Normal Day in Bombay Looked Like",
    "1964: The Prediction About 2000 That Almost Came True",
    "1936: The Last Thylacine Was Filmed - Here's What It Showed",
    "1920s: The Job That Woke Up Entire Cities",
]

# Light-touch guardrail: keeps topics away from politics and secret material.
# Matched case-insensitively on whole words against the topic's title, hook,
# description and tags, and against archival media titles.
BLOCKED_TERMS = [
    "election", "elections", "electoral", "ballot", "campaign rally", "president",
    "presidential", "prime minister", "parliament", "congressman", "senator",
    "political party", "partisan", "propaganda", "policy debate", "referendum",
    "classified", "declassified", "top secret", "leaked", "leak", "espionage",
    "spy", "spies", "cia", "kgb", "mi6", "coup", "dictator", "regime", "nazi",
    "fascist", "communist party", "hitler", "stalin", "mussolini", "majestic 12",
    "ufo", "conspiracy",
    # fighting and weapons (the channel owner's rule); civilian life in wartime is allowed
    "military", "army", "soldier", "soldiers", "troops", "infantry", "battlefield", "battle of", "warfare",
    "invasion", "warship", "warships", "bomber", "bombers", "bombing", "missile",
    "missiles", "weapon", "weapons", "atomic bomb", "nuclear test",
]

# Footage that is never used: real deaths and injuries, cruelty, nudity, racist caricature.
# Matched on a film's title, subjects and full description (regular expressions). The archive
# itself warns about many of these films with "CONTENT ADVISORY".
SENSITIVE_FOOTAGE = [
    r"content (?:advisory|warning)", r"viewer discretion", r"disturbing", r"gruesome", r"grisly", r"gory", r"gore",
    r"graphic (?:footage|content|violence|images?|scenes?|depictions?)", r"mutilat\w+", r"corpses?", r"cadavers?",
    r"dead (?:bod(?:y|ies)|people|victims?)", r"autops(?:y|ies)", r"atrocit(?:y|ies)", r"massacres?",
    r"(?:concentration|death|extermination) camps?", r"holocaust", r"lynch(?:ing|ings|ed)", r"suicides?",
    r"nud(?:e|es|ity|ist|ists)", r"strip-?tease\w*", r"stag (?:film|movie|reel)s?", r"erotic\w*", r"porn\w*",
    r"venereal", r"blackface", r"minstrel shows?", r"racist",
    r"signal 30", r"mechanized death", r"wheels of tragedy", r"highways? of agony", r"red asphalt",
]

# Internet Archive: curated public-domain film collections are searched first
# (Prelinger educational/industrial films, Universal Newsreels, US government films ...).
ARCHIVE_TRUSTED_COLLECTIONS = ["prelinger", "ephemera", "fedflix", "nasa", "universal_newsreels",
                               "home_movies", "usgovernmentdocuments", "prelinger_library",
                               "classic_tv_commercials", "educationalfilms"]

# Open (non-curated) Internet Archive search for VIDEO is off by default: user uploads
# are sometimes mislabeled as CC (e.g. TV shows) and could trigger Content ID claims.
ARCHIVE_OPEN_VIDEO_SEARCH = os.getenv("ARCHIVE_OPEN_VIDEO_SEARCH", "false").lower() == "true"
# Pictures: only museums and libraries that release their own scans; community uploads often carry
# a "public domain" label nobody checked.
ARCHIVE_IMAGE_COLLECTIONS = ["clevelandart", "metropolitanmuseumofart-gallery", "brooklynmuseum",
                             "flickrcommons", "smithsonian", "nasa", "usgovernmentdocuments"]
# Films from 1978 on are copyrighted without any notice, so a "public domain" label on them is only
# believed in these collections (government films, and home movies released by their owners).
ARCHIVE_MODERN_OK = {"nasa", "fedflix", "usgovernmentdocuments", "home_movies", "prelinger"}

# Internet Archive photo results: skip scanned paperwork, keep real pictures.
ARCHIVE_IMAGE_EXCLUDE = ["files", "file", "document", "documents", "report", "memo",
                         "letter", "newsletter", "magazine", "catalog", "manual", "book"]

# ---------------------------------------------------------------------------
# Gemini (script + metadata)
# ---------------------------------------------------------------------------
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
# Tried in order after GEMINI_MODEL. If none exist for this API key, the script asks
# Google which models are available and picks the newest text "flash" model itself.
# (gemini-2.5-flash / -lite are retired for new users; see AI Studio deprecations.)
GEMINI_FALLBACK_MODELS = [
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]
GEMINI_TEMPERATURE = 1.0
GEMINI_MAX_RETRIES = 3          # per model, for 429/5xx
HISTORY_PROMPT_LIMIT = 80       # most recent titles shown to Gemini
# Fact check every script before it is rendered (scripts/fact_check.py).
FACT_CHECK = os.getenv("FACT_CHECK", "true").lower() == "true"
FACT_CHECK_REQUIRED = os.getenv("FACT_CHECK_REQUIRED", "true").lower() == "true"  # no check -> no publish
FACT_CHECK_GROUNDED = os.getenv("FACT_CHECK_GROUNDED", "true").lower() == "true"  # Google Search grounding
FACT_CHECK_TIMEOUT_MS = 120_000
FACT_CHECK_ROUNDS = 3           # check, correct, re-check

# ---------------------------------------------------------------------------
# Output formats
# ---------------------------------------------------------------------------
FORMATS = {
    "short": {
        "width": 1080,
        "height": 1920,
        "words": (100, 200),          # content decides: ~40 s for a simple story, up to ~1:30 for a rich one
        "segments": (4, 8),
        "shot_max": 4.0,              # seconds per visual before cutting (long enough to watch)
        "crossfade": 0.4,             # snappier transitions for Shorts
        "fg_overscan": 1.45,          # fit-in-frame scale for mismatched aspect
        "caption_font_size": 82,
        "caption_outline": 6,
        "caption_margin_v": 600,      # keep above Shorts UI
        "caption_margin_lr": (90, 150),
        "caption_max_words": 4,
        "caption_max_chars": 22,
        "caption_highlight": True,
        "caption_pop": 112,           # active word grows 12%
        "caption_upper": True,        # bold italic uppercase captions (Shorts style)
        "caption_font": "Montserrat Black Italic",
        "title_on_screen": True,      # hook header pinned at the top of Shorts
        "title_font_size": 88,
        "title_box_pad": 22,
        "title_margin_lr": 60,
        "title_margin_v": 190,        # never higher than this (Shorts top bar)
        "header_bottom": 0.225,       # header box ends where the footage band starts
        "year_font_size": 120,
        "year_margin_v": 300,
    },
    "long": {
        "width": 1920,
        "height": 1080,
        "words": (1300, 1550),        # Gemini lands ~10% short: ~8.5-10 min at the calm pace (8+ min for mid-rolls)
        "segments": (15, 20),
        "shot_max": 7.0,
        "crossfade": 0.6,
        "fg_overscan": 1.0,
        "caption_font_size": 54,
        "caption_outline": 3,
        "caption_margin_v": 70,
        "caption_margin_lr": (200, 200),
        "caption_max_words": 8,
        "caption_max_chars": 46,
        "caption_highlight": True,
        "caption_pop": 106,
        "caption_upper": False,
        "caption_font": "Montserrat ExtraBold",
        "title_on_screen": False,     # long videos: year badge for the opening seconds
        "title_font_size": 52,
        "title_box_pad": 12,
        "title_margin_lr": 120,
        "title_margin_v": 60,
        "year_font_size": 96,
        "year_margin_v": 70,
    },
}
DEFAULT_FORMAT = os.getenv("VIDEO_FORMAT", "short")

# ---------------------------------------------------------------------------
# Archival media sources (all free, documented JSON APIs)
# ---------------------------------------------------------------------------
NASA_SEARCH_URL = "https://images-api.nasa.gov/search"
NASA_ASSET_URL = "https://images-api.nasa.gov/asset/{nasa_id}"
NASA_DETAILS_URL = "https://images.nasa.gov/details/{nasa_id}"
NASA_YEAR_END = 1999

WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"

ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
ARCHIVE_METADATA_URL = "https://archive.org/metadata/{identifier}"
ARCHIVE_DOWNLOAD_URL = "https://archive.org/download/{identifier}/{filename}"
ARCHIVE_DETAILS_URL = "https://archive.org/details/{identifier}"

LOC_SEARCH_URL = "https://www.loc.gov/photos/"
LOC_DATES = "1600/1999"

# Provider order when nothing in the query suggests otherwise (stills).
PROVIDER_ORDER = ["wikimedia", "archive", "loc", "nasa"]
# Moving footage: Internet Archive (Prelinger, newsreels) first.
VIDEO_PROVIDER_ORDER = ["archive", "wikimedia", "nasa"]
SPACE_KEYWORDS = [
    "apollo", "nasa", "rocket", "moon", "lunar", "astronaut", "space", "orbit",
    "gemini mission", "mercury mission", "saturn v", "shuttle", "satellite",
    "skylab", "launch", "mars", "planet",
]

# Licenses: public domain / CC0 / CC BY always; CC BY-SA only if enabled.
ALLOW_CC_BY = True
ALLOW_CC_BY_SA = os.getenv("ALLOW_CC_BY_SA", "false").lower() == "true"

# Download limits
MIN_IMAGE_SIDE = 480               # px, shorter side
MAX_IMAGE_BYTES = 40 * 1024 * 1024
WIKIMEDIA_THUMB_WIDTH = 2560
VIDEO_CLIP_SECONDS = 30            # length trimmed from remote archival films
# Other parts of a long film already found for the story (fractions of its running time; the
# first part starts at 20%). More of the right film beats a photo, or the same shot twice.
FILM_PARTS = (0.45, 0.70, 0.32, 0.58, 0.82)
FILM_PART_MIN_SECONDS = 150        # only films at least this long are cut into parts
# Next choice: real film of everyday life from the same years, matching what is being said.
ERA_FILM_WORDS = ["street", "family", "city", "people", "work", "train", "home", "factory", "farm", "car"]
# Photos: at most this share of a video's shots. Film comes first; a photo is used for a real person
# the narration names, and for parts no film fits.
MAX_STILL_SHARE = {"short": 0.1, "long": 0.12}
# Stories may come from any year up to 1999. Before this year nothing was filmed: such a story is shown with
# later film of its places, objects, animals and crafts, plus many more paintings, prints and early photos.
FIRST_FILM_YEAR = 1895
OLD_STILL_SHARE = 0.45
# Film editor step (scripts/storyboard.py): what counts as a usable frame, and how many
# moments Gemini looks at when matching the pictures to the words.
FRAME_MIN_LUMA, FRAME_MAX_LUMA, FRAME_MIN_CONTRAST = 34, 225, 20
STORYBOARD_FRAMES = {"short": 60, "long": 150}
# Every video gets the format that suits its content (scripts/formats.py); a format rests for this
# many videos of the same length before it may be used again.
FORMAT_REST = 4
SHORT_FILM_HEIGHT = 0.42           # Shorts: the film fills at least this share of the screen height
# Stories whose Wikipedia sources and public-domain films were tested. Used when the writer's own
# ideas fail the checks, so a day is never lost.
STORY_BANK_FILE = ASSETS_DIR / "story_bank.json"
STORY_BANK_FROM_ATTEMPT = 3
MIN_TRUE_FILMS = 3                 # films that, judged by title and description, really show the story's own subject
# Scout (scripts/scout.py): look through whole films by their preview frames, download only the
# chosen seconds. SCOUT=false goes back to fetching clips segment by segment.
SCOUT = os.getenv("SCOUT", "true").lower() == "true"
SCOUT_QUERIES = 26                 # search phrases used to find films
SCOUT_FILMS = {"short": 14, "long": 24}       # films about the story to look through
SCOUT_ERA_FILMS = {"short": 5, "long": 9}     # plus everyday film of the same years
SCOUT_LOOKS = {"short": 16, "long": 18}       # preview frames per film
SCOUT_GRABS = 6                    # frames per film from sources without previews (NASA, Wikimedia)
SCOUT_BATCH = 30                   # previews Gemini describes per request
SCOUT_PARTS = 7                    # narration parts matched per request
SCOUT_MIN_CHOICE = 1.3             # usable moments needed per shot
SCOUT_DOWNLOADS = 4                # parallel clip downloads
STORYBOARD_BATCH = 20              # frames Gemini describes per request
STORYBOARD_MIN_FIT = 6             # parts whose pictures fit the words worse than this (0-10) get a new film search
STORYBOARD_SEARCHES = {"short": 3, "long": 7}   # at most this many of those searches
STORYBOARD_FETCH_SECONDS = 300     # time allowed for them
SAME_SCENE = 0.88                  # picture correlation above which two moments of a film are the same scene
EXTRA_FILM_PARTS = {"short": 4, "long": 6}   # extra film sections for the editor to choose from
MIN_STORY_FILMS = 2                # a Short's story needs this many films about it, or another is written
# Moving footage first: every shot tries a film clip before falling back to a still.
# One downloaded clip feeds several shots (cut from different points in the clip).
SHOTS_PER_CLIP = 4                 # cuts planned per clip when footage is plentiful
MAX_CLIP_CUTS = 6                  # most cuts from one clip (fewer when it is too short for fresh ones)
MAX_VIDEOS = {"short": int(os.getenv("MAX_VIDEOS_SHORT", "22")),
              "long": int(os.getenv("MAX_VIDEOS_LONG", "50"))}
REMOTE_TRIM_TIMEOUT = 150          # seconds for ffmpeg to grab a remote clip
SEARCH_RESULTS_PER_QUERY = 12
MAX_ASSET_REUSE = 2                # times one still may appear (new motion)

# Contact-free, generic client identity. Override USER_AGENT to add your own
# contact URL/email if Wikimedia ever asks (recommended by their API policy).
USER_AGENT = os.getenv(
    "USER_AGENT",
    "ArchivalDocPipeline/1.0 (open-source educational video tool; python-requests)",
)
# Minimum seconds between requests to the same host (avoids 429 bans;
# loc.gov blocks clients that exceed ~20 requests / 10 s).
HOST_MIN_INTERVAL = {
    "www.loc.gov": 1.2,
    "loc.gov": 1.2,
    "tile.loc.gov": 0.5,
    "commons.wikimedia.org": 1.5,
    "upload.wikimedia.org": 0.2,
    "archive.org": 0.5,
    "images-api.nasa.gov": 0.3,
}
HTTP_TIMEOUT = 45
DOWNLOAD_MAX_SECONDS = 90         # wall-clock cap per file download
FETCH_BUDGET_SECONDS = int(os.getenv("FETCH_BUDGET_SECONDS", "1200"))  # then reuse what we have

# ---------------------------------------------------------------------------
# Voice (edge-tts)
# ---------------------------------------------------------------------------
VOICE = os.getenv("TTS_VOICE", "en-US-AndrewMultilingualNeural")
VOICE_FALLBACK = "en-GB-RyanNeural"
# Calm, unhurried storytelling: Shorts stay lively, long videos slow down and breathe.
VOICE_RATE_BY_FORMAT = {"short": "+0%", "long": "-7%"}
VOICE_RATE = VOICE_RATE_BY_FORMAT["short"]
VOICE_PITCH = "-3Hz"               # slightly deeper, warmer
VOICE_VOLUME = "+0%"
SEGMENT_GAP_BY_FORMAT = {"short": 0.35, "long": 0.8}   # pause between segments (s)
SEGMENT_GAP = SEGMENT_GAP_BY_FORMAT["short"]
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"
SILENCE_TRIM = (
    "areverse,silenceremove=start_periods=1:start_threshold=-50dB:"
    "start_silence=0.12,areverse"
)

# ---------------------------------------------------------------------------
# FFmpeg styling
# ---------------------------------------------------------------------------
FPS = 30
CROSSFADE = 0.6                    # seconds
KEN_BURNS_ZOOM = 0.10              # +10% over a shot: subtle
STILL_SUPERSAMPLE = 2              # render stills at 2x to avoid zoompan jitter
OUTRO_PAD = 1.0                    # seconds of picture after narration ends
VINTAGE_FILTER = "eq=saturation=0.82:contrast=1.05:gamma=0.98,vignette=PI/5,noise=alls=4:allf=t"
AMBIENT_VOLUME_DB = -24
NARRATION_MUSIC = os.getenv("NARRATION_MUSIC", "true").lower() == "true"  # original score under the voice
NARRATION_MUSIC_DB = -12           # ~-20 dB under the voice: felt, not heard over the words
CHAPTER_BADGE_SECONDS = 5.0        # long videos: "1956 | CHAPTER" lower-third at each chapter
CLIP_PRESET = "veryfast"
CLIP_CRF = 16
FINAL_PRESET = os.getenv("FINAL_PRESET", "veryfast")
FINAL_CRF = 22
FINAL_MAXRATE = {"short": "10M", "long": "12M"}  # grain is costly; keep uploads sane
AUDIO_BITRATE = "192k"
XFADE_GROUP = 12                   # shots joined per pass (memory friendly)

CAPTION_FONT = "Arial"             # Liberation Sans is used on Linux runners
CAPTION_PRIMARY = "&H00FFFFFF"     # ASS colours: &HAABBGGRR
CAPTION_HIGHLIGHT = "&H003CC8FF"   # amber
HEADER_FONT = "Montserrat ExtraBold"   # header, caption and box colours of each look: scripts/formats.py
CAPTION_OUTLINE = "&H00000000"
CAPTION_SHADOW = "&H96000000"
YEAR_BADGE_BG = "&H003CC8FF"
YEAR_BADGE_TEXT = "&H00101010"
YEAR_BADGE_SECONDS = 3.5

# Thumbnail
THUMB_LONG_SIZE = (1280, 720)
THUMB_SHORT_SIZE = (1080, 1920)
THUMB_MAX_BYTES = 2 * 1024 * 1024  # YouTube limit
THUMB_BADGE_RGB = (255, 200, 60)
THUMB_RED_RGB = (235, 30, 35)
THUMB_STYLES = ("curiosity", "face", "editorial", "magazine")   # Gemini picks one per story
CUTOUT_MODEL = "u2net_human_seg"   # rembg model for the magazine pop-out (cached in ~/.u2net)
MAGAZINE_ACCENTS = {               # accent box colour per theme
    "voices_everyday_life": (32, 92, 62),     # forest green
    "lost_nature_missions": (28, 70, 110),    # deep blue
    "wait_that_was_real": (170, 30, 32),      # deep red
}
THUMB_ZOOM_HEADROOM = 1.6          # upscale frames enough for a 1.6x focus zoom to stay sharp
SR_MODEL_FILE = ASSETS_DIR / "models" / "FSRCNN_x4.pb"
SERIF_FONT_FILE = ASSETS_DIR / "fonts" / "PlayfairDisplay-Variable.ttf"
VISION_TIMEOUT_MS = 60_000          # cap each Gemini vision call (overloaded models can hang)
THUMB_FOCUS_CIRCLE = os.getenv("THUMB_FOCUS_CIRCLE", "true").lower() == "true"  # red ring on the subject

FONT_CANDIDATES_BOLD = [
    str(ASSETS_DIR / "fonts" / "Montserrat-ExtraBold.ttf"),
    "C:/Windows/Fonts/impact.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]

# ---------------------------------------------------------------------------
# YouTube
# ---------------------------------------------------------------------------
YOUTUBE_PRIVACY = os.getenv("YOUTUBE_PRIVACY", "public")
# Shown under the header for the last seconds of each Short ("" = off; "\n" = new line). Its wording,
# like the spoken invitations, changes from video to video (scripts/formats.py).
# YouTube makes links in Shorts descriptions non-clickable, so the channel is named too.
SHORT_END_LINE = "FULL VIDEO \u25B6 DESCRIPTION & CHANNEL\nSUBSCRIBE FOR MORE 1900s"
SHORT_END_LINE_SECONDS = 4.5
SUBSCRIBE_BADGE = "\u25B6 SUBSCRIBE \u00B7 BACK TO THE 1900s"   # on screen as each invite is spoken
SUBSCRIBE_BADGE_SECONDS = 6.0
# Real-footage Short (daily, after the long video): key film moments, edited with captions
# that explain every shot and original music, with two short spoken lines (RAW_VOICE).
# When YouTube refuses an upload because of its daily limit (or with --hold), the finished videos
# wait here and the next daily run publishes them instead of making new ones.
NEXT_STORY_FILE = STATE_DIR / "next_story.json"   # {"scripts": folder}: the next daily run tells this story
PENDING_FILE = STATE_DIR / "pending.json"
PENDING_DIR = ROOT / "pending"     # where the workflow unpacks them
RAW_SHORT = os.getenv("RAW_SHORT", "true").lower() == "true"
RAW_CLIPS = 7                      # shots in the raw Short
RAW_MIN_CLIPS = 4                  # fewer film moments than this -> skip the raw Short
RAW_CLIP_SECONDS = 5.5             # long enough to watch, short enough to keep pace
RAW_MOMENTS = 28                   # moments of the long video shown to Gemini to pick the raw shots from
RAW_MAX_SOURCE_CLIPS = 10          # film clips sampled for key moments (3 frames each)
RAW_AMBIENT_DB = -14               # projector ambience when there is no music
RAW_MUSIC = os.getenv("RAW_MUSIC", "true").lower() == "true"   # original score (scripts/music.py)
RAW_VOICE = os.getenv("RAW_VOICE", "true").lower() == "true"   # two spoken lines: a hook and a closing fact
RAW_DUCK = 0.3                     # music level while they are spoken
RAW_MUSIC_DB = -6
RAW_AMBIENT_UNDER_MUSIC_DB = -20
RAW_ZOOM = 0.08                    # slow push-in / pull-out per shot (8%)
RAW_HOOK_FREEZE = 1.2              # the opening moment freezes for a beat (s)
# Daily batch publishing (YouTube scheduled publishing).
# "now" = uploaded as public at the slots below, by a run that waits for them (a slot already past: at once); "peak" = fixed peak-hour slots below; a number = that many hours between videos;
# "0" = everything public as soon as it uploads, at any hour.
PUBLISH_SCHEDULE = os.getenv("PUBLISH_SCHEDULE", "now")
PEAK_TIMEZONE_OFFSET_HOURS = 5.5   # slots are written in IST (UTC+5:30)
# Hours after midnight (IST) of the run day; >24 means the next day.
# Daily plan: "focused" = 1 Short + 1 long deep dive on the SAME story (theme rotates
# by day); "variety" = 3 Shorts (one per theme) + 1 long video with 3 chapters.
DAILY_PLAN = os.getenv("DAILY_PLAN", "focused")
PEAK_SLOTS_BY_PLAN = {              # the times the channel owner chose; nothing goes public at night
    "focused": {
        "short_1": 10.0,   # 10:00 AM IST - story Short
        "long":    13.0,   # 1:00 PM IST - full video
        "raw":     17.0,   # 5:00 PM IST - raw-footage Short, the full video is already live
    },
    "variety": {
        "short_1": 9.0,
        "short_2": 14.0,
        "short_3": 19.0,
        "long":    20.0,   # after the Shorts it combines
    },
}
PUBLISH_GAP_HOURS = float(os.getenv("PUBLISH_GAP_HOURS", "1.5"))   # "now": pause between two videos going public
MAX_RUN_HOURS = 5.2                # GitHub stops a job after 6 h: a later slot is left to the second job
DAY_STARTS, DAY_ENDS = 8, 22       # IST hours in which "now" may publish
PEAK_LAST_HOUR = 14.0              # a run that starts after 2 PM IST makes the next day's videos
PEAK_SLOTS = PEAK_SLOTS_BY_PLAN.get(DAILY_PLAN, PEAK_SLOTS_BY_PLAN["focused"])
YOUTUBE_CATEGORY_ID = "27"         # Education
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",  # edit privacy of existing videos
]
YOUTUBE_LANGUAGE = "en"
YOUTUBE_SYNTHETIC_MEDIA = os.getenv("YOUTUBE_SYNTHETIC_MEDIA", "false").lower() == "true"
