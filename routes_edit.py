"""routes_edit: routes of the content_tools web studio (registered by lyrics_sync_ui)."""

import math
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

import cv2
from fastapi import APIRouter, Body, HTTPException, Request, Response

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audio_analysis
import editor
import library
import routes_brand
from lyrics_sync import (
    DEFAULT_FORMAT,
    FORMATS,
    estimate_offset,
    parse_safe_area,
)
from video_fx import (
    AestheticConfig,
    apply_fx_to_frame,
)

router = APIRouter()
ui = None  # the lyrics_sync_ui module, set by bind() (it may be running as __main__)


def bind(module) -> None:
    global ui
    ui = module


def _proxy_path(song: library.Song, src: Path) -> Path:
    return ui.data_dir() / "proxies" / f"{song.id} - {src.stem}.mp4"


def _edit_source(song: library.Song, value: str | None) -> Path:
    """A video of the song's footage/ folder named by the browser (path relative to the song)."""
    if not value:
        raise HTTPException(status_code=400, detail="path required")
    try:
        path = song.path(value)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
    footage = song.footage_dir.resolve()
    if (path is None or footage not in path.parents or path.suffix.lower() not in editor.VIDEO_EXTS
            or not path.is_file()):
        raise HTTPException(status_code=404, detail="Video not found in the song's footage.")
    return path


def _edit_playable(song: library.Song, src: Path) -> Path | None:
    """The file the browser can play: the video itself or its preview copy."""
    if src.suffix.lower() in editor.BROWSER_EXTS:
        return src
    proxy = _proxy_path(song, src)
    return proxy if proxy.is_file() else None


def _edit_candidates(song: library.Song) -> list[Path]:
    """Footage that can be edited: everything in footage/ except the Oto pieces and the song's own
    phone / YouTube versions."""
    skip = {c.resolve() for c in (ui._source_of_format(song, f) for f in FORMATS) if c}
    return [p for p in editor.list_recordings(song.footage_dir) if p.resolve() not in skip]


EDIT_KEYS = editor.EDIT_KEYS


def _edit_video(owner: library.Song, src: Path, create: bool = False) -> dict | None:
    """The ``edit`` video that works on this recording (made on first use when ``create``)."""
    rel = owner.rel(src)
    v = next((x for x in owner.videos() if x.get("kind") == "edit" and x.get("source") == rel), None)
    if v is None and create:
        v = owner.add_video("mobile", Path(rel).stem, rel, "edit", look={"captions": False, "safe_area": False}, edit={})
    return v


def _edit_view(v: dict | None) -> dict | None:
    """The flat settings dict the Edit tab and ``editor.normalise_settings`` speak, built from a video:
    its ``edit`` block plus the toggles of its look."""
    if not v:
        return None
    edit = v.get("edit") or {}
    look = ui.look_of(v, "mobile")
    aes = look.get("aesthetics") or {}
    view = {k: edit[k] for k in EDIT_KEYS if k in edit}
    view.update({
        "fx": bool(aes.get("enabled")) if look.get("aesthetics") else False,
        "captions": bool(look.get("captions")),
        "safe_area": bool(look.get("safe_area")),
        "look": {"source": "preset" if look.get("preset") else "studio", "preset": look.get("preset") or "",
                 "style": look.get("style"), "aesthetics": look.get("aesthetics")},
    })
    return view


def _merged_edit_settings(owner: library.Song, src: Path, given: dict | None) -> dict:
    """What the request says, over what the video has saved (so a request may carry only a few keys)."""
    given = given if isinstance(given, dict) else {}
    base = _edit_view(_edit_video(owner, src)) or {}
    look = {**(base.get("look") or {}), **{k: val for k, val in (given.get("look") or {}).items() if val is not None}}
    return {**base, **given, "look": look}


