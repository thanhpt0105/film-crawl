# WeTV Downloader

Download WeTV (`wetv.vip`) episodes and subtitles. Streams are plain HLS and are downloaded with `N_m3u8DL-RE`; subtitles come from the same player API response.

## Requirements

Python 3.10 or later. Use the shared root `.venv` and follow the setup instructions in the repository [README](../README.md). To install only WeTV dependencies into that environment, run from the repository root:

```powershell
python -m pip install -r wetv/requirements.txt
```

On Windows, `N_m3u8DL-RE` and FFmpeg are downloaded into `tools/` automatically (binaries already in `../iqiyi/tools` are reused). On other systems they must be on `PATH`.

## Cookies

VIP episodes need a logged-in account. Export your `wetv.vip` browser cookies in Netscape format to `cookies/cookies.txt` (private, git-ignored). Without cookies the API only returns a 5-minute trial preview or a "pay limit" error; the downloader refuses trial-length streams (shorter than the episode) unless `--allow-preview` is passed.

## Download

Run from this directory:

```powershell
python main.py "https://wetv.vip/en/play/5ntcr8ntlf1ql05/z4103w5gvib-EP01%3A_Daughter_of_a_Concubine"
```

Whole series, or selected episodes, from any episode (or series) URL:

```powershell
python main.py --series "<WeTV URL>"
python main.py --series --episodes 1-5,8 "<WeTV URL>"
```

Common options:

```powershell
python main.py --url-file urls.txt --quality 720p --lang en --lang vi
python main.py "<WeTV URL>" --lang all --subtitles-only
```

- `--quality`: maximum resolution (`1080p` default, falls back to the best available below it).
- `--lang`: subtitle code such as `en`, `vi`, `zh-cn`, or `all` (default `en`).
- `--overwrite`: re-download videos that already exist, e.g. to replace a 720p file with 1080p. The old file is replaced only after the new download succeeds.
- `--season`: season number used in `SxxEyy` names (default 1). `--title` overrides the series title.
- `--cookies`, `--output`, `--retries`, `--retry-delay`, `--download-delay`: see `--help`.

Files are saved as `Downloads/<Series>/<Series>.S01E01.mp4` and `<Series>.S01E01.<lang>.srt`. Existing non-empty files are skipped, and one failed episode does not stop the rest.

## Sonarr Naming

```powershell
python ..\rename_sonarr.py --show Daughter.of.a.Concubine --downloads Downloads
python ..\rename_sonarr.py --show Daughter.of.a.Concubine --downloads Downloads --apply
```
