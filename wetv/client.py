import html
import http.cookiejar
import json
import random
import re
import string
import time
from urllib.parse import unquote, urlsplit

import requests
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
API_URL = "https://play.wetv.vip/getvinfo"
APP_VERSION = "3.5.57"
PLATFORM = "4830201"
HOST = "wetv.vip"

# Values used by the WeTV web player to sign getvinfo requests.
_CKEY_KEY = b"Ok\xda\xa3\x9e/\x8c\xb0\x7f^r-\x9e\xde\xf3\x14"
_CKEY_IV = b"\x01PJ\xf3V\xe6\x19\xcf.B\xbb\xa6\x8c?p\xf9"

PLAY_URL_RE = re.compile(
    r"^https?://(?:www\.)?wetv\.vip/(?:[a-z]{2}(?:-[A-Za-z]{2})?/)?(?:play|album)/(?P<cid>\w+)(?:-[^/?#]+)?"
    r"(?:/(?P<vid>\w+)(?:-[^/?#]+)?)?/?(?:[?#].*)?$"
)


def load_cookies(path):
    """Load a Netscape cookie file into a requests-compatible jar."""
    jar = http.cookiejar.MozillaCookieJar()
    try:
        jar.load(path, ignore_discard=True, ignore_expires=True)
        print(f"Loaded {len(jar)} cookies from {path}")
        # vusession is short-lived; requests will not send it once expired.
        expired = [c.name for c in jar if c.name == "vusession" and c.is_expired()]
        if expired:
            print("Warning: the vusession cookie has expired; re-export fresh cookies from a logged-in browser.")
    except FileNotFoundError:
        print(f"Cookie file not found: {path} (continuing without login)")
    return jar


def make_session(cookies_path):
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    session.cookies = load_cookies(cookies_path)
    return session


def parse_play_url(url):
    match = PLAY_URL_RE.match(url.strip())
    if not match:
        raise ValueError(f"Not a WeTV play URL: {url}")
    return match.group("cid"), match.group("vid")


def play_url(cid, vid, lang="en"):
    return f"https://wetv.vip/{lang}/play/{cid}/{vid}"


def _flight_text(page):
    """Join the Next.js flight chunks embedded in the page into one string."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', page, re.S)
    return "".join(json.loads(f'"{chunk}"') for chunk in chunks)


def _episodes_from_next_data(page):
    """Pages-router layout: JSON string in __NEXT_DATA__ with coverInfo and videoList."""
    found = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not found:
        return None
    raw = json.loads(found.group(1))["props"]["pageProps"].get("data")
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not data or not data.get("videoList"):
        return None
    cover_title = (data.get("coverInfo") or {}).get("title")
    episodes = [
        {"id": v["vid"], "episode": v.get("episode"), "title": v.get("title") or v["vid"]}
        for v in data["videoList"]
    ]
    return cover_title, episodes


def _episodes_from_flight(page):
    """App-router layout: episode list embedded in Next.js flight chunks."""
    flight = _flight_text(page)
    start = flight.find('"episodes":[{')
    if start < 0:
        return None
    episodes, _ = json.JSONDecoder().raw_decode(flight[start + len('"episodes":'):])
    return None, episodes


def get_series_info(session, url):
    """Return the series title and ordered episode list for any play URL of the series."""
    cid, vid = parse_play_url(url)
    response = session.get(url if vid else f"https://wetv.vip/en/play/{cid}", timeout=30)
    response.raise_for_status()
    page = response.text

    parsed = _episodes_from_next_data(page) or _episodes_from_flight(page)
    if not parsed:
        raise ValueError("Episode list not found in page data (page layout may have changed).")
    title, episodes = parsed

    if not title:
        for pattern in (r'"@type":"TVSeries"[^}]*?"name":"([^"]+)"', r'<meta property="og:title" content="([^"]+)"'):
            found = re.search(pattern, page)
            if found:
                title = html.unescape(found.group(1))
                break
        title = re.sub(r"\s*[|\-_]\s*(?:Watch|WeTV).*$", "", title or "").strip()
        title = re.sub(r"\s*EP\s*\d+.*$", "", title, flags=re.I).strip()

    return {
        "cid": cid,
        "title": title or cid,
        "episodes": [
            {
                "vid": ep["id"],
                "number": int(ep["episode"]) if str(ep.get("episode", "")).isdigit() else None,
                "title": ep["title"],
            }
            for ep in episodes
        ],
    }


def _ckey(vid, url, guid):
    payload = (
        f"{vid}|{int(time.time())}|mg3c3b04ba|{APP_VERSION}|{guid}|{PLATFORM}|{url[:48]}|"
        f"{USER_AGENT.lower()[:48]}||Mozilla|Netscape|Windows x86_64|00|"
    )
    raw = f"|{sum(map(ord, payload))}|{payload}".encode()
    raw += b" " * (-len(raw) % 16)
    encryptor = Cipher(algorithms.AES(_CKEY_KEY), modes.CBC(_CKEY_IV)).encryptor()
    return (encryptor.update(raw) + encryptor.finalize()).hex().upper()


def get_video_info(session, cid, vid, page_url, quality="hd", subtitle_format="srt"):
    """Call the getvinfo endpoint and return the decoded JSON response."""
    guid = "".join(random.choices(string.digits + string.ascii_lowercase, k=16))
    params = {
        "vid": vid,
        "cid": cid,
        "cKey": _ckey(vid, page_url, guid),
        "encryptVer": "8.1",
        "spcaptiontype": "1" if subtitle_format == "vtt" else "0",
        "sphls": "2",
        "dtype": "3",
        "defn": quality,
        "spsrt": "2",
        "sphttps": "1",
        "otype": "json",
        "spwm": "1",
        "hevclv": "28",
        "drm": "40",
        "spvideo": "4",
        "spsfrhdr": "100",
        "host": HOST,
        "referer": HOST,
        "ehost": page_url,
        "appVer": APP_VERSION,
        "platform": PLATFORM,
        "guid": guid,
        "flowid": "".join(random.choices(string.digits + string.ascii_lowercase, k=32)),
    }
    response = session.get(API_URL, params=params, headers={"Referer": page_url}, timeout=30)
    response.raise_for_status()
    match = re.search(r"QZOutputJson=(.*?);?\s*$", response.text, re.S)
    if not match:
        raise ValueError(f"Unexpected getvinfo response: {response.text[:200]}")
    data = json.loads(match.group(1))
    if data.get("code") not in (None, "0.0") and data.get("msg"):
        raise ValueError(f"WeTV said: {data['msg']}")
    return data


def extract_streams(info):
    """Return (m3u8 URL, available quality names) from a getvinfo response."""
    video = info["vl"]["vi"][0]
    for item in video["ul"]["ui"]:
        if item.get("hls") or urlsplit(item["url"]).path.endswith(".m3u8"):
            return item["url"] + (item.get("hls") or {}).get("pt", ""), video
    raise ValueError("No HLS stream in response.")


def extract_subtitles(info):
    """Return [{lang, name, url}] subtitle tracks from a getvinfo response."""
    tracks = []
    for item in (info.get("sfl") or {}).get("fi") or []:
        tracks.append(
            {
                "lang": str(item.get("lang") or item.get("name") or "und"),
                "name": unquote(str(item.get("name") or "")),
                "url": item["url"],
            }
        )
    return tracks


def available_qualities(info):
    return [item.get("name") for item in (info.get("fl") or {}).get("fi") or []]