@router.get("/api/edit-sources")
def edit_sources(song: str | None = None):
    owner = ui.song_or_404(song)
    ffmpeg = ui.find_ffmpeg()
    sources = []
    for f in _edit_candidates(owner):
        try:
            info = editor.probe(f, ffmpeg)
        except RuntimeError:
            continue
        rel = owner.rel(f)
        clip = owner.clip_for_file(rel) or {}
        ev = _edit_video(owner, f)
        playable = _edit_playable(owner, f)
        sources.append({
            "name": f.name,
            "path": rel,
            **info,
            "label": clip.get("label"),
            "video": ev["id"] if ev else None,
            "tag": ev["tag"] if ev else library.slug_tag(Path(rel).stem),
            "output_name": f"{owner.name} - {ev['tag'] if ev else library.slug_tag(Path(rel).stem)}",
            "size_mb": round(f.stat().st_size / 1e6, 1),
            "playable": playable is not None,
            "url": f"/api/edit-video?song={quote(owner.id)}&path={quote(rel)}" if playable else None,
            "settings": _edit_view(ev),
            "song_position": (ev or {}).get("edit", {}).get("song_position") if ev and ev.get("edit") else None,
        })
    return {
        "song": owner.id,
        "folder": ui._rel(owner.footage_dir),
        "inbox": ui._rel(ui.lib().inbox_dir),
        "sources": sources,
        "master": owner.master.name if owner.master else None,
        "versions": [owner.version_summary(x) for x in owner.versions() if owner.version_file(x)],
        "lyrics_ready": bool(owner.timings),
        "edit_defaults": owner.data.get("edit_defaults") or {},
        "edit_schema": editor.EDIT_DEFAULTS,
        "mobile_offset": ui._offset_of(owner, DEFAULT_FORMAT, owner.data.get("timings_ref")),
        "output": ui._rel(owner.edits_dir),
        "out": {"width": editor.OUT_W, "height": editor.OUT_H, "fps": editor.OUT_FPS},
    }


@router.get("/api/edit-beats")
def edit_beats(song: str, path: str):
    """The beat grid of a recording (steady grid when the tempo is steady), cached on disk."""
    owner = ui.song_or_404(song)
    src = _edit_source(owner, path)
    try:
        # a tempo the user corrected by hand wins over what the recording's sound suggests
        a = owner.analysis or {}
        hint = a["bpm"] if (a.get("override") or {}).get("bpm") else None
        return audio_analysis.beat_grid(src, ui.data_dir() / "beats", hint)
    except Exception as e:  # no audio track, ffmpeg or librosa trouble
        raise HTTPException(status_code=422, detail=f"Could not find the beat: {e}")


@router.get("/api/edit-video")
def stream_edit_video(song: str, path: str, request: Request):
    owner = ui.song_or_404(song)
    src = _edit_source(owner, path)
    playable = _edit_playable(owner, src)
    if playable is None:
        raise HTTPException(status_code=404, detail="No preview copy yet (prepare it first).")
    return ui.range_streaming_response(request, playable)


@router.post("/api/edit-proxy")
def start_edit_proxy(payload: dict = Body(...)):
    owner = ui.song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    job = ui.Job("edit-proxy", src.stem)
    with ui.jobs_lock:
        ui.jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Preparing a preview copy..."
        try:
            editor.browser_copy(src, _proxy_path(owner, src), cancel_check=lambda: job.cancel_requested)
            job.status = "completed"
            job.progress = 100.0
            job.message = "Preview copy ready."
        except editor.EditCancelled:
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            job.status = "failed"
            job.error = str(e)
            job.message = f"Error: {e}"

    ui.executor.submit(run)
    return {"job_id": job.id}


