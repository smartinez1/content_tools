"""routes_snippets: routes of the content_tools web studio (registered by lyrics_sync_ui)."""

import sys
import uuid
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

import cv2
from fastapi import APIRouter, Body, HTTPException, Request, Response

sys.path.insert(0, str(Path(__file__).resolve().parent))

import library
import routes_brand
from lyrics_sync import (
    DEFAULT_FORMAT,
    FORMATS,
)
from snippets import (
    MAX_SNIPPET_SECONDS,
    SnippetConfig,
    detect_beats,
    render_snippet,
    render_snippet_frame,
    sync_to_beats,
)

router = APIRouter()
ui = None  # the lyrics_sync_ui module, set by bind() (it may be running as __main__)


def bind(module) -> None:
    global ui
    ui = module


SNIPPET_SUFFIX = " - lyrics.mp4"


def _snippets_dir(song: library.Song, fmt: str = DEFAULT_FORMAT) -> Path:
    return song.snippets_dir(fmt)


def _snippet_source(song_name: str, fmt: str = DEFAULT_FORMAT, video: str | None = None) -> Path | None:
    """The rendered video snippets are cut from: the selected video's export (a lyric render or an
    edit export), else the format's default lyric video."""
    song = ui.lib().get(song_name)
    if song is None:
        return None
    v = song.video(video) if video else song.default_video(fmt)
    return song.video_export(v) if v else (song.lyric_video(fmt) if not video else None)


def _fmt_stamp(t: float) -> str:
    return f"{int(t // 60):02d}m{t % 60:05.2f}s"


def _snippet_beats(payload: dict, video: Path, cfg: SnippetConfig):
    """The beat grid snippets snap to: the one the Edit tab uses, following a tempo set by hand for the song (or the
    tempo of the song version the video plays)."""
    owner = ui.lib().get(payload.get("song_name") or "")
    a = (owner.analysis or {}) if owner else {}
    hint = a["bpm"] if (a.get("override") or {}).get("bpm") else None
    ver = owner.video_version(owner.video(payload.get("video"))) if owner and payload.get("video") else None
    if ver:  # the export already plays at the version's tempo
        hint = ver["bpm"]
    return detect_beats(video, cfg.start, cfg.end, hint, ui.data_dir() / "beats")


@router.get("/api/video/beats")
def video_beats(song: str, video: str | None = None, format: str | None = None, export: bool = False):
    """The beat times of a video, for the marks on a timeline: its source (the Oto editor) or, with ``export``, the
    rendered file snippets are cut from. Empty when no beat can be found."""
    owner = ui.song_or_404(song)
    fmt = ui._format_id(format)
    v = owner.video(video) if video else owner.default_video(fmt)
    path = _snippet_source(song, fmt, video) if export else (owner.video_source(v) if v else None)
    if not path:
        raise HTTPException(status_code=404, detail="Video not found")
    a = owner.analysis or {}
    hint = a.get("bpm") if (a.get("override") or {}).get("bpm") else None
    ver = owner.video_version(v) if v else None
    if ver and (export or owner.video_version_baked(v)):  # the picture already plays at the version's tempo
        hint = ver["bpm"]
    beats = detect_beats(path, 0.0, 1e9, hint, ui.data_dir() / "beats")
    return {"beats": [round(float(b), 3) for b in beats]}


def _snippet_request(payload: dict) -> tuple[Path, SnippetConfig, float]:
    """Validate a snippet request up front, so problems come back as a precise 4xx message."""
    song = payload.get("song_name") or ""
    owner = ui.lib().get(song)
    v = owner.video(payload.get("video")) if owner and payload.get("video") else None
    fmt = v["format"] if v else ui._format_id(payload.get("format"))
    video = _snippet_source(song, fmt, payload.get("video"))
    if not video:
        raise HTTPException(
            status_code=404,
            detail=f"No rendered video for '{song}'. Render it in the Studio first.",
        )
    cfg = SnippetConfig.from_dict(payload.get("config") or {})
    duration = ui.get_duration(video)
    if cfg.end <= cfg.start:
        raise HTTPException(status_code=422, detail="The end time must be after the start time.")
    if cfg.start >= duration:
        raise HTTPException(
            status_code=422, detail=f"Start {cfg.start:.2f}s is past the end of the video ({duration:.2f}s)."
        )
    if cfg.end > duration + 0.05:
        raise HTTPException(
            status_code=422, detail=f"End {cfg.end:.2f}s is past the end of the video ({duration:.2f}s)."
        )
    if cfg.clip_duration > MAX_SNIPPET_SECONDS:
        raise HTTPException(
            status_code=422, detail=f"Snippets are limited to {MAX_SNIPPET_SECONDS:.0f}s; this one is "
                                    f"{cfg.clip_duration:.1f}s."
        )
    if cfg.transition_duration > cfg.clip_duration:
        cfg.transition_duration = max(0.2, cfg.clip_duration)
    return video, cfg, duration


