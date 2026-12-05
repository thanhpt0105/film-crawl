# Dailymotion Downloader

Download Dailymotion videos as `.mp4` (default), `.mkv` or MPEG transport stream (`.ts`) files. The downloader fetches HLS segments directly in parallel threads, then remuxes them into the chosen container without re-encoding.

## Requirements

Python 3.10 or later. No third-party packages are required for `.ts` output. `.mp4` and `.mkv` output needs FFmpeg, found automatically on `PATH`, in `../iqiyi/tools` or `../wetv/tools`, or via the `imageio-ffmpeg` package from the shared root `.venv`. If FFmpeg is not found, the video is saved as `.ts` with a warning.

## Download

Run commands from this directory.

Download one page URL or video ID:

```powershell
python main.py "<dailymotion url or video id>"
```

Choose the output filename; its extension (`.mp4`, `.mkv` or `.ts`) selects the container:

```powershell
python main.py "<dailymotion url>" "video.mkv"
```

Batch-download URLs from a text file, one per line:

```powershell
python main.py -f urls.txt -o downloads
python main.py -f urls.txt -o downloads --format mkv
```

## Options

- `--format {mp4,mkv,ts}`: output container when no filename is given (default `mp4`).
- `--workers N`: parallel segment download threads (default 16). Lower it if Dailymotion starts rate limiting you.

The downloader retries transient segment failures, writes segments in order, and skips files that already exist.
