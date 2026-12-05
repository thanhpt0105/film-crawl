import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import requests

import client

TOOLS_DIR = Path(__file__).resolve().parent / "tools"
# N_m3u8DL-RE and ffmpeg may already be bootstrapped by the iQIYI downloader.
SHARED_TOOLS_DIR = Path(__file__).resolve().parent.parent / "iqiyi" / "tools"

# CLI resolution -> WeTV quality name, ordered best to worst for fallback.
QUALITIES = [("1080p", "fhd"), ("720p", "shd"), ("480p", "hd"), ("360p", "sd"), ("144p", "ld")]


def slugify(value):
    value = re.sub(r"[^\w\s-]", "", str(value))
    return re.sub(r"[-\s]+", ".", value).strip("-_.")


def _fetch_release_binary(repo, asset_match, exe_name):
    release = requests.get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=30)
    release.raise_for_status()
    asset = next((a for a in release.json()["assets"] if asset_match(a["name"])), None)
    if not asset:
        raise FileNotFoundError(f"No matching release asset found in {repo}.")

    print(f"Downloading {asset['name']} from {repo}...")
    TOOLS_DIR.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / asset["name"]
        with requests.get(asset["browser_download_url"], stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(zip_path, "wb") as f:
                for chunk in r.iter_content(1024 * 1024):
                    f.write(chunk)
        with zipfile.ZipFile(zip_path) as z:
            member = next((m for m in z.namelist() if os.path.basename(m).lower() == exe_name.lower()), None)
            if not member:
                raise FileNotFoundError(f"{exe_name} not found inside {asset['name']}.")
            with z.open(member) as src, open(TOOLS_DIR / exe_name, "wb") as dst:
                shutil.copyfileobj(src, dst)


def ensure_tools():
    """Return the N_m3u8DL-RE path, bootstrapping it and ffmpeg on Windows if missing."""
    for directory in (SHARED_TOOLS_DIR, TOOLS_DIR):
        os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", "")

    downloader = shutil.which("N_m3u8DL-RE") or shutil.which("re")
    if (not downloader or not shutil.which("ffmpeg")) and sys.platform != "win32":
        raise FileNotFoundError("N_m3u8DL-RE and ffmpeg must be installed and on PATH.")

    if not downloader:
        _fetch_release_binary(
            "nilaoda/N_m3u8DL-RE",
            lambda n: "win-x64" in n and n.endswith(".zip"),
            "N_m3u8DL-RE.exe",
        )
        downloader = shutil.which("N_m3u8DL-RE")
    if not shutil.which("ffmpeg"):
        _fetch_release_binary(
            "BtbN/FFmpeg-Builds",
            lambda n: n == "ffmpeg-master-latest-win64-gpl.zip",
            "ffmpeg.exe",
        )
    return downloader


def with_retries(action, label, retries, retry_delay):
    for attempt in range(retries + 1):
        try:
            return action()
        except PermissionError:
            raise
        except Exception as exc:
            if attempt == retries:
                raise
            wait = retry_delay * (2 ** attempt)
            print(f"{label} failed ({exc}); retry {attempt + 1}/{retries} in {wait:.0f}s", file=sys.stderr)
            time.sleep(wait)


def read_urls(args):
    urls = list(args.urls)
    if args.url_file:
        for line in Path(args.url_file).read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)
    return list(dict.fromkeys(urls))


def parse_episode_filter(spec):
    """Parse '1-5,8' into a set of episode numbers."""
    numbers = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        low, _, high = part.partition("-")
        numbers.update(range(int(low), int(high or low) + 1))
    return numbers