def _edit_position(owner: library.Song, src: Path, start: float, reference: Path | None = None) -> dict | None:
    """Where the recording's in point sits in the song's master (cached on the clip while the in
    point and the master stay the same). ``None`` when the song has no master. ``reference`` = a song
    version to search instead (a recording already at that tempo): the position is then in version time."""
    master = reference or owner.master
    if master is None:
        return None
    ev = _edit_video(owner, src)
    cached = ((ev or {}).get("edit") or {}).get("song_position")
    if (isinstance(cached, dict) and cached.get("master") == master.name
            and abs(float(cached.get("at", -1)) - start) < 0.01):
        return cached
    found = editor.find_in_master(master, src, clip_start=start)
    entry = {"at": round(start, 3), "position": round(found["position"], 3),
             "confidence": round(found["confidence"], 3), "master": master.name}
    ev = _edit_video(owner, src, create=True)
    ev.setdefault("edit", {})["song_position"] = entry
    owner.save()
    return entry


def _master_lag(owner: library.Song, source: Path | None = None) -> float:
    """How much later the master plays the song than a video of it (default: the phone video the lyrics
    were timed on): the master's time = the video's time + this. Measured once, cached in song.json."""
    master = owner.master
    mobile = ui._source_of_format(owner, "mobile")
    source = source or mobile
    if master is None or source is None:
        return 0.0
    key = [master.name, source.name, master.stat().st_size, source.stat().st_size]
    if mobile is not None and source == mobile:
        slot = owner.data.setdefault("formats", {}).setdefault("mobile", {})
        name = "master_lag"
    else:
        slot, name = owner.data.setdefault("master_lags", {}), owner.rel(source)
    cached = slot.get(name)
    if isinstance(cached, dict) and cached.get("key") == key:
        return float(cached.get("value", 0.0))
    try:
        found = estimate_offset(source, master)
    except RuntimeError:
        return 0.0
    value = found["offset"] if found["confidence"] >= 0.15 and abs(found["offset"]) <= ui.MAX_TIME_OFFSET else 0.0
    slot[name] = {"key": key, "value": value}
    owner.save()
    return value


def _version_lag(owner: library.Song, source: Path, ver: dict) -> float:
    """How much later the song version plays the song than a video that is already at that tempo: the
    version's time = the video's time + this. Measured once per video and version, cached in song.json."""
    version = ver["file"]
    key = [version.name, source.name, version.stat().st_size, source.stat().st_size]
    slot, name = owner.data.setdefault("master_lags", {}), f"{owner.rel(source)}@{ver['id']}"
    cached = slot.get(name)
    if isinstance(cached, dict) and cached.get("key") == key:
        return float(cached.get("value", 0.0))
    try:
        found = estimate_offset(source, version)
    except RuntimeError:
        return 0.0
    value = found["offset"] if found["confidence"] >= 0.15 and abs(found["offset"]) <= ui.MAX_TIME_OFFSET else 0.0
    slot[name] = {"key": key, "value": value}
    owner.save()
    return value


