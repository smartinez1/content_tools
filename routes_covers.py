"""routes_covers: the Covers tab (still images with the Lo-Fi effects), registered by lyrics_sync_ui."""

import json
import os
import re
import sys
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request, Response

sys.path.insert(0, str(Path(__file__).resolve().parent))

import covers

router = APIRouter()
ui = None  # the lyrics_sync_ui module, set by bind()

# folders searched for pictures to use (relative to the project), and where uploads and exports go
SOURCE_DIRS = ("other_pics", "pics", "gemini_gens", "inbox")
UPLOAD_DIR = "other_pics"
FALLBACK_EXPORT_DIR = "other_pics"

_CACHE: dict[tuple, object] = {}  # (path, mtime, size) -> loaded picture (the last two only)


def bind(module) -> None:
    global ui
    ui = module


def _root() -> Path:
    return Path(ui.PROJECT_ROOT).resolve()


def _is_image(path: Path) -> bool:
    return path.suffix.lower() in covers.IMAGE_SUFFIXES and not path.name.startswith(".") and ".part." not in path.name


def _source(value: str | None) -> Path:
    """A picture the browser named: a path inside the project, an image file that exists."""
    if not value:
        raise HTTPException(status_code=400, detail="Pick or drop a picture first.")
    root = _root()
    candidate = Path(value).expanduser()
    candidate = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if root not in candidate.parents:
        raise HTTPException(status_code=400, detail="The picture must be inside the project folder.")
    if not candidate.is_file() or not _is_image(candidate):
        raise HTTPException(status_code=404, detail=f"{candidate.name} is not a picture in the project.")
    return candidate


def _loaded(path: Path, background):
    key = (str(path), path.stat().st_mtime_ns, path.stat().st_size, background)
    if key not in _CACHE:
        while len(_CACHE) >= 3:
            _CACHE.pop(next(iter(_CACHE)))
        try:
            _CACHE[key] = covers.load_image(path, background)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _CACHE[key]


def _rel(path: Path) -> str:
    return str(path.resolve().relative_to(_root()))


def _export_dir(song_id: str | None) -> Path:
    if song_id:
        return ui.song_or_404(song_id).folder / "exports" / "covers"
    return _root() / FALLBACK_EXPORT_DIR


def _default_logo() -> Path | None:
    logo = getattr(ui, "LOGO_FILE", None)
    return Path(logo) if logo and Path(logo).is_file() else None


def _logo_for(settings: dict):
    """The loaded logo when the settings turn it on: the chosen picture, else the project's end-card logo."""
    if not settings["logo_on"]:
        return None
    if settings["logo_path"]:
        path = _source(settings["logo_path"])
    else:
        path = _default_logo()
        if path is None:
            raise HTTPException(status_code=404, detail="The project has no logo: pick a picture to use as the logo.")
    return _loaded(path, (0, 0, 0))


@router.get("/api/covers/schema")
def covers_schema():
    default = _default_logo()
    return {**covers.schema(), "default_logo": _rel(default) if default and _root() in default.resolve().parents else None}


@router.get("/api/covers/sources")
def covers_sources():
    """Pictures to start from: the project's picture folders, and the covers already exported for each song."""
    root = _root()
    folders = [root / d for d in SOURCE_DIRS]
    songs = root / "songs"
    if songs.is_dir():
        folders += [p / "exports" / "covers" for p in sorted(songs.iterdir()) if p.is_dir()]
    found = []
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if path.is_file() and _is_image(path):
                found.append({"path": _rel(path), "name": path.name, "folder": _rel(folder),
                              "mtime": path.stat().st_mtime, "size_mb": round(path.stat().st_size / 1e6, 1)})
    return {"images": found}