def pick_quality(session, cid, vid, page_url, wanted, allow_preview):
    """Fetch stream info at the best available quality not above `wanted`."""
    order = [name for _, name in QUALITIES]
    info = client.get_video_info(session, cid, vid, page_url, quality=wanted)
    available = client.available_qualities(info)
    if wanted not in available:
        fallback = next((n for n in order[order.index(wanted):] if n in available), None)
        if fallback:
            info = client.get_video_info(session, cid, vid, page_url, quality=fallback)
    served = next((f["name"] for f in info["fl"]["fi"] if f.get("sl")), None)
    if served and order.index(served) > order.index(wanted):
        if len(session.cookies) and not info.get("login"):
            raise PermissionError(
                f"Not logged in, so {wanted} is locked (got {served}). The session cookie has probably "
                "expired; re-export cookies/cookies.txt from a logged-in browser."
            )
        print(f"Note: {wanted} is not available for this account/episode; using {served}.")
    # `preview` equals the full duration on free episodes; it is shorter only for trial streams.
    video = info["vl"]["vi"][0]
    print(f"Stream: {video.get('vw')}x{video.get('vh')}, logged in: {bool(info.get('login'))}")
    duration = float(video.get("td") or 0)
    if 0 < info.get("preview", 0) < duration and not allow_preview:
        raise PermissionError(
            "Only a trial preview is available. Export logged-in VIP cookies to cookies/cookies.txt "
            "or pass --allow-preview."
        )
    return info


def download_subtitles(session, info, folder, base, languages, page_url):
    tracks = client.extract_subtitles(info)
    if not tracks:
        print("No subtitles found.")
        return
    wanted = {lang.lower() for lang in languages}
    for track in tracks:
        code = track["lang"].lower()
        if "all" not in wanted and code not in wanted:
            continue
        target = folder / f"{base}.{code}.srt"
        if target.exists() and target.stat().st_size > 0:
            print(f"Skipping existing subtitle: {target}")
            continue
        response = session.get(track["url"], headers={"Referer": page_url}, timeout=30)
        response.raise_for_status()
        text = response.content.decode("utf-8-sig")
        if "-->" not in text:
            raise ValueError(f"Subtitle {code} is not valid SRT.")
        target.write_text(text, encoding="utf-8")
        print(f"Downloaded subtitle: {target}")


def video_exists(folder, base):
    return any((folder / f"{base}{ext}").exists() and (folder / f"{base}{ext}").stat().st_size > 0 for ext in (".mp4", ".mkv"))


def download_video(info, folder, base, output_root, overwrite=False):
    m3u8_url, _ = client.extract_streams(info)
    # Download beside the old file and swap it in only on success.
    save_name = f"{base}.new" if overwrite else base
    downloader = ensure_tools()
    if not downloader:
        raise FileNotFoundError("N_m3u8DL-RE could not be located or downloaded.")
    tmp_dir = Path(output_root) / "Temp"
    # N_m3u8DL-RE reuses cached segments by name, which would mix in an older quality.
    shutil.rmtree(tmp_dir / save_name, ignore_errors=True)
    command = [
        downloader,
        "--save-dir", str(folder),
        "--tmp-dir", str(tmp_dir),
        "--save-name", save_name,
        "--download-retry-count", "5",
        "-M", "mp4",
        m3u8_url,
    ]
    print(f"Downloading {base}...")
    subprocess.run(command, check=True)
    if overwrite:
        (folder / f"{save_name}.mp4").replace(folder / f"{base}.mp4")


def download_episode(session, cid, episode, series_title, args):
    vid = episode["vid"]
    page_url = client.play_url(cid, vid)
    number = episode["number"]
    tag = f"S{args.season:02d}E{number:02d}" if number is not None else vid
    base = f"{slugify(series_title)}.{tag}"
    folder = Path(args.output) / slugify(series_title)
    folder.mkdir(parents=True, exist_ok=True)

    need_video = not args.subtitles_only and (args.overwrite or not video_exists(folder, base))
    if not args.subtitles_only and not need_video:
        print(f"Skipping video, file already exists: {base} (use --overwrite to re-download)")

    info = pick_quality(session, cid, vid, page_url, args.quality, args.allow_preview)
    if need_video:
        if args.download_delay > 0:
            time.sleep(args.download_delay)
        download_video(info, folder, base, args.output, args.overwrite)
    download_subtitles(session, info, folder, base, args.lang, page_url)