def _edit_prepare(owner: library.Song, src: Path, info: dict, s: dict, scratch: Path, *,
                  start: float | None = None, length: float | None = None) -> dict:
    """Everything an export or a preview needs besides the picture maths: the song position (for the
    master's sound and the lyrics), the lyric subtitle file, the safe area and the effect config.
    ``start``/``length`` describe a window inside the selected range (previews)."""
    start = s["start"] if start is None else start
    length = (s["end"] - s["start"]) if length is None else length
    plan = {"entry": None, "master_position": None, "ass": None, "safe_area": None, "fx": None, "note": "",
            "lyric_offset": None, "version": None, "ratio": 1.0, "warp": None, "baked": False}
    if s.get("version"):
        ver = owner.version_info(s["version"])
        if ver is None:
            raise HTTPException(status_code=400, detail="That song version can't be used (its file or the song's tempo is missing).")
        if owner.master is None:
            raise HTTPException(status_code=400, detail="A song version needs the original master to be placed against.")
        plan["version"], plan["ratio"] = ver, ver["ratio"]
        plan["baked"] = bool(s.get("version_baked"))
    if s["captions"] and owner.master is None:
        raise HTTPException(status_code=400, detail="Lyrics need the song's master audio (add it in the Songs tab).")
    if s["captions"] and owner.timings is None:
        raise HTTPException(status_code=400, detail="This song has no lyric timings yet (run Re-align in the Studio).")
    if s["captions"] or s["audio"] == "master" or plan["version"]:
        entry = _edit_position(owner, src, s["start"], plan["version"]["file"] if plan["baked"] else None)
        plan["entry"] = entry
        if entry and entry["confidence"] >= editor.MIN_CONFIDENCE:
            plan["master_position"] = entry["position"] + (start - s["start"])
            if plan["baked"]:  # found in the version's own time: the lyrics and the tag work in master time
                plan["version_position"] = plan["master_position"]
                plan["master_position"] = plan["version_position"] * plan["ratio"]
            plan["note"] = f" Master matched at {entry['position']:.2f} s ({entry['confidence']:.0%})."
        elif plan["version"]:
            raise HTTPException(
                status_code=422,
                detail=f"No clear match with the master ({(entry or {}).get('confidence', 0):.0%}), so the song "
                       "version can't be placed under this recording. Try an in point where the song is audible.",
            )
        elif s["captions"]:
            raise HTTPException(
                status_code=422,
                detail=f"No clear match with the master ({(entry or {}).get('confidence', 0):.0%}), so the "
                       "lyrics can't be placed. Try an in point where the song is audible.",
            )
        elif entry:
            plan["note"] = (f" The master did not match ({entry['confidence']:.0%}), so the recording's"
                            " own sound was used.")
    if s["safe_area"]:
        plan["safe_area"] = parse_safe_area(True, DEFAULT_FORMAT)
    if s["captions"]:
        offset = ui._offset_of(owner, DEFAULT_FORMAT) + _master_lag(owner) - plan["master_position"] + s["lyrics_nudge"]
        text = editor.lyrics_ass(owner.timings, s["look"]["style"], length / _picture_ratio(plan), time_offset=offset,
                                 safe_area=plan["safe_area"], ref=FORMATS[DEFAULT_FORMAT]["ref"], ratio=plan["ratio"])
        plan["lyric_offset"] = offset
        plan["ass"] = scratch / "lyrics.ass"
        plan["ass"].write_text(text, encoding="utf-8")
    if s["fx"]:
        plan["fx"] = AestheticConfig.from_dict(s["look"]["aesthetics"] or {})
    if plan["version"]:  # the version's own time of the clip's first frame: master time / ratio
        # a recording that is already at the version's tempo keeps its speed (ratio 1): only the sound is swapped
        plan["warp"] = {"ratio": _picture_ratio(plan), "audio": plan["version"]["file"],
                        "start": plan["master_position"] / plan["ratio"]}
    return plan


def _picture_ratio(plan: dict) -> float:
    """How much the picture is sped up: the version's ratio, or 1 when the recording is already at that tempo."""
    return 1.0 if plan.get("baked") else plan["ratio"]


