# Build YuriOS for Windows (SPEC 45.9): the installer and the update archive, in dist\.
#
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1 [-Commit <sha>] [-Built <date>]
#
# Run it on Windows 10/11 x64 from a `git archive` of the commit being built (or
# use packaging/windows/build.sh from a Linux or Mac checkout, which does that over
# SSH). It fetches uv and a CPython 3.12 for the build, then runs build.py with
# it; everything it downloads is pinned by SHA-256. Needs the network and about
# 15 GB free. No administrator rights.
param(
    [string]$Commit = "unknown",
    [string]$Built = "unknown",
    [switch]$NoInstaller
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Windows PowerShell's progress bar stalls downloads

$UvVersion = "0.13.15"
$UvSha256 = "acd56d3aa1f34368c52f7f5d3230abdf3e17f43247c396c0096821f5219b5c6c"

$Src = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Cache = Join-Path $env:LOCALAPPDATA "yurios-build\cache"
New-Item -ItemType Directory -Force $Cache | Out-Null

$UvZip = Join-Path $Cache "uv-$UvVersion.zip"
if (-not (Test-Path $UvZip) -or (Get-FileHash $UvZip -Algorithm SHA256).Hash -ne $UvSha256) {
    Write-Host "==> downloading uv $UvVersion"
    Invoke-WebRequest "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $UvZip
    if ((Get-FileHash $UvZip -Algorithm SHA256).Hash -ne $UvSha256) { throw "uv: SHA-256 mismatch" }
}
$UvDir = Join-Path $Cache "uv-$UvVersion"
if (-not (Test-Path (Join-Path $UvDir "uv.exe"))) { Expand-Archive -Force $UvZip $UvDir }
$env:UV = Join-Path $UvDir "uv.exe"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Cache "python"
$env:UV_CACHE_DIR = Join-Path $Cache "uv-cache"

& $env:UV python install 3.12
if ($LASTEXITCODE) { throw "uv python install failed" }
$Python = (& $env:UV python find --managed-python 3.12).Trim()

$BuildArgs = @((Join-Path $PSScriptRoot "build.py"), "--commit", $Commit, "--built", $Built)
if ($NoInstaller) { $BuildArgs += "--no-installer" }
& $Python @BuildArgs
exit $LASTEXITCODE
