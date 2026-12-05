"""
Download a Dailymotion video given its page URL.

Dailymotion serves video as an HLS stream (m3u8 playlist of small .ts
segments), so this script:
  1. Fetches the public player metadata API to get the title and the
     master playlist URL.
  2. Picks the highest-bandwidth variant from the master playlist.
  3. Downloads every .ts segment from that variant in parallel threads and
     concatenates them in order into a single .ts file (MPEG-TS segments
     can be concatenated as-is without re-encoding).
  4. If ffmpeg is available, remuxes (stream copy, no re-encoding) the .ts
     into .mp4 (default) or .mkv and removes the .ts. Without ffmpeg the
     .ts file is kept.

No third-party Python dependencies. ffmpeg is found on PATH, in the iqiyi/wetv
tools folders, or via the imageio-ffmpeg package.

Usage:
    # Single video (extension of output_path picks .mp4 / .mkv / .ts)
    python main.py "<dailymotion url or video id>" [output_path]

    # Multiple videos listed in a text file (one URL per line, blank
    # lines and lines starting with # are ignored)
    python main.py -f urls.txt [-o output_dir] [--format mkv] [--workers 16]
"""
import argparse
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor

METADATA_API = "https://www.dailymotion.com/player/metadata/video/{}"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Referer": "https://www.dailymotion.com/",
    # Cloudflare in front of the HLS manifest returns 403 without these.
    "Origin": "https://www.dailymotion.com",
    "Accept": "*/*",
    "Accept-Encoding": "identity",
}

MAX_RETRIES = 8
DOWNLOAD_WORKERS = 16
RETRY_BACKOFF_SECONDS = 3
RATE_LIMIT_BACKOFF_SECONDS = 15

# Output extension -> ffmpeg muxer name for the stream-copy remux.
CONTAINERS = {".mp4": "mp4", ".mkv": "matroska"}
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# ffmpeg may already be bootstrapped by the iQIYI or WeTV downloaders.
SHARED_TOOL_DIRS = [os.path.join(_BASE_DIR, "..", d, "tools") for d in ("iqiyi", "wetv")]


def parse_video_id(url_or_id: str) -> str:
    """Extract the Dailymotion video id from a page URL, short url, or a
    bare id.

    Examples:
      https://www.dailymotion.com/video/x9nz2mg -> x9nz2mg
      https://dai.ly/x9nz2mg                     -> x9nz2mg
      x9nz2mg                                    -> x9nz2mg
    """
    parsed = urllib.parse.urlparse(url_or_id)
    path = parsed.path.strip("/")
    if not path:
        return url_or_id.strip()
    return path.split("/")[-1]


def fetch_url(url: str, headers: dict | None = None, timeout: int = 15) -> bytes:
    req = urllib.request.Request(url, headers=headers or HEADERS, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_metadata(video_id: str) -> dict:
    data = fetch_url(METADATA_API.format(video_id))
    metadata = json.loads(data)
    if "error" in metadata:
        raise RuntimeError(f"Dailymotion returned an error: {metadata['error']}")
    return metadata


def parse_master_playlist(playlist_text: str, base_url: str) -> list[dict]:
    """Parse a master m3u8 playlist into a list of variants, each with
    'bandwidth' and 'url' (resolved to an absolute URL).
    """
    variants = []
    lines = playlist_text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF:"):
            attrs = line[len("#EXT-X-STREAM-INF:") :]
            bandwidth_match = re.search(r"BANDWIDTH=(\d+)", attrs)
            bandwidth = int(bandwidth_match.group(1)) if bandwidth_match else 0
            if i + 1 < len(lines):
                uri = lines[i + 1].strip().split("#", 1)[0]
                variants.append(
                    {"bandwidth": bandwidth, "url": urllib.parse.urljoin(base_url, uri)}
                )
    return variants


def parse_media_playlist(playlist_text: str, base_url: str) -> list[str]:
    """Parse a variant m3u8 playlist into a list of absolute segment URLs."""
    if "#EXT-X-KEY" in playlist_text:
        raise RuntimeError(
            "This stream is encrypted (EXT-X-KEY); this script cannot decrypt "
            "segments without ffmpeg."
        )

    segments = []
    for line in playlist_text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            segments.append(urllib.parse.urljoin(base_url, line))
    return segments


def sanitize_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = name.strip().strip(".")
    return name or "video"


def format_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024:
            return f"{num_bytes:.1f}{unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f}TB"


def read_urls_from_file(path: str) -> list[str]:
    urls = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)
    return urls


