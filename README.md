# content_tools

Modern media toolkit for lyrics alignment, karaoke captions burn-in, typography & subtitle styling, and video rendering.

## Features

- **Automated Lyrics Alignment**: Forced-alignment with Whisper and `stable-ts` to produce word-level karaoke timings.
- **Interactive Web Studio**:
  - Live video preview with draggable subtitle overlay.
  - Subtitle box width slider for narrow, blocky lyrics column wrapping.
  - Typography controls with **Helvetica as default**, grotesque lowercase mode, and semi-transparent opacity trailing.
  - Colors, outline stroke, drop shadow, text blur, pop scaling, letter spacing.
  - 3x3 alignment grid and absolute coordinate positioning.
  - **Lo-Fi Emo-Trap Audio-Reactive Engine**:
    - Color wash (crushed blacks, cold violet/slate tint, 65% warm desaturation) with an optional brightness/contrast/saturation/faded-blacks grade.
    - 15fps frame-rate decimation for hand-held camcorder feel.
    - Dynamic ISO noise layer mapped to audio high-frequencies (hi-hats/breathiness).
    - Subtle radial chromatic aberration (3px R/B shift).
    - "Fogged glass" variable Gaussian blur vignette and CRT monitor scanlines.
    - 808s sidechain pumping zoom bounce and mid-range fuzzed chord glitching.
  - Real-time CSS approximation in the web player.
  - 10-second exact preview render with audio-reactive FX.
  - Full video exports: both Lo-Fi audio-reactive and clean fast versions.
  - Live progress monitoring and job cancellation.
- **Covers tab**: drag a picture in and edit it into a single / album cover with the same Lo-Fi effects as the videos: sliders for every effect, zoom and framing, a black matte, the project logo on top, a title and the project name (all of which take the colour split and grain), and starting looks taken from earlier covers. The preview is rendered live; saving writes a PNG or JPEG (up to 3000 px) to `songs/<song>/exports/covers/` with its settings beside it, so it can be opened and tweaked again.
- **CLI Utilities**:
  - `lyrics_sync.py`: Fast CLI for batch alignment, styling, and rendering.
  - `video_fx.py`: Audio-reactive video post-processing engine.
  - `mov_to_mp4.py`: High-quality MOV to MP4 (H.264/AAC) conversion.
  - YouTube (16:9, up to 4K) masters are edited in the Studio's **YouTube 16:9** format: each song's YouTube version and exports live in its own folder, lyric timings are shared with the mobile version (offset auto-detected), and renders use a high-quality YouTube encode profile.
  - `stitch_segments.py`: Joins shorter Oto export ranges into one video (video copied, sound rebuilt).

## Quickstart

### 1. Install dependencies

```bash
pip install -e ".[dev]"
```

*Note: Requires `ffmpeg`. If not installed via brew, `imageio-ffmpeg` is automatically used as fallback.*

### 2. Launch the Web Studio

```bash
python3 lyrics_sync_ui.py
```

Then open [http://127.0.0.1:8765](http://127.0.0.1:8765) in your browser.

If you are running the tools on a different asset folder, pass `--project-root`:

```bash
python3 lyrics_sync_ui.py --project-root /path/to/media_assets
```

### 3. Organise your media (one folder per song)

Everything lives under `songs/<name>/` (master, lyrics, timings, footage, exports) and unassigned files in `inbox/`. Create songs and drop files onto them in the **Songs** tab. If you still have the old flat layout (`wav_files/`, `lyrics/`, `sm_content/`, `oto_generated_clips/`, `recordings/`):

```bash
python3 migrate_library.py                # dry run: prints every planned move
python3 migrate_library.py --apply        # moves the files (prints the undo command)
```

### 4. CLI Usage

Use the assets of a song in the library (`songs/<name>/`):

```bash
python3 lyrics_sync.py --song "espacio tiempo (2am)"
```

Or pass explicit video and lyrics paths:

```bash
python3 lyrics_sync.py path/to/video.mp4 path/to/lyrics.txt
```

Run tests:

```bash
python3 -m unittest discover -s tests -v
```

## New device / Google Drive

The media (`songs/`, `inbox/`, `pics/`, `other_pics/`, `gemini_gens/`, `docs/`, the producer tag and presets in `.content_tools/`) is kept in Google Drive with [rclone](https://rclone.org). Previews, proxies, beat caches and the trash are not synced; `sync_filters.txt` holds the exact list.

On a new Mac or Linux machine:

```bash
curl -fsSL https://raw.githubusercontent.com/smartinez1/content_tools/main/bootstrap.sh | bash -s -- ~/cerca
```

On Windows: download `bootstrap.ps1` and run `.\bootstrap.ps1 -Root C:\cerca`. Either script installs what is missing (Python, git, ffmpeg, rclone), clones the code, creates the folders, signs you in to Google once, and offers to pull the media (about 26 GB).

In the studio, the Songs tab has a **Google Drive** card: sign in, compare, push and pull with a progress bar (Preview only = dry run). Or from `content_tools/`:

```bash
.venv/bin/python drive_sync.py status   # what a push and a pull would change
.venv/bin/python drive_sync.py push     # this device -> Drive folder "cerca-library"
.venv/bin/python drive_sync.py pull     # Drive -> this device
```

(`content-tools-sync` is the same command once installed.) Use `--dry-run` to preview and `--remote` or `$CONTENT_TOOLS_REMOTE` for another Drive folder. Push on one device, then pull on the other. A newer file is never overwritten by an older one, and replaced or deleted files are kept in `cerca-library-trash/<time>/` on Drive (push) or `.content_tools/trash/sync-<time>/` (pull). rclone's built-in Google client is shared and slow at times; for faster transfers create your own client ID ([guide](https://rclone.org/drive/#making-your-own-client-id)).

## License

MIT

**"This app has reached its sign-in rate limit" (Error 403: rate_limit_exceeded)?** That is rclone's shared Google client being capped; it is not your account. Make your own client ([guide](https://rclone.org/drive/#making-your-own-client-id)): in console.cloud.google.com create a project, enable the Google Drive API, set up the OAuth consent screen (External, add yourself as a test user, then publish it to "In production" so tokens don't expire after 7 days) and create an OAuth client ID of type Desktop app. Then run setup with it:

```bash
CONTENT_TOOLS_CLIENT_ID=<id> CONTENT_TOOLS_CLIENT_SECRET=<secret> content-tools-sync setup
```

If a `gdrive` remote already exists, remove it first with `rclone config delete gdrive`.