@router.post("/api/edit-frame")
def edit_frame(payload: dict = Body(...)):
    """The frame at time ``t`` as the export draws it: crop or fit, safe area, lyrics and (with
    ``fx``) the Lo-Fi effects. ``crop: false`` gives the full source frame."""
    owner = ui.song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    plan_offset, plan_ratio, plan_pratio = None, 1.0, 1.0
    try:
        info = editor.probe(src)
        s = editor.normalise_settings(_merged_edit_settings(owner, src, payload), info)
        geo = editor.picture_geometry(s, info)
        try:
            t = float(payload.get("t", 0))
        except (TypeError, ValueError):
            t = 0.0
        t = max(0.0, min(t if math.isfinite(t) else 0.0, max(0.0, info["duration"] - 0.05)))
        if not payload.get("crop", True):
            jpeg = editor.frame_jpeg(src, t, None)
        else:
            with tempfile.TemporaryDirectory(prefix="edit_frame_") as tmp:
                plan = _edit_prepare(owner, src, info, s, Path(tmp))
                plan_offset, plan_ratio = plan["lyric_offset"], plan["ratio"]
                plan_pratio = _picture_ratio(plan)
                jpeg = editor.frame_image(src, t, s, info, ass_file=plan["ass"], safe_area=plan["safe_area"],
                                          local_t=max(0.0, t - s["start"]) / _picture_ratio(plan))
            if plan["fx"] is not None:
                import numpy as np

                img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
                img = apply_fx_to_frame(img, src, t, plan["fx"], total=info["duration"], src_fps=info["fps"])
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
                if not ok:
                    raise RuntimeError("Could not encode the preview frame")
                jpeg = buf.tobytes()
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    headers = {
        "Cache-Control": "no-store",
        "X-Crop": ",".join(map(str, geo["rect"])),
        "X-Upscale": f"{geo['upscale']:.2f}",
    }
    if plan_offset is not None:
        state = editor.lyric_state(owner.timings, plan_offset, max(0.0, t - s["start"]) / plan_pratio, plan_ratio)
        headers["X-Lyrics"] = "on" if state["active"] else "none"
        if state["next"] is not None:
            headers["X-Lyrics-Next"] = f"{state['next']:.2f}"
    return Response(content=jpeg, media_type="image/jpeg", headers=headers)


@router.post("/api/edit-match")
def edit_match(payload: dict = Body(...)):
    """Find where the recording's sound sits inside the song's master (whole master searched)."""
    owner = ui.song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    master = owner.master
    if master is None:
        raise HTTPException(status_code=400, detail="This song has no master audio yet.")
    try:
        at = float(payload.get("at", 0) or 0)
    except (TypeError, ValueError):
        at = 0.0
    try:
        found = editor.find_in_master(master, src, clip_start=max(0.0, at))
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    found["reliable"] = found["confidence"] >= editor.MIN_CONFIDENCE
    return found


@router.put("/api/edit-settings")
def put_edit_settings(payload: dict = Body(...)):
    owner = ui.song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    settings = payload.get("settings")
    if not isinstance(settings, dict):
        raise HTTPException(status_code=400, detail="settings required")
    ev = _edit_video(owner, src, create=True)
    ev["edit"] = {**{k: v for k, v in (ev.get("edit") or {}).items() if k not in EDIT_KEYS},
                  **{k: settings[k] for k in EDIT_KEYS if k in settings}}
    # the toggles (and a chosen preset / look, when the request carries one) go to the video's look
    look = ui.look_of(ev, "mobile")
    saved = dict(ev.get("look") or {})
    given = settings.get("look") if isinstance(settings.get("look"), dict) else {}
    if isinstance(given.get("style"), dict):
        saved["style"] = ui._clean_look({"style": given["style"]}, "mobile").get("style")
    if isinstance(given.get("aesthetics"), dict):
        saved["aesthetics"] = ui._clean_look({"aesthetics": given["aesthetics"]}, "mobile")["aesthetics"]
    if "preset" in given:
        saved["preset"] = given.get("preset") or None
    if "captions" in settings:
        saved["captions"] = bool(settings["captions"])
    if "safe_area" in settings:
        saved["safe_area"] = bool(settings["safe_area"])
    if "fx" in settings:
        aes = dict(saved.get("aesthetics") or look.get("aesthetics") or AestheticConfig().to_dict())
        aes["enabled"] = bool(settings["fx"])
        saved["aesthetics"] = aes
    ev["look"] = saved
    try:
        info = editor.probe(src)
        region = editor.normalise_region(settings.get("region"), info["width"], info["height"])
        regions = owner.data.setdefault("edit_defaults", {}).setdefault("regions", {})
        size = f"{info['width']}x{info['height']}"
        if region == editor.normalise_region(None, info["width"], info["height"]):
            regions.pop(size, None)
        else:
            regions[size] = list(region)
    except RuntimeError:
        pass
    owner.save()
    return {"ok": True, "video": ev["id"]}