@router.get("/api/covers/image")
def covers_image(path: str, thumb: int = 0):
    """The picture itself, or a small JPEG of it for the list."""
    src = _source(path)
    if not thumb:
        return Response(src.read_bytes(), media_type="image/png" if src.suffix.lower() == ".png" else "image/jpeg")
    import cv2

    img = _loaded(src, (0, 0, 0))
    h, w = img.shape[:2]
    k = min(1.0, max(64, min(thumb, 800)) / max(h, w))
    small = cv2.resize(img, (max(2, round(w * k)), max(2, round(h * k))), interpolation=cv2.INTER_AREA)
    return Response(covers.encode(small, "jpg", 80), media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=300"})


@router.put("/api/covers/upload")
async def covers_upload(request: Request, filename: str):
    """Stream a dropped picture into ``other_pics/`` (never over an existing file: a number is added instead)."""
    name = Path(filename).name
    if not name or name.startswith(".") or ".part." in name or Path(name).suffix.lower() not in covers.IMAGE_SUFFIXES:
        raise HTTPException(status_code=400, detail="Drop a picture (jpg, png, webp, bmp or tiff).")
    folder = _root() / UPLOAD_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stem, suffix = Path(name).stem, Path(name).suffix
    target, n = folder / name, 1
    while target.exists():
        n += 1
        target = folder / f"{stem} {n}{suffix}"
    scratch = target.with_name(f"{target.stem}.part{target.suffix}")
    size = 0
    try:
        with scratch.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
                size += len(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="The upload was empty.")
        os.replace(scratch, target)
    finally:
        scratch.unlink(missing_ok=True)
    return {"path": _rel(target), "name": target.name, "size_mb": round(size / 1e6, 1)}


@router.post("/api/covers/preview")
def covers_preview(payload: dict = Body(...)):
    """The cover at preview size as a JPEG (what the Covers tab shows while the sliders move)."""
    src = _source(payload.get("path"))
    settings = covers.normalise(payload.get("settings"))
    image = _loaded(src, covers._hex_bgr(settings["bg"], "#000000"))
    size = int(min(max(int(payload.get("size") or covers.PREVIEW_SIZE), 256), 1600))
    frame = covers.render_cover(image, settings, size, _logo_for(settings))
    return Response(covers.encode(frame, "jpg", 88), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/api/covers/export")
def covers_export(payload: dict = Body(...)):
    """Render the cover at full size and save it (``format``: png, jpg, webp, tiff, bmp or pdf; ``quality`` 1-100 for jpg
    and webp) beside the song's exports, with its settings next to it so it can be re-opened and tweaked."""
    src = _source(payload.get("path"))
    settings = covers.normalise(payload.get("settings"))
    kind = str(payload.get("format"))
    kind = kind if kind in covers.EXPORT_FORMATS else "png"
    try:
        quality = max(1, min(100, int(payload.get("quality") or 95)))
    except (TypeError, ValueError):
        quality = 95
    base = re.sub(r'[\\/:*?"<>|]+', "", str(payload.get("name") or "").strip()) or f"{src.stem} - cover"
    folder = _export_dir(payload.get("song"))
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{base}.{covers.EXPORT_FORMATS[kind]['ext']}"
    if out.exists():
        ui._trash(out)
    image = _loaded(src, covers._hex_bgr(settings["bg"], "#000000"))
    frame = covers.render_cover(image, settings, settings["size"], _logo_for(settings))
    scratch = out.with_name(f"{out.stem}.part{out.suffix}")
    try:
        scratch.write_bytes(covers.encode(frame, kind, quality))
        os.replace(scratch, out)
    finally:
        scratch.unlink(missing_ok=True)
    sidecar = out.with_suffix(".cover.json")
    sidecar.write_text(json.dumps({"source": _rel(src), "settings": settings}, indent=2), encoding="utf-8")
    return {"path": _rel(out), "name": out.name, "size": settings["size"], "folder": _rel(folder), "format": kind,
            "size_mb": round(out.stat().st_size / 1e6, 2)}


@router.get("/api/covers/settings")
def covers_settings(path: str):
    """The settings saved beside an exported cover (so a cover can be opened again), or nothing."""
    src = _source(path)
    side = src.with_suffix(".cover.json")
    if not side.is_file():
        return {"settings": None}
    try:
        data = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"settings": None}
    return {"settings": covers.normalise(data.get("settings")), "source": data.get("source")}
