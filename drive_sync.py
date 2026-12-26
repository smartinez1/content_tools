"""drive_sync: back the project's media up to Google Drive and bring it to another device, with rclone.

    content-tools-sync setup          create the folders and sign in to Google (once per device)
    content-tools-sync status         what a push and a pull would change
    content-tools-sync push           this device -> Drive
    content-tools-sync pull           Drive -> this device

What is synced is listed in ``sync_filters.txt``. Replaced or deleted files are never lost: a push keeps the old
Drive copies in ``<remote>-trash/<time>/`` and a pull keeps the old local ones in ``.content_tools/trash/sync-<time>/``.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import library

REPO_DIR = Path(__file__).resolve().parent
FILTER_FILE = REPO_DIR / "sync_filters.txt"
DEFAULT_REMOTE = "gdrive:cerca-library"
REMOTE_NAME = "gdrive"

INSTALL_HINTS = {
    "Darwin": "brew install rclone",
    "Windows": "winget install Rclone.Rclone",
    "Linux": "sudo apt install rclone   (or: curl https://rclone.org/install.sh | sudo bash)",
}


def default_root() -> Path:
    return REPO_DIR.parent


def default_remote() -> str:
    return os.environ.get("CONTENT_TOOLS_REMOTE") or DEFAULT_REMOTE


def rclone_args(action: str, root: Path, remote: str, dry_run: bool = False, stamp: str | None = None,
                filter_file: Path = FILTER_FILE, progress: bool = True) -> list[str]:
    """The rclone command for ``push`` (root -> remote) or ``pull`` (remote -> root). Pure: nothing runs here."""
    if action not in ("push", "pull"):
        raise ValueError("action must be push or pull")
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    root = Path(root)
    remote = remote.rstrip("/")
    if action == "push":
        src, dst = str(root), remote
        backup = f"{remote}-trash/{stamp}"
    else:
        src, dst = remote, str(root)
        backup = str(root / library.DATA_DIRNAME / "trash" / f"sync-{stamp}")
    args = ["rclone", "sync", src, dst, "--filter-from", str(filter_file), "--update", "--create-empty-src-dirs",
            "--backup-dir", backup, "--transfers", "4"]
    args += ["--progress"] if progress else ["--stats", "2s", "--stats-one-line"]
    if dry_run:
        args.append("--dry-run")
    return args


def find_rclone() -> str | None:
    return shutil.which("rclone")


def require_rclone() -> str:
    path = find_rclone()
    if not path:
        hint = INSTALL_HINTS.get(platform.system(), "see https://rclone.org/install/")
        print(f"rclone is not installed. Install it with:\n  {hint}", file=sys.stderr)
        raise SystemExit(2)
    return path


def has_remote(name: str = REMOTE_NAME) -> bool:
    out = subprocess.run(["rclone", "listremotes"], capture_output=True, text=True, check=False).stdout
    return f"{name}:" in out.split()


def stats_percent(line: str) -> float | None:
    """The overall percentage in an rclone one-line stats message ("1.2 GiB / 20 GiB, 6%, 10 MiB/s, ETA 30m")."""
    m = re.search(r"(\d+)%", line)
    return float(m.group(1)) if m else None


def run_streaming(args: list[str], on_line, cancel_check=lambda: False) -> int:
    """Run ``args``, calling ``on_line(text)`` for each output line; stops the process when ``cancel_check()``."""
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    try:
        for line in proc.stdout:
            on_line(line.rstrip())
            if cancel_check():
                proc.terminate()
                break
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    return proc.returncode


def signed_in(remote: str = DEFAULT_REMOTE) -> bool:
    return bool(find_rclone()) and has_remote(remote.split(":", 1)[0])


def own_client_args() -> list[str]:
    """Your own Google OAuth client, when $CONTENT_TOOLS_CLIENT_ID and _SECRET are set.

    rclone's built-in client is shared by every rclone user and Google sometimes stops it
    signing anyone new in ("rate_limit_exceeded"); your own client has no such limit."""
    cid = os.environ.get("CONTENT_TOOLS_CLIENT_ID", "").strip()
    secret = os.environ.get("CONTENT_TOOLS_CLIENT_SECRET", "").strip()
    if cid and secret:
        return [f"client_id={cid}", f"client_secret={secret}"]
    return []


def cmd_setup(root: Path, remote: str) -> int:
    require_rclone()
    made = library.Library(root).ensure_layout()
    for p in made:
        print(f"created {p}")
    name = remote.split(":", 1)[0]
    if has_remote(name):
        print(f"rclone remote '{name}' already exists.")
    else:
        print("Opening the browser so you can sign in to Google Drive...")
        cmd = ["rclone", "config", "create", name, "drive", "scope=drive"] + own_client_args()
        rc = subprocess.run(cmd, check=False).returncode
        if rc:
            return rc
    print(f"Ready. Drive folder: {remote}   project: {root}")
    return 0


def count_changes(action: str, root: Path, remote: str) -> tuple[int, int]:
    """(files a push/pull would copy, files it would remove on the other side), from a dry run."""
    args = rclone_args(action, root, remote, dry_run=True, progress=False) + ["--log-level", "NOTICE"]
    out = subprocess.run(args, capture_output=True, text=True, check=False)
    lines = [ln for ln in (out.stderr + out.stdout).splitlines() if "Skipped" in ln]
    changes = sum(1 for ln in lines if "Skipped copy" in ln or "Skipped move" in ln)
    deletes = sum(1 for ln in lines if "Skipped delete" in ln)
    return changes, deletes


def cmd_status(root: Path, remote: str) -> int:
    require_rclone()
    for action, label in (("push", "push would send"), ("pull", "pull would fetch")):
        changes, deletes = count_changes(action, root, remote)
        print(f"{label}: {changes} file(s) new or newer, {deletes} removed on the other side")
    return 0


def cmd_run(action: str, root: Path, remote: str, dry_run: bool) -> int:
    require_rclone()
    library.Library(root).ensure_layout()
    if action == "pull":
        (root / library.DATA_DIRNAME / "trash").mkdir(parents=True, exist_ok=True)
    args = rclone_args(action, root, remote, dry_run)
    print(" ".join(args))
    return subprocess.run(args, check=False).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync the project's media with Google Drive (rclone).")
    parser.add_argument("command", choices=["setup", "status", "push", "pull"])
    parser.add_argument("--root", type=Path, default=default_root(), help="project folder (default: the repo's parent)")
    parser.add_argument("--remote", default=default_remote(),
                        help=f"rclone destination (default: {DEFAULT_REMOTE}, or $CONTENT_TOOLS_REMOTE)")
    parser.add_argument("--dry-run", action="store_true", help="push/pull: show what would happen, change nothing")
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    if args.command == "setup":
        return cmd_setup(root, args.remote)
    if args.command == "status":
        return cmd_status(root, args.remote)
    return cmd_run(args.command, root, args.remote, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
