# Back to the 1900s: automated archival history videos

A zero-cost pipeline that writes, narrates, assembles and uploads 20th-century archival history videos. It uses Python, FFmpeg and GitHub Actions, and every service it calls is free.

**Daily batch (`python main.py --daily`, the workflow default): one story, told twice.**

1. One **Short** (1080x1920) that sparks curiosity. The theme rotates by day: Voices & Everyday Life → Lost Nature & Missions → "Wait, That Was Real?".
2. One **long-form video** (1920x1080, 8–10 minutes) that tells the **full story** behind that Short in 4–6 chapters, with YouTube chapter timestamps in the description.
3. One **real-footage Short** with a caption that teaches a fact on every shot and two short spoken lines (a hook and a closing fact), edited into a new piece so it is not "reused content": the story's most important film moments (Gemini vision ranks frames from the whole video; each cut starts just before its key moment, the strongest one opens and freezes for a beat), slow push-in / pull-out moves on every shot, a caption on every shot that explains what you see with context from the story (Gemini vision looks at each shot), the closing question as an end card, and an **original music score composed in code for each video** (`scripts/music.py`, so no licences and no Content ID claims) under the projector sound. It reuses the long video's footage, so it needs no extra downloads. Set `RAW_SHORT=false` to turn it off, `RAW_MUSIC=false` for projector sound only.

**No two videos are built the same** ([scripts/formats.py](scripts/formats.py)): the writer looks at the content and picks the story format that suits it, from the ones not used in the last `FORMAT_REST` videos.

| Story format | Suits | Music |
|---|---|---|
| `one_day` | everyday life, hour by hour | warm |
| `mystery` | a strange object or film: clues, then the answer | curious |
| `countdown` | an event with a clear timeline | rising |
| `portrait` | one real person | wistful |
| `promise_and_truth` | predictions, concept cars, adverts | hopeful |
| `life_of_a_thing` | an object that came, was loved and vanished | warm |
| `step_by_step` | a hidden system, hand to hand | curious |
| `letter` | something lost, spoken as a letter | wistful |
| `five_small_things` | a rich place seen through its details | hopeful |
| `then_and_now` | what we still do, but differently | warm |

The format sets the structure, opening, chapter titles, pace and music mood. The look (seven of them: fonts, header, caption colours, film grade, transitions, chapter cards), the narrator (six voices) and the wording of the invitations rotate as well, and never repeat back to back. The thumbnail uses the fonts and colours of its video's look. The real-footage Short has five cuts of its own: explained, a guessing game, slow, numbered, a diary. The long video never uses the format of its Short. A script file can fix its format with `"story_format"`. What was used is kept in `state/history.json`.

**Finished videos are never lost:** YouTube limits how many videos a channel may upload in a day. When it refuses one, the finished video stays in the run's artifact, `state/pending.json` remembers it, and the next daily run publishes it instead of making new videos. `--hold` (workflow input `hold`) uses the same queue on purpose: build now, look at the `sheets-N` artifact, let the next daily run publish.

**Choosing the next story:** put `{"scripts": "scripts_ready/<folder>"}` in `state/next_story.json` and the next daily run tells that story (`short.json` + `long.json`). It is used once; if it fails, a new story is written instead. No computer needs to be on: everything runs on GitHub.

