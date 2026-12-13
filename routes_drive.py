"""routes_drive: Google Drive sync of the project's media (registered by lyrics_sync_ui). Wraps drive_sync (rclone)."""

import re
import sys
import threading
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent))

import drive_sync
import library

router = APIRouter()
ui = None  # the lyrics_sync_ui module, set by bind() (it may be running as __main__)
_start_lock = threading.Lock()


def bind(module) -> None:
    global ui
    ui = module


def _busy() -> bool:
    with ui.jobs_lock:
        return any(j.type == "drive" and j.status in ("queued", "running") for j in ui.jobs.values())


@router.get("/api/drive")
def drive_state():
    remote = drive_sync.default_remote()
    return {"rclone": bool(drive_sync.find_rclone()), "signed_in": drive_sync.signed_in(remote), "remote": remote,
            "root": str(ui.lib().root), "install": drive_sync.INSTALL_HINTS.get(drive_sync.platform.system(), ""),
            "busy": _busy()}


def _start(run) -> dict:
    """Register a drive job and run ``run(job)`` on the executor; only one runs at a time."""
    with _start_lock:
        if _busy():
            raise HTTPException(status_code=409, detail="A Drive job is already running.")
        job = ui.Job("drive", "")
        with ui.jobs_lock:
            ui.jobs[job.id] = job

    def go():
        job.status = "running"
        try:
            run(job)
            if job.status == "running":
                job.status = "cancelled" if job.cancel_requested else "completed"
        except Exception as e:
            job.status = "failed"
            job.error = str(e)
            job.message = f"Error: {e}"

    threading.Thread(target=go, daemon=True).start()  # not the render pool: a push can run for hours
    return {"job_id": job.id}


def _stream(job, args, message_for) -> int:
    def on_line(line):
        pct = drive_sync.stats_percent(line)
        if pct is not None:
            job.progress = pct
        msg = message_for(line)
        if msg:
            job.message = msg
    return drive_sync.run_streaming(args, on_line, lambda: job.cancel_requested)


@router.post("/api/drive/signin")
def drive_signin():
    if not drive_sync.find_rclone():
        raise HTTPException(status_code=400, detail=f"rclone is not installed. Install it with: {drive_sync.INSTALL_HINTS.get(drive_sync.platform.system(), 'see rclone.org/install')}")
    name = drive_sync.default_remote().split(":", 1)[0]

    def run(job):
        job.message = "Waiting for you to sign in to Google in the browser..."
        rc = _stream(job, ["rclone", "config", "create", name, "drive", "scope=drive"],
                     lambda ln: f"Open this link if the browser did not: {ln.strip()}" if "http" in ln else None)
        if job.cancel_requested:
            return
        if rc:
            raise RuntimeError("Sign-in did not finish.")
        job.progress, job.message = 100.0, "Signed in to Google Drive."
    return _start(run)


@router.post("/api/drive/{action}")
def drive_run(action: str, payload: dict = Body(default={})):
    if action not in ("status", "push", "pull"):
        raise HTTPException(status_code=404, detail="Unknown action")
    if not drive_sync.find_rclone():
        raise HTTPException(status_code=400, detail="rclone is not installed.")
    remote = drive_sync.default_remote()
    if not drive_sync.signed_in(remote):
        raise HTTPException(status_code=400, detail="Sign in to Google Drive first.")
    root = ui.lib().root
    dry = bool(payload.get("dry_run"))

    def run(job):
        ui.lib().ensure_layout()
        if action == "status":
            job.message = "Comparing with Drive (this can take a minute)..."
            out = {}
            for a in ("push", "pull"):
                out[a] = drive_sync.count_changes(a, root, remote)
                job.progress += 50
            job.result = {"push": out["push"], "pull": out["pull"]}
            job.message = (f"A push would send {out['push'][0]} file(s); a pull would fetch {out['pull'][0]}.")
            return
        if action == "pull":
            (root / library.DATA_DIRNAME / "trash").mkdir(parents=True, exist_ok=True)
        args = drive_sync.rclone_args(action, root, remote, dry, progress=False)
        job.message = "Starting..."
        rc = _stream(job, args, lambda ln: re.sub(r"^\S+ \S+ \w+ *: ", "", ln) if "%" in ln else None)
        if job.cancel_requested:
            return
        if rc:
            raise RuntimeError(f"rclone stopped with code {rc}.")
        job.progress = 100.0
        job.message = ("Dry run finished, nothing changed." if dry else f"{action.capitalize()} finished.")
    return _start(run)
