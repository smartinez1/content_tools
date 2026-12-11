"""routes_stitch: routes of the content_tools web studio (registered by lyrics_sync_ui)."""

import math
import os
import sys
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request

sys.path.insert(0, str(Path(__file__).resolve().parent))

import library
from lyrics_sync import (
    FORMATS,
    PROJECT_ROOT,
)
from stitch_segments import (
    Cancelled as StitchCancelled,
)
from stitch_segments import (
    discover_groups,
    probe_video,
    stitch,
)

router = APIRouter()
ui = None  # the lyrics_sync_ui module, set by bind() (it may be running as __main__)


def bind(module) -> None:
    global ui
    ui = module


_PROBE_CACHE: dict[tuple, dict] = {}


def _probe_cached(ffmpeg: str, path: Path) -> dict:
    key = (str(path), path.stat().st_mtime_ns, path.stat().st_size)
    if key not in _PROBE_CACHE:
        if len(_PROBE_CACHE) > 400:
            _PROBE_CACHE.clear()
        _PROBE_CACHE[key] = probe_video(ffmpeg, path)
    return _PROBE_CACHE[key]


def _inside_project(value: str | None, default: Path) -> Path:
    """Resolve a path the browser sent, refusing anything outside the project."""
    root = PROJECT_ROOT.resolve()
    if not value:
        return default
    candidate = Path(value).expanduser()
    candidate = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if candidate != root and root not in candidate.parents:
        raise HTTPException(status_code=400, detail="Path must be inside the project folder.")
    return candidate


def _compose_name(song: library.Song, target: str) -> str:
    return f"{song.name} - Compose 4K.mp4" if target == "youtube" else f"{song.name} - Compose.mp4"


@router.get("/api/stitch-sources")
def stitch_sources(song: str | None = None):
    owner = ui.song_or_404(song)
    base = owner.oto_dir
    ffmpeg = ui.find_ffmpeg()
    master = owner.master

    groups = []
    for name, files in (discover_groups(base) if base.is_dir() else []):
        try:
            infos = [_probe_cached(ffmpeg, f) for f in files]
        except RuntimeError:
            continue
        targets = {
            fmt: {
                "path": ui._rel(owner.footage_dir / _compose_name(owner, fmt)),
                "exists": (owner.footage_dir / _compose_name(owner, fmt)).is_file(),
                "current": ui._source_of_format(owner, fmt) is not None
                and ui._source_of_format(owner, fmt).name == _compose_name(owner, fmt),
            }
            for fmt in FORMATS
        }
        groups.append({
            "name": name,
            "seconds": round(sum(i["duration"] for i in infos), 2),
            "width": infos[0]["width"],
            "height": infos[0]["height"],
            "fps": infos[0]["fps"],
            "segments": [
                {
                    "name": f.name,
                    "path": ui._rel(f),
                    "url": f"/api/video/stitch?path={quote(ui._rel(f))}",
                    "seconds": round(i["duration"], 2),
                    "frames": i["frames"],
                    "width": i["width"],
                    "height": i["height"],
                    "fps": i["fps"],
                    "size_mb": round(f.stat().st_size / 1e6, 1),
                }
                for f, i in zip(files, infos)
            ],
            "targets": targets,
            "suggested_target": (
                "youtube" if library.classify_video(infos[0]["width"], infos[0]["height"]) == "youtube" else "mobile"
            ),
        })
    return {
        "song": owner.id,
        "folder": ui._rel(base),
        "groups": groups,
        "audio": (
            {"name": master.name, "seconds": round(ui.get_duration(master), 2)} if master else None
        ),
        "defaults": {"audio_start": "auto", "reencode": False},
    }