def process_url(session, url, args):
    cid, vid = client.parse_play_url(url)
    series = with_retries(lambda: client.get_series_info(session, url), "Fetch page", args.retries, args.retry_delay)
    episodes = series["episodes"]
    title = args.title or series["title"]
    print(f"Series: {title} ({len(episodes)} episodes)")

    if vid and not args.series:
        episodes = [e for e in episodes if e["vid"] == vid]
        if not episodes:
            raise ValueError(f"Episode {vid} not found in series {cid}.")
    elif args.episodes:
        wanted = parse_episode_filter(args.episodes)
        episodes = [e for e in episodes if e["number"] in wanted]
    elif not vid and not args.series:
        raise ValueError("Series URL given: pass --series (optionally with --episodes) or an episode URL.")

    failed = []
    for index, episode in enumerate(episodes, start=1):
        print(f"[{index}/{len(episodes)}] {episode['title']} ({episode['vid']})")
        try:
            with_retries(
                lambda episode=episode: download_episode(session, cid, episode, title, args),
                f"Episode {episode['vid']}",
                args.retries,
                args.retry_delay,
            )
        except Exception as exc:
            print(f"Episode {episode['vid']} failed: {exc}", file=sys.stderr)
            failed.append(episode["vid"])
    if failed:
        raise RuntimeError(f"{len(failed)} episode(s) failed: {', '.join(failed)}")


def parse_args():
    parser = argparse.ArgumentParser(description="Download WeTV videos and subtitles.")
    parser.add_argument("urls", nargs="*", help="WeTV play URLs (episode or series)")
    parser.add_argument("--url-file", help="Text file with one URL per line")
    parser.add_argument("--cookies", default="cookies/cookies.txt", help="Netscape cookie file (default: cookies/cookies.txt)")
    parser.add_argument("--output", default="Downloads", help="Output directory (default: Downloads)")
    parser.add_argument("--lang", action="append", help="Subtitle code (en, vi, zh-cn, ...) or 'all'; repeatable (default: en)")
    parser.add_argument("--quality", default="1080p", choices=[label for label, _ in QUALITIES], help="Max resolution (default: 1080p)")
    parser.add_argument("--subtitles-only", action="store_true", help="Skip the video download")
    parser.add_argument("--series", action="store_true", help="Download every episode of the series")
    parser.add_argument("--episodes", help="Episode numbers to download from the series, e.g. 1-5,8")
    parser.add_argument("--season", type=int, default=1, help="Season number used in SxxEyy names (default: 1)")
    parser.add_argument("--title", help="Override the series title used for file names")
    parser.add_argument("--overwrite", action="store_true", help="Re-download videos that already exist (e.g. after upgrading quality)")
    parser.add_argument("--allow-preview", action="store_true", help="Allow trial-only (5 minute) streams when not logged in")
    parser.add_argument("--download-delay", type=float, default=3.0, help="Seconds to wait before each video download (default: 3)")
    parser.add_argument("--retries", type=int, default=3, help="Retries per step after a failure (default: 3)")
    parser.add_argument("--retry-delay", type=float, default=5.0, help="Base retry delay in seconds, doubled each attempt (default: 5)")
    args = parser.parse_args()
    args.lang = args.lang or ["en"]
    args.quality = dict(QUALITIES)[args.quality]
    return args


def main():
    args = parse_args()
    try:
        urls = read_urls(args)
    except OSError as exc:
        print(f"Could not read URL file: {exc}", file=sys.stderr)
        return 1
    if not urls:
        print("Provide at least one URL or a non-empty --url-file.", file=sys.stderr)
        return 1

    session = client.make_session(args.cookies)
    failed = []
    for index, url in enumerate(urls, start=1):
        print(f"\n=== [{index}/{len(urls)}] {url} ===")
        try:
            process_url(session, url, args)
        except Exception as exc:
            print(f"Failed: {url}: {exc}", file=sys.stderr)
            failed.append(url)

    if failed:
        print(f"\n{len(failed)} URL(s) failed:", file=sys.stderr)
        for url in failed:
            print(f"- {url}", file=sys.stderr)
        return 1
    print("\nAll downloads completed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