@router.get("/api/snippet-sources")
def snippet_sources(format: str | None = None, all: bool = False):
    """Rendered videos snippets can be cut from: one row per video that has an export. ``all`` lists
    every format (the header's video picker decides); otherwise only the given format's."""
    fmt = ui._format_id(format)
    songs = []
    for song in ui.lib().songs():
        for f in (FORMATS if all else [fmt]):
            vids = [v for v in song.videos() if v.get("format") == f]
            rows = [(v, song.video_export(v)) for v in vids]
            if not any(r[1] for r in rows) and not song.default_video(f) and song.lyric_video(f):
                rows = [(None, song.lyric_video(f))]  # a render whose video entry is gone
            for v, video in rows:
                if video:
                    songs.append({"name": song.name, "video": v["id"] if v else None, "tag": v["tag"] if v else "main",
                                  "format": f, "duration": ui.get_duration(video),
                                  "release_text": song.data.get("release_text")})
    return {
        "songs": songs,
        "defaults": SnippetConfig().to_dict(),
        "logo": str(ui._logo()) if ui._logo() else None,
    }


@router.get("/api/video/snippet-source/{song_name}")
def stream_snippet_source(song_name: str, request: Request, format: str | None = None, video: str | None = None):
    video = _snippet_source(song_name, ui._format_id(format), video)
    if not video:
        raise HTTPException(status_code=404, detail="Rendered video not found")
    return ui.range_streaming_response(request, video)