def _tail_source(owner: library.Song, src: Path, s: dict, run_s: dict, plan: dict, result: dict) -> tuple[Path, float] | None:
    """Where the sound of the clip carries on after its last frame (for the song's fade-out under the end card):
    the version, the master or the recording itself, at the time the clip's sound ends."""
    if s["audio"] == "mute":
        return None
    if plan["warp"]:
        return plan["warp"]["audio"], float(plan["warp"]["start"]) + float(result["seconds"])
    if s["audio"] == "master" and owner.master is not None and plan["master_position"] is not None:
        return owner.master, float(plan["master_position"]) + (run_s["end"] - run_s["start"])
    return src, float(run_s["end"])


def _edit_job(owner: library.Song, src: Path, info: dict, s: dict, job, scratch: Path, output: Path, *,
              start: float | None = None, length: float | None = None, preview: bool = False,
              brand_plan: dict | None = None):
    """Shared by the export and the preview: prepare, run ``editor.export`` into ``scratch`` and move it
    to ``output``. Returns ``(result, note)``."""
    work = Path(tempfile.mkdtemp(prefix="edit_job_"))
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        if s["captions"] or s["audio"] in ("master", "version"):
            job.message = "Finding the song in the master..."
        plan = _edit_prepare(owner, src, info, s, work, start=start, length=length)
        if job.cancel_requested:
            raise editor.EditCancelled()

        def progress(fraction, message="Exporting..."):
            job.progress = round(fraction * 100, 1)
            job.message = f"{message} {job.progress:.0f}%"

        run_s = {**s, "start": s["start"] if start is None else start}
        if brand_plan and routes_brand._brand_state()["settings"]["blend_seconds"] > 0:
            # a logo card blends into / out of the clip, which replaces the clip's own fade on that side
            if brand_plan["intro"]:
                run_s["fade_in"] = 0.0
            if brand_plan["outro"]:
                run_s["fade_out"] = 0.0
        run_s["end"] = run_s["start"] + (length if length is not None else s["end"] - s["start"])
        result = editor.export(
            src, scratch, run_s, info,
            master=owner.master if s["audio"] == "master" else None, master_position=plan["master_position"],
            warp=plan["warp"],
            on_progress=progress, cancel_check=lambda: job.cancel_requested,
            ass_file=plan["ass"], safe_area=plan["safe_area"], fx_config=plan["fx"],
            out_w=540 if preview else editor.OUT_W, out_h=960 if preview else editor.OUT_H, fast=preview,
        )
        note = plan["note"] + (f" Song version {plan['version']['label']} (x{plan['ratio']:.3f}"
                                  + (", recording already at that tempo" if plan["baked"] else "") + ")." if plan["version"] else "")
        if brand_plan:  # a preview only gets here with a plan when it was asked to show the intro
            note += routes_brand._apply_brand(owner, scratch, result, brand_plan, work, job, plan["version"],
                                              tail_src=_tail_source(owner, src, s, run_s, plan, result))
        os.replace(scratch, output)
        return result, note
    finally:
        scratch.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)


