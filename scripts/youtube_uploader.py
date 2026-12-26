"""Upload output/final.mp4 (+ thumbnail) to YouTube with the Data API v3.

One-time authorisation (on your own PC, opens a browser where you choose the
Google account / YouTube channel):

    python scripts/youtube_uploader.py --auth client_secret.json --login-hint you@gmail.com

That prints the token JSON and saves token.json. Put its contents in the
YOUTUBE_TOKEN_JSON GitHub secret. Uploads then run headless with the refresh token.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scripts.utils import get_logger, read_json  # noqa: E402

log = get_logger("youtube")
TOKEN_FILE = config.ROOT / "token.json"


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
def authorize(client_secret: Path, login_hint: str | None = None) -> dict:
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), config.YOUTUBE_SCOPES)
    kwargs = {"access_type": "offline", "prompt": "consent select_account"}
    if login_hint:
        kwargs["login_hint"] = login_hint
    creds = flow.run_local_server(port=0, open_browser=True, **kwargs)
    token = json.loads(creds.to_json())
    TOKEN_FILE.write_text(json.dumps(token, indent=2), encoding="utf-8")
    channel = channel_info(creds)
    print("\nAuthorised channel:", channel or "(could not read channel)")
    print(f"Saved {TOKEN_FILE.name}. Copy EVERYTHING below into the GitHub secret YOUTUBE_TOKEN_JSON:\n")
    print(json.dumps(token))
    return token


def load_credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    raw = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
    if not raw and TOKEN_FILE.exists():
        raw = TOKEN_FILE.read_text(encoding="utf-8")
    if not raw:
        raise RuntimeError("YOUTUBE_TOKEN_JSON is not set and token.json is missing. "
                           "Run: python scripts/youtube_uploader.py --auth client_secret.json")
    info = json.loads(raw)
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes") or config.YOUTUBE_SCOPES)
    if not creds.valid:
        creds.refresh(Request())
    return creds


def channel_info(creds) -> str:
    try:
        from googleapiclient.discovery import build

        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        items = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
        if items:
            return f"{items[0]['snippet']['title']} (id {items[0]['id']})"
    except Exception as exc:
        log.warning("Could not read channel info: %s", exc)
    return ""


# ---------------------------------------------------------------------------
# Metadata hygiene (YouTube rejects < > and over-long fields)
# ---------------------------------------------------------------------------
def clean_text(text: str, limit: int) -> str:
    text = re.sub(r"[<>]", "", text or "").strip()
    return text[:limit]


def clean_tags(tags: list[str], limit: int = 480) -> list[str]:
    out, total = [], 0
    for t in tags:
        t = re.sub(r"[<>,\"]", "", str(t)).strip()[:60]
        if not t or t.lower() in (x.lower() for x in out):
            continue
        cost = len(t) + (2 if " " in t else 0) + 1
        if total + cost > limit:
            break
        out.append(t)
        total += cost
    return out


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------
def upload(video: Path, title: str, description: str, tags: list[str],
           thumbnail: Path | None = None, privacy: str | None = None,
           publish_at: "datetime | None" = None) -> str:
    """publish_at: for public uploads, let YouTube make the video public at this time
    (uploaded as private + scheduled). Ignored if it is less than 10 minutes away."""
    from datetime import datetime, timedelta, timezone

    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    privacy = privacy or config.YOUTUBE_PRIVACY
    if privacy not in ("private", "unlisted", "public"):
        raise ValueError(f"invalid privacy status {privacy!r}")
    creds = load_credentials()
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    body = {
        "snippet": {
            "title": clean_text(title, 100),
            "description": clean_text(description, 4900),
            "tags": clean_tags(tags),
            "categoryId": config.YOUTUBE_CATEGORY_ID,
            "defaultLanguage": config.YOUTUBE_LANGUAGE,
            "defaultAudioLanguage": config.YOUTUBE_LANGUAGE,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": config.YOUTUBE_SYNTHETIC_MEDIA,
        },
    }
    if publish_at and privacy == "public" and publish_at > datetime.now(timezone.utc) + timedelta(minutes=10):
        body["status"]["privacyStatus"] = "private"
        body["status"]["publishAt"] = publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        log.info("Scheduled to go public at %s UTC", body["status"]["publishAt"][:16])
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    response, retries = None, 0
    log.info("Uploading %s as %s ...", video.name, privacy)
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                log.info("  %d%%", int(status.progress() * 100))
        except HttpError as exc:
            if exc.resp.status in (500, 502, 503, 504) and retries < 6:
                retries += 1
                time.sleep(2 ** retries)
                continue
            raise
        except (ConnectionError, TimeoutError, OSError) as exc:
            if retries < 6:
                retries += 1
                log.warning("Upload hiccup (%s), retrying", exc)
                time.sleep(2 ** retries)
                continue
            raise
    video_id = response["id"]
    log.info("Uploaded: https://youtu.be/%s", video_id)
    if thumbnail and thumbnail.exists():
        try:
            yt.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(thumbnail),
                                mimetype="image/jpeg")).execute()
            log.info("Thumbnail set.")
        except HttpError as exc:  # unverified channels cannot set custom thumbnails
            log.warning("Thumbnail not set (verify the channel at youtube.com/verify): %s", exc)
    return video_id


def link_full_video(short_ids: list[str], long_id: str) -> list[str]:
    """Put 'Watch the full story' + the long video's link at the top of each Short's
    description (the Shorts are uploaded before the long video exists)."""
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError

    yt = build("youtube", "v3", credentials=load_credentials(), cache_discovery=False)
    line = f"▶ Full story (8 min): https://youtu.be/{long_id}"
    done = []
    for vid in short_ids:
        try:
            items = yt.videos().list(part="snippet", id=vid).execute().get("items", [])
            if not items:
                continue
            snip = items[0]["snippet"]
            desc = snip.get("description", "")
            if long_id in desc:
                continue
            snip["description"] = clean_text(f"{line}\n\n{desc}", 4900)
            body = {"id": vid, "snippet": {k: snip[k] for k in
                    ("title", "description", "categoryId", "tags", "defaultLanguage",
                     "defaultAudioLanguage") if k in snip}}
            yt.videos().update(part="snippet", body=body).execute()
            log.info("Linked full video in Short %s", vid)
            done.append(vid)
        except HttpError as exc:  # e.g. a token without the edit permission
            log.warning("Could not update description of %s: %s", vid, str(exc)[:200])
    return done


def add_to_playlists(video_id: str, names: list[str]) -> list[str]:
    """Add a video to the channel's playlists with these titles, creating missing ones
    (public). Never raises: playlist trouble must not break a run."""
    from googleapiclient.discovery import build

    added = []
    try:
        yt = build("youtube", "v3", credentials=load_credentials(), cache_discovery=False)
        existing, token = {}, None
        while True:
            resp = yt.playlists().list(part="snippet", mine=True, maxResults=50, pageToken=token).execute()
            for it in resp.get("items", []):
                existing.setdefault(it["snippet"]["title"], it["id"])
            token = resp.get("nextPageToken")
            if not token:
                break
        for name in names:
            try:
                pid = existing.get(name)
                if not pid:
                    pid = yt.playlists().insert(part="snippet,status", body={
                        "snippet": {"title": name[:150], "defaultLanguage": config.YOUTUBE_LANGUAGE,
                                    "description": f"{config.CHANNEL_NAME}: {config.CHANNEL_TAGLINE}."},
                        "status": {"privacyStatus": "public"}}).execute()["id"]
                    existing[name] = pid
                    log.info("Created playlist '%s'", name)
                yt.playlistItems().insert(part="snippet", body={"snippet": {
                    "playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()
                log.info("Added %s to playlist '%s'", video_id, name)
                added.append(name)
            except Exception as exc:  # noqa: BLE001
                log.warning("Playlist '%s' skipped: %s", name, str(exc)[:200])
    except Exception as exc:  # noqa: BLE001
        log.warning("Playlists skipped: %s", str(exc)[:200])
    return added


def set_thumbnail(video_id: str, image: Path) -> bool:
    """Set (or replace) a video's custom thumbnail. Needs a phone-verified channel."""
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    yt = build("youtube", "v3", credentials=load_credentials(), cache_discovery=False)
    try:
        yt.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(image), mimetype="image/jpeg")).execute()
        log.info("Thumbnail set for %s", video_id)
        return True
    except HttpError as exc:
        log.warning("Thumbnail not set for %s (verify the channel at youtube.com/verify): %s",
                    video_id, str(exc)[:200])
        return False


