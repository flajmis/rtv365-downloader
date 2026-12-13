# RTV 365 downloader

Downloads a video (or audio) recording from [365.rtvslo.si](https://365.rtvslo.si) using `ffmpeg`.

## Requirements

- Python 3.8+
- `ffmpeg` on your PATH (`sudo apt install ffmpeg`)
- Python packages `requests` and (for the web interface) `flask`:
  `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`

No browser, Selenium or Chrome is needed any more.

## Web interface

```bash
.venv/bin/python rtv_web.py          # then open http://127.0.0.1:8765/
```

| Page | What it does |
|---|---|
| **Browse** | libraries (shown as buttons, the active one highlighted), sorting (added date, expiry date, name, status; ascending/descending), second-level filters, series list, text search; tick videos, choose a quality (default: best available, or max 1080p … 240p, or audio only) and add them to the queue (already queued ones are marked); every title links to its page on 365.rtvslo.si, and hovering shows the description |
| **Queue** | live progress bar, speed, ETA for the running download; pause/resume the worker, cancel the current download, retry, remove, move a video to the front, change the quality of a pending video |
| **Config** | edit `config.json` (download folder, quality, audio only, web address/port, access token); shows the effective folder and free disk space |
| **Logs** | recent worker messages |

The same data is available as JSON: `/api/status`, `/api/queue`, `/api/libraries`, `/api/search?lib=ID&q=...`, `/api/config`.

- The download worker runs inside the web app (`--no-worker` or `autostart_worker: false` disables it). The CLI worker `rtv_worker.py` still works, but only one worker can run at a time (`worker.lock`).
- By default it listens on `127.0.0.1` only. To reach it from the LAN set `web_host` (e.g. `0.0.0.0`) **and** a `web_token`; the app refuses to start otherwise. The token is sent as a cookie (log in once) or as `Authorization: Bearer <token>`. There is no HTTPS, so use it only on a trusted network or behind a reverse proxy.
- All state-changing requests need a CSRF token, and in local-only mode requests with a foreign `Host` header are rejected (DNS-rebinding protection).
- Settings marked "restart" on the Config page need a restart of `rtv_web.py`. To run it as a service see [Start at boot](#start-at-boot).
- Tests: `.venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest tests`.

### Start at boot

`deploy/rtv-web.service` is a systemd user unit. It assumes the project is in `~/Public/rtv365_downloader` with its `.venv`; adjust the paths if not.

```bash
mkdir -p ~/.config/systemd/user
cp deploy/rtv-web.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now rtv-web
loginctl enable-linger "$USER"        # start at boot, without anyone logging in
```

Stop any copy you started by hand first, as the port can only be used once.

```bash
systemctl --user status rtv-web       # is it running?
systemctl --user restart rtv-web      # after changing code or config
journalctl --user -u rtv-web -e       # errors (requests are logged to web.log)
```

### Access over Tailscale

To reach the web interface from your other devices, set these in `config.json`, then restart:

```json
{
  "web_host": "100.x.y.z",
  "web_token": "a-long-random-string"
}
```

`web_host` is the machine's Tailscale address (`tailscale ip -4`); a token can be generated with `python3 -c "import secrets; print(secrets.token_urlsafe(16))"`. Open `http://100.x.y.z:8765/` (or use the machine's MagicDNS name) and enter the token. The app then listens on that address only, so `127.0.0.1` and the LAN no longer reach it.

### Extending (e.g. torrents)

```
rtv365/
  core/        config (schema + validation), queue store, paths, errors
  sources/     Source plugins: libraries(), search(), to_row()      (rtv365.py)
  downloaders/ Downloader plugins: can_handle(row), download(...)   (hls_ffmpeg.py)
  worker.py    takes pending rows, picks the Downloader by row["kind"], tracks progress
  web/         Flask app, templates, static files
```

A queue row has `source` (who found it) and `kind` (who downloads it); old rows default to `rtv365`/`hls`. To add a torrent downloader: write `rtv365/downloaders/torrent.py` with a `Downloader` subclass (`kind = "torrent"`, optional `config_fields` that appear on the Config page automatically), decorate it with `@registry.downloader`, import it in `rtv365/downloaders/__init__.py`, and add rows with `kind="torrent"` (e.g. from an "Add magnet" form). Nothing in the worker or queue needs to change. A new site is a `Source` subclass registered with `@registry.source`.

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
`queue.json` (created on first use) holds one row per video: `id, title, library, broadcastDate, duration, expirationDate, url, status, added_at, downloaded_at, file, error, source, kind, options` (`options` holds a per-video `quality` or `audio`; rows from older versions get defaults). You can edit it by hand while no tool is writing. See [Configuration](#configuration) to change the download root (default `./rtv`).
Some recordings expire (the expiry date is shown in the list), so queue them before they vanish.

**Downloading something again:** downloaded rows are never retried automatically. Remove the row (Queue page → *Remove*, or `rtv_browse.py --remove ID`; the file is kept) and add the video again. Files are never overwritten: if the name exists, the new file gets an `_<id>` suffix, so delete the old file first if you want to replace it.

## Configuration

Edit it on the web Config page, or copy `config.example.json` to `config.json` and edit it by hand (`config.json` is git-ignored):

```json
{
  "download_dir": "/mnt/media/rtv"
}
```

Other keys: `quality`, `audio_only`, `autostart_worker`, `web_host`, `web_port`, `web_token` (see `config.example.json`).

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
- `ffmpeg ... 403 Forbidden` on some videos: the highest-quality stream is sometimes refused by the server while a lower one works; queue that video with a lower max quality (e.g. 720p).
- "No streams found" / API error: the recording may be geo-blocked, paid, removed or expired.
- Only download content you are entitled to; respect RTV's terms of use.

## Test status

- Queue, browse and worker tested 2026-11-18 end to end: two short clips (Shorts library) and one full-length film (*Romantična komedija*, 1h36, 2.4 GB, ~2.5 h at 0.7-3x real-time), which ended as `downloaded` in `rtv/filmi/`.
- Web interface tested 2026-12-13: automated tests (`tests/`, mocked API and downloader) plus a real download of a short clip through the web UI with live progress.
- Single-video mode tested 2026-11-17 against `https://365.rtvslo.si/arhiv/tuji-filmi/175261137` (first 20 s at 360p).
- Long downloads: a film can take hours, so start the worker in the background (`nohup python3 rtv_worker.py > worker.log 2>&1 &`) or from cron. If it is killed mid-download, the row is reset to `pending` and re-downloaded from scratch on the next start.