@router.post("/api/stitch")
def start_stitch(payload: dict = Body(...)):
    owner = ui.song_or_404(payload.get("song"))
    folder = owner.oto_dir
    group = (payload.get("group") or "").strip()
    if not group:
        raise HTTPException(status_code=400, detail="group required")

    found = dict(discover_groups(folder) if folder.is_dir() else []).get(group)
    if not found:
        raise HTTPException(status_code=404, detail=f"No .mp4 pieces for {group!r} in {ui._rel(folder)}")

    # The browser may send its own order (e.g. after reordering the list).
    order = payload.get("files")
    if order:
        by_name = {p.name: p for p in found}
        missing = [n for n in order if n not in by_name]
        if missing:
            raise HTTPException(status_code=400, detail="Unknown segment(s): " + ", ".join(missing))
        files = [by_name[n] for n in order]
    else:
        files = found
    if len(files) < 2:
        raise HTTPException(status_code=400, detail="Need at least two segments to join.")

    audio_path = None
    if payload.get("use_master", True) and owner.master:
        audio_path = owner.master
    elif payload.get("use_master") is True:
        raise HTTPException(status_code=404, detail="This song has no master audio yet.")

    raw_start = payload.get("audio_start") or 0
    if raw_start == "auto":
        audio_start = "auto"  # measured from the first piece while joining
    else:
        try:
            audio_start = float(raw_start)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="audio_start must be a number or 'auto'")
        if not math.isfinite(audio_start):
            raise HTTPException(status_code=400, detail="audio_start must be a number or 'auto'")
        audio_start = max(-ui.MAX_TIME_OFFSET * 2, audio_start)

    target = payload.get("target") or "youtube"
    if target not in FORMATS:
        raise HTTPException(status_code=400, detail=f"Unknown format {target!r}")
    output = owner.footage_dir / _compose_name(owner, target)

    reencode = bool(payload.get("reencode"))
    job = ui.Job("stitch", group)
    with ui.jobs_lock:
        ui.jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Starting..."

        def progress(fraction, message):
            job.progress = round(fraction * 100, 1)
            job.message = message

        # Write next to the target and only move it into place on success, so a failed or
        # cancelled join never leaves a half-written file or destroys an existing video.
        scratch = output.with_name(f"{output.stem}.part.mp4")
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            result = stitch(
                files,
                scratch,
                audio=audio_path,
                audio_start=audio_start,
                reencode=reencode,
                on_progress=progress,
                cancel_check=lambda: job.cancel_requested,
            )
            os.replace(scratch, output)
            # the joined video becomes the song's version for that format
            fresh = library.Song(owner.folder)
            vid = fresh.video(payload.get("video")) if payload.get("video") else None
            if vid is not None and vid.get("format") == target and vid.get("kind") == "lyric":
                vid["source"] = fresh.rel(output)  # the selected video, when it is of that format
            else:
                fresh.set_video_source(fresh.ensure_default_video(target), fresh.rel(output))
            fresh.save()
            result["output"] = str(output)
            job.status = "completed"
            job.progress = 100.0
            job.message = (
                f"Done: {result['seconds']:.2f} s, {result['frames']} frames, "
                f"{result['width']}x{result['height']} @ {result['fps']:g} fps. "
                f"Now the song's {FORMATS[target]['label']} video."
            )
            if result["audio"] == "master" and result["audio_confidence"] is not None:
                job.message += (
                    f" Master aligned automatically ({result['audio_start']:+.3f} s, "
                    f"{result['audio_confidence']:.0%} match)."
                )
            if result["faded"] and result["audio"] != "master":
                job.message += " Warning: some pieces end with Oto's fade-out (use the song master as the sound)."
            job.output_url = f"/api/video/stitch?path={quote(ui._rel(output))}"
            job.result = result
        except StitchCancelled:
            scratch.unlink(missing_ok=True)
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            scratch.unlink(missing_ok=True)
            job.status = "failed"
            job.error = str(e)
            job.message = f"Error: {e}"

    ui.executor.submit(run)
    return {"job_id": job.id, "output": ui._rel(output)}


@router.get("/api/video/stitch")
def stream_stitch(path: str, request: Request):
    target = _inside_project(path, PROJECT_ROOT / "missing.mp4")
    if target.suffix.lower() != ".mp4" or not target.is_file():
        raise HTTPException(status_code=404, detail="Stitched video not found")
    return ui.range_streaming_response(request, target)
