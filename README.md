# Film Crawl

Film Crawl is a collection of command-line download tools, organized by service. Each service folder has its own `main.py`, usage guide, and dependencies where needed.

## Downloader Types

- **Odysee**: Resolve public Odysee page URLs and download videos. Uses the public resolve API and does not bypass access controls. See [odysee/README.md](odysee/README.md).
- **Dailymotion**: Download videos by fetching HLS segments in parallel threads and remuxing to MP4/MKV (FFmpeg needed for that; falls back to `.ts`). See [dailymotion/README.md](dailymotion/README.md).
- **YouTube**: Download videos with `yt-dlp`; uses `imageio-ffmpeg` to merge separate audio and video streams when required. See [youtube/README.md](youtube/README.md).
- **iQIYI**: Interactive and batch video downloads, subtitles-only mode, episode-link extraction, and Sonarr naming. Windows video downloads bootstrap `N_m3u8DL-RE` and FFmpeg in the service folder. See [iqiyi/README.md](iqiyi/README.md).
- **Phimfly**: Batch subtitle downloading and current-season episode-link extraction. Requires private Phimfly cookies in Netscape format. See [phimfly/README.md](phimfly/README.md).
- **Viu**: Download subtitle tracks from episode pages and generate season episode URL lists. See [viu/README.md](viu/README.md).
- **WeTV**: Download videos (HLS via `N_m3u8DL-RE`) and subtitles for episodes or whole series. Requires private WeTV cookies in Netscape format for VIP content. See [wetv/README.md](wetv/README.md).

## Setup

Use Python 3.10 or later. Create one virtual environment at the repository root and install the combined requirements:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Activate this environment once in each new terminal. Then change into a service directory before running its `main.py`; this keeps each downloader's relative input, cookie, and output paths separate. The service-specific `requirements.txt` files can also be installed into the same environment when you only need selected services. Odysee and Dailymotion use only the Python standard library.

## Shared Sonarr Renamer

The root-level `rename_sonarr.py` works with output from any downloader. It previews changes by default, recognizes language names and codes in subtitle filenames, and infers seasons from `SxxEyy` names unless `--season` is supplied. Files are moved into `Downloads/<Show>/` with videos at the show-folder root. If the selected show has multiple recognized subtitle languages, each gets a subfolder such as `en/` or `vi/`; a single language stays at the show-folder root. Dry-run output shows full source and destination paths. `--source-show` selects the source title or alias; by default it uses `--show`, matching case, punctuation, and Vietnamese accents insensitively. Before applying, the tool refuses the entire operation if destinations collide or already exist.

```powershell
python rename_sonarr.py --show Reply.1994 --source-show "Reply 1994" --downloads phimfly/Downloads/Phimfly
python rename_sonarr.py --show Reply.1994 --source-show "Reply 1994" --downloads phimfly/Downloads/Phimfly --apply
```

See `python rename_sonarr.py --help` for resolution and ignored-folder options.

## Privacy and generated files

Do not commit browser cookies or other authentication data. Each service README explains where its local cookie file belongs. Virtual environments, logs, downloaded media, temporary files, and bootstrapped executables are excluded by [.gitignore](.gitignore).