def brand_channel() -> None:
    """One-time: set the channel description and keywords (the channel name is untouched)."""
    from googleapiclient.discovery import build

    yt = build("youtube", "v3", credentials=load_credentials(), cache_discovery=False)
    item = yt.channels().list(part="brandingSettings", mine=True).execute()["items"][0]
    channel = item.get("brandingSettings", {}).get("channel", {})
    channel["description"] = config.CHANNEL_DESCRIPTION
    channel["keywords"] = config.CHANNEL_KEYWORDS
    channel.setdefault("defaultLanguage", config.YOUTUBE_LANGUAGE)
    yt.channels().update(part="brandingSettings", body={
        "id": item["id"], "brandingSettings": {"channel": channel}}).execute()
    log.info("Channel description and keywords updated.")


def post_comments(comments: dict[str, str]) -> list[str]:
    """Post the channel's comment on each video that is public now. Returns the IDs done.
    (YouTube's API cannot pin comments; pin them in YouTube Studio if you like.)"""
    from googleapiclient.discovery import build

    yt = build("youtube", "v3", credentials=load_credentials(), cache_discovery=False)
    items = yt.videos().list(part="status", id=",".join(comments)).execute().get("items", [])
    public = {it["id"] for it in items if it["status"]["privacyStatus"] == "public"}
    done = []
    for vid, text in comments.items():
        if vid not in public:
            continue
        try:
            yt.commentThreads().insert(part="snippet", body={"snippet": {
                "videoId": vid, "topLevelComment": {"snippet": {"textOriginal": text[:9000]}}}}).execute()
            log.info("Channel comment posted on https://youtu.be/%s", vid)
            done.append(vid)
        except Exception as exc:
            log.warning("Comment on %s failed: %s", vid, str(exc)[:150])
    return done


