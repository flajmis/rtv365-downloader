# RTV 365 downloader

Downloads a video (or audio) recording from [365.rtvslo.si](https://365.rtvslo.si) using `ffmpeg`.

## Requirements

- Python 3.8+
- `ffmpeg` on your PATH (`sudo apt install ffmpeg`)
- Python package `requests` (`python3 -m pip install requests`)

No browser, Selenium or Chrome is needed any more.

## Quick start: browse, queue, download

```bash
python3 rtv_browse.py          # pick a library, browse newest -> oldest, select videos
python3 rtv_worker.py          # download everything that is pending, one at a time
```

### `rtv_browse.py`
Lists the libraries (Dokumentarne, Serije, Filmi, ...), then shows the videos of the chosen one, 30 per page.
Some libraries have a second filter step (0 or Enter = all):

| Library | Filter |
|---|---|
| Dokumentarne | Tuji dokumentarci, Dokumentarci – kulturno-umetniški |
| Filmi | Slovenski filmi, Tuji filmi |
| Serije | one entry per series (built from the live data); episodes are grouped by series and listed in watch order, seasons like `(II.)` merged into the main series |

The fixed filters live in `SHOW_FILTERS` in `rtv_common.py`.
Videos already in the queue are marked `[PENDING]`, `[DOWNLOADING]`, `[DOWNLOADED]`, `[FAILED]` or `[EXPIRED]` and cannot be selected again.

| Input | Action |
|---|---|
| `1,3,5-8` | select videos (numbers are global, selections persist across pages) |
| `u 3` | unselect |
| `n` / `p` | next / previous page |
| `d` | add the selection to the queue |
| `q` | quit without adding |

Other options: `--library filmi` (skip the menu), `--filter "tuji filmi"` (skip the filter menu: part of a filter or series name, or `all`), `--queue` (show the queue), `--remove ID...` (remove rows; the only way rows ever disappear), `--retry ID...` (failed/expired -> pending).

### `rtv_worker.py`
Takes the oldest `pending` row, downloads it to `rtv/<library>/<Title>.mkv`, marks it `downloaded` and continues until nothing is pending. Rows are **never deleted**, so you will not queue the same video twice. Failures are stored as `failed` (with the error) and recordings that are gone/expired as `expired`.
Options: `--once` (one video only), `-q 720` (max height), `--audio`.
A second worker exits immediately if one is already running, and rows left in `downloading` by a crash go back to `pending`. Files are written as `.part` and renamed on success.

Run it periodically, e.g. cron (`crontab -e`):

```
0 3 * * *  cd /path/to/rtv365_downloader && python3 rtv_worker.py >> worker.log 2>&1
```

### Queue file
`queue.json` (created on first use) holds one row per video: `id, title, library, broadcastDate, duration, expirationDate, url, status, added_at, downloaded_at, file, error`. You can edit it by hand while no tool is writing. See [Configuration](#configuration) to change the download root (default `./rtv`).
Some recordings expire (the expiry date is shown in the list), so queue them before they vanish.

## Configuration

Copy `config.example.json` to `config.json` and edit it (`config.json` is git-ignored):

```json
{
  "download_dir": "/mnt/media/rtv"
}
```

`download_dir` is the download root; videos go to `<download_dir>/<library>/<Title>.mkv`. `~` is expanded and a relative path is relative to the scripts' folder. Default: `./rtv`. The `RTV_DOWNLOAD_DIR` environment variable, if set, overrides the file.

## Single video: `rtv.py`

```bash
python3 rtv.py URL [-audio] [-q HEIGHT] [--list]
```

| Option | Meaning |
|---|---|
| `URL` | Page URL ending in the numeric recording id, e.g. `https://365.rtvslo.si/arhiv/tuji-filmi/175261137` |
| `-audio` | Extract audio only, saved as `.mp3` |
| `-q HEIGHT` | Highest video height to download (default: best) |
| `--list` | Only print the available qualities and stream URLs |

Output goes to the current directory as `<Title>.mkv` (or `.mp3`), transliterated to ASCII.

## How it works

The site's own player calls two public API endpoints, and so does this script:

0. Listings come from `ava/getShowTypes` (libraries) and `ava/getSearch2?showTypeId=...&sort=date&order=desc` (videos). Note: the API's `pageNumber` is 0-based.
1. `api.rtvslo.si/ava/getRecordingDrm/<id>` returns the title and a short-lived `jwt`.
2. `api.rtvslo.si/ava/getMedia/<id>?jwt=...` returns signed HLS (`playlist.m3u8`) URLs per quality.
3. `ffmpeg` downloads the stream (including the AES-128 decryption) and copies it into an `.mkv` without re-encoding.

The `client_id` in the script is the public one embedded in the website's player JavaScript. If the site changes it, look for `API_CLIENT_ID` in `https://img.rtvslo.si/_static/*/rtv4d/jw7/jquery.play.jw7-next.js`.

## Notes / troubleshooting

- **Why it was rewritten:** the old version drove headless Chrome via `selenium-wire`; the API route is faster and more robust.
- Stream links expire after a few hours; the script fetches fresh ones on every run.
- "No streams found" / API error: the recording may be geo-blocked, paid, removed or expired.
- Only download content you are entitled to; respect RTV's terms of use.

## Test status

- Queue, browse and worker tested 2026-11-18 end to end: two short clips (Shorts library) and one full-length film (*Romantična komedija*, 1h36, 2.4 GB, ~2.5 h at 0.7-3x real-time), which ended as `downloaded` in `rtv/filmi/`.
- Single-video mode tested 2026-11-17 against `https://365.rtvslo.si/arhiv/tuji-filmi/175261137` (first 20 s at 360p).
- Long downloads: a film can take hours, so start the worker in the background (`nohup python3 rtv_worker.py > worker.log 2>&1 &`) or from cron. If it is killed mid-download, the row is reset to `pending` and re-downloaded from scratch on the next start.