def resolve_video_info(url_or_id: str) -> tuple[str, list[str]]:
    """Resolve a Dailymotion URL/id to (title, list of segment urls),
    retrying on transient network errors.
    """
    video_id = parse_video_id(url_or_id)
    print(f"Resolving: {video_id}")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            metadata = fetch_metadata(video_id)
            title = metadata.get("title") or video_id

            qualities = metadata.get("qualities", {})
            auto = qualities.get("auto") or []
            if not auto:
                raise RuntimeError("No playable stream found for this video.")
            master_url = auto[0]["url"]

            master_playlist = fetch_url(master_url).decode("utf-8")
            variants = parse_master_playlist(master_playlist, master_url)
            if not variants:
                raise RuntimeError("No quality variants found in master playlist.")
            best = max(variants, key=lambda v: v["bandwidth"])

            media_playlist = fetch_url(best["url"]).decode("utf-8")
            segments = parse_media_playlist(media_playlist, best["url"])
            if not segments:
                raise RuntimeError("No segments found in media playlist.")

            return title, segments
        except (
            OSError,
            http.client.HTTPException,
            urllib.error.URLError,
        ) as e:
            if attempt == MAX_RETRIES:
                raise
            print(f"Resolve error ({e}), retrying ({attempt}/{MAX_RETRIES})...")


def download_segment(url: str) -> bytes:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return fetch_url(url, timeout=30)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                if attempt == MAX_RETRIES:
                    raise
                wait = RATE_LIMIT_BACKOFF_SECONDS * attempt
                print(f"\nRate limited (429), waiting {wait}s...")
                time.sleep(wait)
                continue
            raise
        except (
            IOError,
            http.client.IncompleteRead,
            http.client.HTTPException,
            socket.timeout,
            urllib.error.URLError,
        ) as e:
            if attempt == MAX_RETRIES:
                raise
            wait = RETRY_BACKOFF_SECONDS * attempt
            print(f"\nSegment error ({e}), retrying ({attempt}/{MAX_RETRIES})...")
            time.sleep(wait)


def download_segments(segments: list[str], dest_path: str, workers: int = DOWNLOAD_WORKERS) -> None:
    tmp_path = dest_path + ".part"
    total = len(segments)

    # Resume: if a .part file exists with fewer bytes than expected, we
    # can't know how many whole segments it holds reliably, so restart
    # cleanly rather than risk corrupting the stream.
    # Bounded window of in-flight futures keeps memory low while writing in order.
    with open(tmp_path, "wb") as f, ThreadPoolExecutor(workers) as pool:
        pending: deque = deque()
        next_idx = 0
        for i in range(1, total + 1):
            while next_idx < total and len(pending) < workers * 2:
                pending.append(pool.submit(download_segment, segments[next_idx]))
                next_idx += 1
            f.write(pending.popleft().result())
            percent = i * 100 / total
            print(f"\rSegment {i}/{total} ({percent:5.1f}%)", end="", flush=True)

    print()
    os.replace(tmp_path, dest_path)


def find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for directory in SHARED_TOOL_DIRS:
        for name in ("ffmpeg.exe", "ffmpeg"):
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate):
                return candidate
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def remux(ts_path: str, dest_path: str, ffmpeg: str) -> None:
    """Stream-copy the .ts into an mp4/mkv container, then drop the .ts."""
    muxer = CONTAINERS[os.path.splitext(dest_path)[1].lower()]
    tmp_path = dest_path + ".part"
    subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", ts_path, "-c", "copy", "-f", muxer, tmp_path],
        check=True,
    )
    os.replace(tmp_path, dest_path)
    os.remove(ts_path)