def make_public(video_ids: list[str] | None = None, since_hours: float = 24) -> list[str]:
    """Switch videos to public: the given IDs, or this channel's private uploads
    from the last `since_hours` hours. Needs the youtube.force-ssl scope."""
    from datetime import datetime, timedelta, timezone

    from googleapiclient.discovery import build

    yt = build("youtube", "v3", credentials=load_credentials(), cache_discovery=False)
    if not video_ids:
        uploads = yt.channels().list(part="contentDetails", mine=True).execute()["items"][0][
            "contentDetails"]["relatedPlaylists"]["uploads"]
        cutoff = datetime.now(timezone.utc) - timedelta(hours=since_hours)
        items = yt.playlistItems().list(part="snippet,status", playlistId=uploads,
                                        maxResults=25).execute().get("items", [])
        video_ids = [
            it["snippet"]["resourceId"]["videoId"] for it in items
            if it["status"]["privacyStatus"] == "private"
            and datetime.fromisoformat(it["snippet"]["publishedAt"].replace("Z", "+00:00")) >= cutoff
        ]
    done = []
    for vid in video_ids:
        cur = yt.videos().list(part="status", id=vid).execute().get("items", [])
        if not cur:
            log.warning("Video %s not found", vid)
            continue
        status = cur[0]["status"]
        status["privacyStatus"] = "public"
        status.pop("publishAt", None)
        yt.videos().update(part="status", body={"id": vid, "status": status}).execute()
        log.info("Now public: https://youtu.be/%s", vid)
        done.append(vid)
    return done


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--auth", metavar="CLIENT_SECRET_JSON", help="run the one-time OAuth flow")
    ap.add_argument("--login-hint", help="Gmail address to preselect in the Google sign-in page")
    ap.add_argument("--whoami", action="store_true", help="show which channel the token uploads to")
    ap.add_argument("--privacy", choices=["private", "unlisted", "public"], default=None)
    ap.add_argument("--link-full", nargs="+", metavar="ID",
                    help="LONG_ID SHORT_ID [SHORT_ID ...]: add the long video's link to the Shorts")
    ap.add_argument("--make-public", nargs="*", metavar="VIDEO_ID",
                    help="make these videos public (no IDs: private uploads from the last 24 h)")
    ap.add_argument("--set-thumbnail", nargs=2, metavar=("VIDEO_ID", "IMAGE"),
                    help="set or replace a video's custom thumbnail")
    ap.add_argument("--brand-channel", action="store_true",
                    help="one-time: set the channel description and keywords from config.py")
    args = ap.parse_args()
    if args.set_thumbnail:
        set_thumbnail(args.set_thumbnail[0], Path(args.set_thumbnail[1]))
        return
    if args.brand_channel:
        brand_channel()
        return
    if args.link_full:
        link_full_video(args.link_full[1:], args.link_full[0])
        return
    if args.make_public is not None:
        make_public(args.make_public or None)
        return
    if args.auth:
        authorize(Path(args.auth), args.login_hint)
        return
    if args.whoami:
        print(channel_info(load_credentials()) or "unknown")
        return
    meta = read_json(config.METADATA_FILE)
    if not meta:
        raise SystemExit("output/metadata.json missing - run main.py first.")
    upload(config.FINAL_VIDEO, meta["title"], meta["description"], meta["tags"],
           config.THUMBNAIL_FILE, args.privacy)


if __name__ == "__main__":
    main()