**Fact check before publishing:** every script (Short, long video, and the real-footage Short's titles and captions) goes through `scripts/fact_check.py` before anything is rendered. Gemini compares it with the Wikipedia articles on the story (plus Google Search when the quota allows): years, names, places, numbers, quotes, whether the footage claimed could exist (e.g. no film of an animal after its extinction), and whether an advert or prototype is being told as if it really worked. Atmosphere, reflections and questions are storytelling and are left alone. Small errors are corrected and re-checked; a false or unsupported premise rejects the story and a new one is written. After rendering, a video whose picture or sound does not run the full length is refused too. If the checker can't be reached, nothing is published (`FACT_CHECK_REQUIRED=false` to publish anyway).

**Five kinds of content take turns** (`CONTENT` in `scripts/formats.py`). The themes are starting points, not limits: any true subject of any year up to 1999 is allowed. Stories from before film (`FIRST_FILM_YEAR`) use later film of their places and things plus up to 45% paintings, prints and early photos, and never claim the event was filmed. The kinds: true facts, something that really happened, history knowledge (how and why), a documentary, and a human story. The day's Short and long video share the kind; daily-life formats are only used for human stories.

**Film first, a few photos:** a Short's story is only accepted when real film about it exists in the archives (`MIN_STORY_FILMS`), and Gemini must confirm from the titles and descriptions that at least 3 of them show the story's own subject (`MIN_TRUE_FILMS`). The scout (`scripts/scout.py`) looks through 20-30 whole films about the story and its years, using the small preview frames the Internet Archive publishes for every 30-60 seconds of film. Gemini describes each moment, matches the descriptions to the narration and picks the opening; parts that nothing fits get another search. Only the chosen seconds are downloaded, each shot starts after a scene change, and no moment is shown twice. When there is too little to choose from, the older clip-by-clip method takes over (films about the story, other parts of them, then everyday film of the same years). Photos are the last resort: never in Shorts, at most 6% of a long video's shots (`MAX_STILL_SHARE`).

A photo is used where it is honest and better than film: a real person when the narration names them, and parts no film fits (at most about 1 shot in 9, `MAX_STILL_SHARE`). Gemini checks each photo against its title and the words, and a stranger is never shown while a real person is named.

**Never on screen:** real deaths and injuries, cruelty, nudity, racist caricature. Films whose archive title, subjects or description warn of these are skipped (`SENSITIVE_FOOTAGE`), and one such frame rules out its whole film.

**A day is never lost:** after two story ideas that fail the checks, the writer takes a story from `assets/story_bank.json`, a list whose Wikipedia sources and public-domain films were tested, and writes it from the source text.

**Channel comments:** each daily run posts the channel's own comment on the previous day's videos once they are public: on Shorts the full video's name and link first, then the closing question and a subscribe invite. (YouTube shows links in Shorts comments as plain text, which is why the name is there too.) The API can't pin comments: pin them in YouTube Studio.

Each video goes public at a fixed time in India, never at night. The two Shorts are hours apart so they don't compete, and the long video sits between them:

| Video | IST | US Eastern |
|---|---|---|
| Raw-footage Short | 9:00 AM | 10:30 PM, day before |
| Long video (full story) | 3:00 PM | 4:30 AM |
| Short | 7:00 PM | 8:30 AM |

Both upload straight away and YouTube publishes each at its time, so nothing waits on GitHub. The 5 PM run makes the next day's videos. A run that starts before 2 PM IST uses the same day; a slot that has already passed then goes public immediately. Edit `PEAK_SLOTS_BY_PLAN` in `config.py` to change the times. To go back to 3 Shorts (one per theme) + 1 long video with 3 chapters, set `DAILY_PLAN=variety`.

**How the channel tells YouTube "we take you back in time":**
- Every long video opens with "This is Back to the 1900s. Let's go back to <year>." and ends with a question, idea or real quote to think about (also shown on screen), then "Tell us what you think in the comments, and come back to the 1900s with us tomorrow."
- Every description starts with "⏳ Step back to <year> with Back to the 1900s…", includes the closing question, and leads with `#BackToThe1900s #History #<decade>`.
- Every video gets the channel tags (`CHANNEL_TAGS`) plus its year and decade.
- Videos are added to playlists automatically (created if missing): Shorts go into "1900s in 60 Seconds", real-footage Shorts into "Real Footage: The 1900s, Explained"; long videos go into "Full Stories: Back to the 1900s" plus their theme's playlist.
- One-time: `python scripts\youtube_uploader.py --brand-channel` sets the channel description and keywords from `config.py`.

**Cross-links:** each Short ends with a line on screen that points to the full video and the channel, and once the long video uploads, the Short's description gets "▶ Full story: <link>" at the top. The long video's description links back to the Short. To add the link by hand: `python scripts\youtube_uploader.py --link-full LONG_ID SHORT_ID`.

That's 3 uploads a day, about 5,300 units of the YouTube API's default free quota of 10,000 units a day.

**Built for Shorts retention:** each Short opens on the most striking clip (chosen by Gemini vision) with the surprising fact in the first sentence, runs as long as the story needs (about 40 seconds for a simple story, up to 1:30 for a rich one, never padded) with roughly 4-second shots. It ends with one emotional line that connects the past to the viewer's life (shown as a card when it is the closing question or quote), then a spoken invitation to the full video and to subscribe, in new words each time. When a well-documented story happened on today's date, Gemini may pick it as an "on this day" story.

**Moving footage comes first.** Each shot tries to get a real archival film clip (Internet Archive / Prelinger, NASA, Wikimedia Commons) before it falls back to a still photo. It tries every search phrase in the story, then reuses spare cuts from clips it already found; a still photo with Ken Burns motion is the last resort. It pulls 24 seconds from each film, so one clip can supply up to 6 different cuts. A photo appears only when no clip found for the story has any unused footage left.

| Step | Tool | Output |
|---|---|---|
| 1. Topic + original script | Google Gemini (`gemini-3.8-flash`, falls back to 3.7 Flash, 3.5 Flash, 3.5 Flash-Lite, then auto-discovers) | `temp/script.json` |
| 2. Voiceover + word-timed captions | `edge-tts` (Andrew Multilingual, falls back to Ryan GB), rate +5%, pitch -2Hz | `temp/voice.mp3`, `temp/captions.ass` |
| 3. Archival media (licence-checked, film first) | Internet Archive, Wikimedia Commons, NASA Images, Library of Congress | `temp/media/`, `output/credits.txt` |
| 4. Render | FFmpeg: Ken Burns, crossfades, grain + vignette, captions, loudnorm, ambient bed at -24 dB | `output/final.mp4`, `output/thumbnail.jpg` |
| 4b. Thumbnail | Gemini vision picks the most click-worthy, on-topic frame (local image scoring is the fallback) and locates the intriguing object. The frame is cleaned up and AI-upscaled to HD (OpenCV FSRCNN, `scripts/enhance.py`). Gemini picks a style per story: **curiosity** (giant words, yellow keyword, red circle + arrow on the object), **face** (tight close-up of a real face) **editorial** (vintage photo print on paper, serif headline) or **magazine** (masthead word at the top, the person cut out and popping out of a coloured box, for stories about one person; falls back to a framed photo when the cut-out isn't clean). Shorts use the white header box | `output/thumbnail.jpg` |
| 5. Upload | YouTube Data API v3 (default `public`) | video ID, logged in `state/history.json` |

## Channel concept

Gemini can pick any story from 1900–1999 across three themes, and it may blend them:

1. **Voices & Everyday Life**: street scenes, old habits, historical India and world cultures, oral histories, forgotten sounds.
2. **Lost Nature, Missions & Extinct Species**: 16mm expeditions, extinct animals, Apollo/NASA missions, ocean and jungle exploration.
3. **"Wait, That Was Real?"**: 1960s predictions, disappearing jobs, strange safety films, pre-internet tech.

Gemini writes 5 title options and keeps the strongest. Every title is 40–65 characters, opens a curiosity gap with a surprising specific detail, and promises only what the video delivers. Shorts have a white header box pinned at the top, holding a short all-caps hook that Gemini writes with one keyword in magenta (for example "SHE WOKE LONDON WITH *PEAS*"), plus bold italic uppercase captions where the spoken word lights up in yellow, cyan, pink or lime. The font is Montserrat (SIL Open Font License, included in `assets/fonts/`). Every title opens with a year or decade hook, for example *"1958: What a Normal Day in Bombay Looked Like"*. `state/history.json` exists only to stop the same story from being made twice.

**Guardrail (light touch):** no political or confidential/classified subjects. That rules out elections, politicians as the subject, policy debates, leaks, espionage and propaganda. The prompt says so, and a keyword check (`BLOCKED_TERMS` in `config.py`) runs on both the topic and every media title.

**Copyright safety:** films come only from curated collections (Prelinger, newsreels, government films), never from open community uploads; films from 1978 on are taken only where the label can be trusted; pictures only from museums, libraries, NASA and Wikimedia Commons; the original sound of every film is removed and the music is composed for each video.

**Licensing:** the pipeline only downloads items marked Public Domain, CC0 or CC BY. CC BY-SA is opt-in with `ALLOW_CC_BY_SA=true`. Anything without a clear licence is skipped. Each item's source URL, title and licence is written to `output/credits.txt` and appended to the YouTube description.

## Project layout

```
config.py                     themes, guardrail, endpoints, voice, FFmpeg styling
main.py                       end-to-end runner (--format, --dry-run, --mock, --check)
scripts/generate_script.py    Gemini topic + narration JSON (checks history for duplicates)
scripts/generate_voice.py     edge-tts narration, silence trim, loudnorm, .ass captions
scripts/fetch_archive.py      search + licence check + download (4 archives)
scripts/render_video.py       FFmpeg assembly + Pillow thumbnail
scripts/youtube_uploader.py   upload + one-time OAuth (--auth)
assets/ambient/               optional ambient beds (a projector room tone is included)
assets/fonts/                 optional: drop .ttf files here for captions
state/history.json            past topics (committed back by the workflow)
.github/workflows/daily_archive_video.yml
```

## Windows setup (PowerShell)

```powershell
# 1. Tools (skip any you already have)
winget install Python.Python.3.12
winget install Gyan.FFmpeg
winget install Git.Git
# open a NEW PowerShell window so PATH updates apply

# 2. Get the code
git clone https://github.com/fundum/hell-cloud.git
cd hell-cloud

# 3. Virtual environment + packages
python -m venv .venv
.\.venv\Scripts\Activate.ps1
# if activation is blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt

# 4. Check FFmpeg + packages
python main.py --check

# 5. Offline test (built-in sample script, real voice + real archives, no upload)
python main.py --mock --dry-run --format short

# 6. Real run with Gemini (free key: https://aistudio.google.com/apikey)
#    Put the key in the .env file in this folder (copy .env.example to .env if it's missing):
#    GEMINI_API_KEY=your-key        <- .env is gitignored, never uploaded
notepad .env
python main.py --format short --theme wait_that_was_real --dry-run
python main.py --format long --dry-run
python main.py --format long --script my_script.json --dry-run   # use a corrected script; still fact-checked
python main.py --daily --dry-run        # the full daily batch: 1 Short + its full-story long video
python main.py --daily --dry-run --script scripts_ready/1956-firebird/short.json --long-script scripts_ready/1956-firebird/long.json
```

Results are written to `output\final.mp4`, `output\thumbnail.jpg`, `output\credits.txt` and `output\metadata.json`. In a daily batch, each video's files are also copied to `output\runs\<date>_<label>\`, with a contact sheet of every video in `output\sheets\` (the small `sheets-N` artifact on GitHub).

Theme IDs: `voices_everyday_life`, `lost_nature_missions`, `wait_that_was_real`.

### Running single steps

```powershell
python scripts\generate_script.py --format short
python scripts\generate_voice.py
python scripts\fetch_archive.py
python scripts\render_video.py
python scripts\render_video.py --thumbnail-only
python scripts\youtube_uploader.py --privacy private
```

## YouTube authorisation (one time)

1. Go to <https://console.cloud.google.com/>, create a project and enable **YouTube Data API v3**.
2. Under **APIs & Services → OAuth consent screen**, choose External, add yourself as a **Test user** (the Gmail that owns the channel), then set the publishing status to **In production** so the refresh token doesn't expire after 7 days.
3. Under **Credentials → Create credentials → OAuth client ID → Desktop app**, download the JSON as `client_secret.json` into the project folder. It is gitignored.
4. Run this and choose the channel's Google account (or Brand Account) in the browser:

   ```powershell
   python scripts\youtube_uploader.py --auth client_secret.json --login-hint yourchannel@gmail.com
   ```

   The script prints the channel name so you can confirm it's the right one, saves `token.json` (gitignored), and prints the token JSON.
5. To check later which channel the token uploads to, run `python scripts\youtube_uploader.py --whoami`.
6. To make recent private uploads public, run `python scripts\youtube_uploader.py --make-public`. This changes the last 24 hours of private uploads, or you can pass specific video IDs. It needs a token created after the `youtube.force-ssl` permission was added, so if it's refused, run step 4 again.

Custom thumbnails need a verified channel (<https://www.youtube.com/verify>). If the channel isn't verified, the upload still works and only the thumbnail step logs a warning. To set or replace a thumbnail later: `python scripts\youtube_uploader.py --set-thumbnail VIDEO_ID path\to\thumbnail.jpg`.

## GitHub Actions

Add these under **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Value |
|---|---|
| `GEMINI_API_KEY` | your Gemini API key |
| `YOUTUBE_TOKEN_JSON` | the whole JSON printed by `--auth` (contents of `token.json`) |

To set them from PowerShell with the GitHub CLI:

```powershell
gh secret set GEMINI_API_KEY --repo fundum/hell-cloud
Get-Content token.json -Raw | gh secret set YOUTUBE_TOKEN_JSON --repo fundum/hell-cloud
```

To run it by hand, go to **Actions → Daily archive video → Run workflow**. Mode `daily` makes 1 Short + its full-story long video; mode `single` makes one video in the format you choose. You also pick the privacy status and whether it's a dry run. If one Short fails, the others still go out. A full daily batch takes about 30–60 minutes on GitHub's free runners. After each successful run the workflow uploads `output/` as an artifact and commits `state/history.json` back to the repo.

### Daily schedule (cron-job.org)

cron-job.org starts the workflow **every day at 8:30 AM IST (03:00 UTC)**; the videos go public at 10 AM (Short), 1 PM (full video) and 5 PM (raw Short). GitHub's built-in schedule is off, because it can start runs late or skip them on the free tier. Setup:

1. Create a fine-grained GitHub token limited to this repo, with the permission **Actions: Read and write**. Note its expiry date and renew it before then.
2. On cron-job.org, create a job with these settings:
   - URL: `https://api.github.com/repos/fundum/hell-cloud/actions/workflows/daily_archive_video.yml/dispatches`
   - Method: `POST`
   - Headers: `Accept: application/vnd.github+json`, `Authorization: Bearer <token>`, `X-GitHub-Api-Version: 2022-11-28`, `Content-Type: application/json`
   - Body: `{"ref":"main"}` (the workflow defaults: daily batch, public, each at its time)
   - Schedule: every day at 03:00 UTC (or 08:30 with time zone Asia/Kolkata).
   - To test without uploading anything, use the body `{"ref":"main","inputs":{"dry_run":"true"}}` once, then switch it back.
3. GitHub replies `204 No Content` when the run has started.

Uploads are `public` by default. Use `{"ref":"main","inputs":{"privacy":"private"}}` as the body to review videos before publishing.

## Tuning

Everything is in `config.py`. These environment variables override the most common settings:

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_MODEL` | `gemini-3.8-flash` | primary model (fallbacks are in config; retired models are skipped automatically) |
| `TTS_VOICE` | `en-US-AndrewMultilingualNeural` | narrator (`en-GB-RyanNeural` is the fallback) |
| `YOUTUBE_PRIVACY` | `public` | default privacy status |
| `PUBLISH_SCHEDULE` | `now` | daily batch: `now` (uploaded as public at the slots; a slot already past: once built, `PUBLISH_GAP_HOURS` = 1.5 h apart, never at night), `peak` slots, hours between videos, or `0` |
| `DAILY_PLAN` | `focused` | daily batch: `focused` (1 Short + full-story long) or `variety` (3 Shorts + 1 long) |
| `THUMB_FOCUS_CIRCLE` | `true` | red circle (and arrow) on the thumbnail's intriguing object |
| `RAW_SHORT` | `true` | daily real-footage Short (fact captions, original music, two spoken lines) after the long video |
| `RAW_MUSIC` | `true` | original music score in the real-footage Short |
| `NARRATION_MUSIC` | `true` | the same kind of original score, very soft, under the narration |
| `FACT_CHECK` / `FACT_CHECK_REQUIRED` | `true` / `true` | fact-check every script; refuse to publish if the check can't run |
| `FACT_CHECK_GROUNDED` | `true` | ground the fact check with Google Search (falls back to plain Gemini) |
| `SCOUT` | `true` | look through whole films and download only the chosen seconds |
| `ALLOW_CC_BY_SA` | `false` | also accept CC BY-SA media |
| `MAX_VIDEOS_SHORT` / `MAX_VIDEOS_LONG` | `22` / `50` | most film clips downloaded per video |
| `ARCHIVE_OPEN_VIDEO_SEARCH` | `false` | also take videos from uncurated Internet Archive uploads (riskier) |
| `FETCH_BUDGET_SECONDS` | `1200` | time limit for media search; after it, stills already found are reused |
| `USER_AGENT` | generic | add your own contact info if Wikimedia asks |
| `FINAL_PRESET` | `veryfast` | x264 preset for the final encode |

## How failures are handled

- **Gemini:** retries 429/5xx with backoff, then moves through the fallback models. A script that is a duplicate, the wrong length or blocked by the guardrail is regenerated.
- **Archives:** a host that answers 429, or returns a bot challenge, is skipped for the rest of the run. Every provider is optional: the run falls back to Wikimedia/NASA stills with Ken Burns motion, reuses stills with a different camera move, and as a last resort uses a generated title card.
- **Library of Congress:** loc.gov sits behind Cloudflare bot protection and may refuse automated requests from some networks. When it does, the pipeline logs it once and carries on with the other three archives.
- **Internet Archive:** searches curated public-domain collections first (Prelinger, Ephemera, FedFlix/National Archives, NASA, Universal Newsreels, home movies). YouTube re-uploads and post-1999 uploads are always rejected, and every item's licence is checked again on the item page before download.
- **Moving clips:** only a 16-second slice is pulled from each remote film (FFmpeg range requests), so whole films are never downloaded.
- **Narration** is always an original script, never a dump of raw clips. That matters for YouTube's reused-content policy.

## Notes

- The narration voice is synthetic, and the description says so. If you'd rather tick YouTube's altered/synthetic content box automatically, set `YOUTUBE_SYNTHETIC_MEDIA=true`.
- NASA material is generally not copyrighted, but the pipeline never implies NASA endorsement, and it skips items whose metadata mentions a copyright.
- Gemini can make factual mistakes, and uploads go out `public` by default. To review videos first, run with privacy `private`.
