@echo off
rem The `yurios` command (SPEC 45.9). The installer puts this folder on your PATH;
rem `current` is the version in use, re-pointed by every update.
setlocal
set "PYTHONUTF8=1"
"%~dp0..\current\python\python.exe" -m yurios %*
exit /b %ERRORLEVEL%