@router.post("/api/snippet-frame")
def snippet_frame(payload: dict = Body(...)):
    """One frame of the snippet timeline (clip, transition or end card) as a JPEG."""
    video, cfg, _ = _snippet_request(payload)
    try:
        t = float(payload.get("time_sec", cfg.clip_duration + cfg.card_duration / 2))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="time_sec must be a number")
    try:
        with ui._FX_FRAME_SLOTS:
            frame = render_snippet_frame(video, t, cfg, ui._logo(), beats=_snippet_beats(payload, video, cfg))
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to encode frame")
    return Response(content=buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def _snippet_job(kind: str, song: str, video: Path, cfg: SnippetConfig, out: Path,
                 fmt: str = DEFAULT_FORMAT, finish=None, **render_kw):
    job = ui.Job(kind, song)
    with ui.jobs_lock:
        ui.jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Preparing snippet..."

        def progress(pct, msg):
            job.progress = pct
            job.message = msg

        try:
            render_snippet(
                video, out, cfg, logo_path=ui._logo(), on_progress=progress,
                cancel_check=lambda: job.cancel_requested, **render_kw,
            )
            note = ""
            if finish is not None:
                job.message = "Fading the song out and adding the intro..."
                note = finish(out, job)
            job.status = "completed"
            job.progress = 100.0
            job.message = ("Snippet ready." + note) if kind == "snippet" else "Transition preview ready."
            job.output_url = (
                f"/api/video/snippet/{quote(out.name)}?format={fmt}&song={quote(ui.song_or_404(song).id)}" if kind == "snippet"
                else f"/api/video/preview/{out.stem}"
            )
        except Exception as e:
            job.status = "cancelled" if job.cancel_requested else "failed"
            job.error = str(e)
            job.message = f"Error: {e}"

    ui.executor.submit(run)
    return {"job_id": job.id}


@router.post("/api/snippet")
def start_snippet(payload: dict = Body(...)):
    video, cfg, _ = _snippet_request(payload)
    song = payload["song_name"]
    owner, v, fmt = ui._vctx(song, payload.get("video"), payload.get("format"))
    label = song if not v or v.get("tag") == "main" else f"{song} - {v['tag']}"
    out = _snippets_dir(owner, fmt) / f"{label} - snippet {_fmt_stamp(cfg.start)}-{_fmt_stamp(cfg.end)}.mp4"
    # 4K masters are cut at 1080p: the transitions are per-frame numpy work and a promo clip
    # does not need more.
    extra = {"max_width": 1920} if fmt != DEFAULT_FORMAT else {}
    out.parent.mkdir(parents=True, exist_ok=True)
    beats = _snippet_beats(payload, video, cfg)
    # the ending (song sinks under the card, producer tag) is shared with the Edit exports: render with the beat
    # grid applied up front, then finish the sound at the snippet's real clip length
    synced = sync_to_beats(video, cfg, beats)
    if synced.end <= ui.get_duration(video):
        cfg = replace(synced, beat_sync=False)
    version = owner.video_version(v) if v else None

    def finish(path, job):
        note = routes_brand._finish_snippet(owner, path, cfg.clip_duration, version)
        if cfg.intro != "none":  # in front, after the ending is done; the teasers come from the clean export
            note += routes_brand._add_intro(owner, path, job, cfg.intro, cfg.intro_text,
                                            (video, cfg.start, cfg.end), version)
        return note

    if cfg.intro != "none":
        cfg = replace(cfg, fade_in=False)  # the intro hands straight over to the clip
    return _snippet_job("snippet", song, video, cfg, out, fmt=fmt, beats=beats, shared_fade=True, finish=finish, **extra)


@router.post("/api/snippet-preview")
def start_snippet_preview(payload: dict = Body(...)):
    """Fast, low-res render of just the ending (a little clip, the transition and the card), or with ``part`` =
    "intro" of just the start (the intro and the first seconds of the clip)."""
    video, cfg, _ = _snippet_request(payload)
    ui.prune_previews()
    # snap to the beat grid first: the window below must be measured on the final timeline
    beats = _snippet_beats(payload, video, cfg)
    cfg = replace(sync_to_beats(video, cfg, beats), beat_sync=False)
    if payload.get("part") == "intro":
        if cfg.intro == "none":
            raise HTTPException(status_code=422, detail="This snippet has no intro.")
        owner, v, _fmt = ui._vctx(payload["song_name"], payload.get("video"), payload.get("format"))
        version = owner.video_version(v) if v else None
        first = replace(cfg, fade_in=False, beat_sync=False)
        out = ui.previews_dir() / f"{uuid.uuid4().hex[:10]}.mp4"
        return _snippet_job(
            "snippet-preview", payload["song_name"], video, first, out,
            window=(0.0, min(3.0, cfg.clip_duration)), max_width=540, preset="veryfast", crf=24, beats=beats,
            finish=lambda path, job: routes_brand._add_intro(owner, path, job, cfg.intro, cfg.intro_text,
                                                             (video, cfg.start, cfg.end), version),
        )
    lead = min(cfg.clip_duration, cfg.transition_duration + 1.0)
    window = (cfg.clip_duration - lead, cfg.total_duration)
    out = ui.previews_dir() / f"{uuid.uuid4().hex[:10]}.mp4"
    return _snippet_job(
        "snippet-preview", payload["song_name"], video, cfg, out,
        window=window, max_width=540, preset="veryfast", crf=24,
        beats=beats,
    )


@router.get("/api/snippets")
def list_snippets(format: str | None = None, song: str | None = None, all: bool = False):
    fmt = ui._format_id(format)
    owners = [ui.song_or_404(song)] if song else ui.lib().songs()
    found = []
    for owner in owners:
        for f in (FORMATS if all else [fmt]):
            folder = _snippets_dir(owner, f)
            if folder.is_dir():
                found += [(owner, p, f) for p in folder.glob("*.mp4") if ".part" not in p.name]
    found.sort(key=lambda t: t[1].stat().st_mtime, reverse=True)
    return {"snippets": [
        {
            "name": p.name,
            "song": owner.name,
            "format": f,
            "url": f"/api/video/snippet/{quote(p.name)}?format={f}&song={quote(owner.id)}",
            "size_mb": round(p.stat().st_size / 1e6, 1),
        }
        for owner, p, f in found
    ]}


@router.get("/api/video/snippet/{name}")
def stream_snippet(name: str, request: Request, song: str, format: str | None = None):
    folder = _snippets_dir(ui.song_or_404(song), ui._format_id(format)).resolve()
    path = (folder / name).resolve()
    if path.parent != folder or path.suffix != ".mp4" or not path.is_file():
        raise HTTPException(status_code=404, detail="Snippet not found")
    return ui.range_streaming_response(request, path)