@router.post("/api/edit-export")
def start_edit_export(payload: dict = Body(...)):
    owner = ui.song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    try:
        info = editor.probe(src)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    raw = _merged_edit_settings(owner, src, payload.get("settings"))
    s = editor.normalise_settings(raw, info)
    brand_plan = routes_brand._brand_plan(owner, raw)
    if s["audio"] == "master" and owner.master is None:
        raise HTTPException(status_code=400, detail="This song has no master audio. Use the recording's sound.")
    if s["captions"] and owner.master is None:
        raise HTTPException(status_code=400, detail="Lyrics need the song's master audio (add it in the Songs tab).")
    ev = _edit_video(owner, src, create=True)
    owner.save()
    default_name = owner.edit_output(ev).stem
    name = re.sub(r"[^\w .()-]+", "_", (payload.get("name") or default_name).strip()) or "edit"
    output = owner.edits_dir / f"{name}.mp4"
    job = ui.Job("edit", src.stem)
    with ui.jobs_lock:
        ui.jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Starting..."
        scratch = output.with_name(f"{output.stem}.part.mp4")
        try:
            result, note = _edit_job(owner, src, info, s, job, scratch, output, brand_plan=brand_plan)
            job.progress = 100.0
            extras = ", ".join(x for x, on in (("Lo-Fi effects", result["fx"]), ("lyrics", result["captions"])) if on)
            job.message = (
                f"Done: {result['seconds']:.1f} s, {result['width']}x{result['height']} @ "
                f"{result['fps']} fps, sound from {result['audio']}." + (f" With {extras}." if extras else "") + note
            )
            if result["upscale"] > 1.5:
                job.message += f" Warning: the picture is enlarged {result['upscale']:.1f}x, it may look soft."
            job.output_url = f"/api/edit-output?song={quote(owner.id)}&name={quote(output.name)}"
            job.result = {**result, "output": ui._rel(output)}
            job.status = "completed"  # last: whoever sees it may read the result
        except editor.EditCancelled:
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            job.status = "failed"
            job.error = ui._http_detail(e)
            job.message = f"Error: {job.error}"

    ui.executor.submit(run)
    return {"job_id": job.id, "output": ui._rel(output)}


@router.post("/api/edit-preview")
def start_edit_preview(payload: dict = Body(...)):
    """A short low-resolution run of the whole pipeline (lyrics, effects) starting at ``at``."""
    owner = ui.song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    try:
        info = editor.probe(src)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    raw = _merged_edit_settings(owner, src, payload.get("settings"))
    s = editor.normalise_settings(raw, info)
    brand_plan = None
    if payload.get("intro"):  # "Preview intro": the start of the clip with its intro in front
        brand_plan = routes_brand._brand_plan(owner, raw)
        if not brand_plan or not brand_plan["intro"]:
            raise HTTPException(status_code=422, detail="This clip has no intro.")
        brand_plan["outro"] = False
    try:
        at = float(payload.get("at", s["start"]))
    except (TypeError, ValueError):
        at = s["start"]
    at = editor.clamp(at if math.isfinite(at) else s["start"], s["start"], max(s["start"], s["end"] - 0.5))
    length = round(min(float(payload.get("seconds") or 5.0), s["end"] - at, 15.0), 3)
    ui.prune_previews()
    job = ui.Job("edit-preview", src.stem)
    with ui.jobs_lock:
        ui.jobs[job.id] = job
    output = ui.previews_dir() / f"{job.id}.mp4"

    def run():
        job.status = "running"
        job.message = "Starting..."
        try:
            _edit_job(owner, src, info, s, job, ui.previews_dir() / f"{job.id}.part.mp4", output,
                      start=s["start"] if brand_plan else at, length=length, preview=True, brand_plan=brand_plan)
            job.status = "completed"
            job.progress = 100.0
            job.message = "Preview ready."
            job.output_url = f"/api/video/preview/{job.id}"
        except editor.EditCancelled:
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            job.status = "failed"
            job.error = ui._http_detail(e)
            job.message = f"Error: {job.error}"

    ui.executor.submit(run)
    return {"job_id": job.id}


@router.get("/api/edit-output")
def stream_edit_output(song: str, name: str, request: Request):
    target = ui.song_or_404(song).edits_dir / Path(name).name
    if target.suffix.lower() != ".mp4" or not target.is_file() or ".part." in target.name:
        raise HTTPException(status_code=404, detail="Export not found")
    return ui.range_streaming_response(request, target)


