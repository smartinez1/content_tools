# Set up content_tools and the cerca media on a new Windows machine.
#   irm https://raw.githubusercontent.com/smartinez1/content_tools/main/bootstrap.ps1 -OutFile bootstrap.ps1; .\bootstrap.ps1 -Root C:\cerca
param([string]$Root = "$HOME\cerca", [string]$Repo = "https://github.com/smartinez1/content_tools.git")
$ErrorActionPreference = "Stop"

function Need($cmd, $winget) {
  if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) {
    Write-Host "Installing $cmd..."
    winget install --id $winget -e --accept-source-agreements --accept-package-agreements
    Write-Host "Installed $cmd. Open a new terminal and run this script again so it is found."
    exit 1
  }
}
Need python "Python.Python.3.12"
Need git "Git.Git"
Need ffmpeg "Gyan.FFmpeg"
Need rclone "Rclone.Rclone"

New-Item -ItemType Directory -Force -Path $Root | Out-Null
$Root = (Resolve-Path $Root).Path
$App = Join-Path $Root "content_tools"
if (Test-Path (Join-Path $App ".git")) { git -C $App pull --ff-only } else { git clone $Repo $App }

if (-not (Test-Path (Join-Path $App ".venv"))) { python -m venv (Join-Path $App ".venv") }
$Py = Join-Path $App ".venv\Scripts\python.exe"
& $Py -m pip install --quiet --upgrade pip
& $Py -m pip install --quiet -e $App

& $Py (Join-Path $App "drive_sync.py") --root $Root setup
$answer = Read-Host "Pull the media from Google Drive now (about 26 GB)? [y/N]"
if ($answer -match "^[Yy]") { & $Py (Join-Path $App "drive_sync.py") --root $Root pull }

Write-Host "`nDone. Start the studio with:`n  cd $App; .\.venv\Scripts\python.exe lyrics_sync_ui.py --project-root $Root`nand open http://127.0.0.1:8765"