def save_video(segments: list[str], dest_path: str, workers: int) -> str:
    """Download segments to dest_path, remuxing to mp4/mkv when asked and possible.

    Returns the file actually written (a .ts if ffmpeg is unavailable).
    """
    ts_path = os.path.splitext(dest_path)[0] + ".ts"
    if os.path.splitext(dest_path)[1].lower() not in CONTAINERS:
        download_segments(segments, dest_path, workers)
        return dest_path

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        print("ffmpeg not found; saving as .ts instead (install ffmpeg or imageio-ffmpeg for mp4/mkv).")
        download_segments(segments, ts_path, workers)
        return ts_path

    download_segments(segments, ts_path, workers)
    print(f"Remuxing to {os.path.splitext(dest_path)[1]}...")
    remux(ts_path, dest_path, ffmpeg)
    return dest_path


def download_video(
    url_or_id: str,
    dest_path: str | None = None,
    fmt: str = "mp4",
    workers: int = DOWNLOAD_WORKERS,
) -> str:
    """Resolve and download a single Dailymotion video.

    Returns the path the video was saved to (or already existed at).
    """
    title, segments = resolve_video_info(url_or_id)
    print(f"Title: {title}")
    print(f"Segments: {len(segments)}")

    if not dest_path:
        dest_path = f"{sanitize_filename(title)}.{fmt}"

    if os.path.exists(dest_path):
        print(f"Skipping (already exists): {dest_path}")
        return dest_path

    print(f"Downloading to: {dest_path}")
    dest_path = save_video(segments, dest_path, workers)
    print("Done.")
    return dest_path


def download_batch(
    urls: list[str],
    output_dir: str | None,
    fmt: str = "mp4",
    workers: int = DOWNLOAD_WORKERS,
) -> int:
    out_dir = output_dir or "."
    os.makedirs(out_dir, exist_ok=True)

    failures = []
    for i, url in enumerate(urls, start=1):
        print(f"\n[{i}/{len(urls)}] {url}")
        try:
            title, segments = resolve_video_info(url)
            print(f"Title: {title}")
            print(f"Segments: {len(segments)}")

            dest_path = os.path.join(out_dir, f"{sanitize_filename(title)}.{fmt}")
            if os.path.exists(dest_path):
                print(f"Skipping (already exists): {dest_path}")
                continue

            print(f"Downloading to: {dest_path}")
            save_video(segments, dest_path, workers)
            print("Done.")
        except Exception as e:
            print(f"Failed: {e}")
            failures.append(url)

    print(f"\nCompleted {len(urls) - len(failures)}/{len(urls)} downloads.")
    if failures:
        print("Failed URLs:")
        for url in failures:
            print(f"  {url}")
    return len(failures)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download one or more Dailymotion videos."
    )
    parser.add_argument("url", nargs="?", help="Dailymotion page URL or video id")
    parser.add_argument(
        "output", nargs="?", help="Output file path (single URL mode only)"
    )
    parser.add_argument(
        "-f", "--file", help="Text file with one Dailymotion URL per line"
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        help="Directory to save downloaded videos into (batch mode)",
    )
    parser.add_argument(
        "--format",
        choices=["mp4", "mkv", "ts"],
        default="mp4",
        help="Output container (default: mp4; needs ffmpeg, otherwise .ts is kept)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DOWNLOAD_WORKERS,
        help=f"Parallel segment download threads (default: {DOWNLOAD_WORKERS})",
    )
    args = parser.parse_args()
    args.workers = max(1, args.workers)

    if not args.url and not args.file:
        parser.print_usage()
        sys.exit(1)

    if args.file:
        urls = read_urls_from_file(args.file)
        if not urls:
            print(f"No URLs found in {args.file}")
            sys.exit(1)
        failures = download_batch(urls, args.output_dir, args.format, args.workers)
        sys.exit(1 if failures else 0)

    try:
        download_video(args.url, args.output, args.format, args.workers)
    except urllib.error.HTTPError as e:
        print(f"\nDownload failed: HTTP {e.code} {e.reason}")
        sys.exit(1)


if __name__ == "__main__":
    main()