def _lyric_clip_offset(owner: library.Song, src: Path, s: dict) -> dict:
    """What the stage needs to lay the song's lyrics on an edit video's framed copy: the offset (lyric
    times + offset = clip time) from the master match, or why that isn't possible."""
    if owner.master is None:
        return {"offset": None, "note": "The song has no master audio, so the lyrics can't be placed on this clip."}
    if owner.timings is None:
        return {"offset": None, "note": "The song has no lyric timings yet."}
    try:
        entry = _edit_position(owner, src, s["start"])
    except RuntimeError as e:
        return {"offset": None, "note": str(e)}
    if not entry or entry["confidence"] < editor.MIN_CONFIDENCE:
        return {"offset": None, "note": "No clear match with the master at the in point, so the lyrics can't be placed."}
    offset = (ui._offset_of(owner, DEFAULT_FORMAT, owner.data.get("timings_ref")) + _master_lag(owner)
              - entry["position"] + s["lyrics_nudge"])
    return {"offset": round(offset, 3), "note": ""}


@router.post("/api/video-prepare")
def prepare_video(payload: dict = Body(...)):
    """Make an edit video playable on the Studio / Look stage: its framed copy (a job, cached by the
    crop settings) and the lyric offset for clip time. Lyric videos are ready as they are."""
    song, v, _ = ui._vctx(payload.get("song"), payload.get("video"))
    if v is None:
        raise HTTPException(status_code=404, detail="No such video.")
    if v.get("kind") != "edit":
        return {"ready": song.video_source(v) is not None, "kind": "lyric", "key": None, "offset": None}
    src = song.video_source(v)
    if src is None:
        raise HTTPException(status_code=404, detail="The recording of this edit video is missing.")
    info = editor.probe(src)
    s = editor.normalise_settings(_merged_edit_settings(song, src, None), info)
    out = ui._framed_path(song, v)
    lyric = _lyric_clip_offset(song, src, s)
    base = {"kind": "edit", "key": out.stem, "offset": lyric["offset"], "offset_note": lyric["note"],
            "length": round(s["end"] - s["start"], 2)}
    if out.is_file():
        return {**base, "ready": True}
    job = ui.Job("video-prepare", v["id"])
    job.prepare_out = str(out)
    with ui.jobs_lock:
        # the page asks again on every tab / video / settings change: join the copy already being made, because two
        # jobs writing the same scratch file corrupt each other ("Unable to re-open ... for shifting data")
        for other in ui.jobs.values():
            if (other.type == "video-prepare" and getattr(other, "prepare_out", None) == job.prepare_out
                    and other.status in ("queued", "running")):
                return {**base, "ready": False, "job_id": other.id}
        ui.jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Framing the clip for the stage..."
        scratch = out.with_name(f"{out.stem}.{job.id}.part.mp4")
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            for old in out.parent.glob(f"{v['id']}-*.mp4"):  # a changed crop leaves old copies behind
                if ".part." not in old.name:
                    old.unlink(missing_ok=True)
            plain = {**s, "captions": False, "fx": False, "safe_area": False, "audio": "recording", "fps": 30,
                     "fade_in": 0.0, "fade_out": 0.0}

            def progress(fraction, message="Framing"):
                job.progress = round(fraction * 100, 1)
                job.message = f"{message} {job.progress:.0f}%"

            editor.export(src, scratch, plain, info, on_progress=progress, cancel_check=lambda: job.cancel_requested,
                          fast=True)
            os.replace(scratch, out)
            job.status = "completed"
            job.progress = 100.0
            job.message = "Ready."
        except editor.EditCancelled:
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            job.status = "failed"
            job.error = ui._http_detail(e)
            job.message = f"Error: {job.error}"
        finally:
            scratch.unlink(missing_ok=True)

    ui.executor.submit(run)
    return {**base, "ready": False, "job_id": job.id}
