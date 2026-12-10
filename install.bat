@echo off
rem YuriOS installer for Windows.
rem
rem YuriOS runs on Linux, so on Windows it lives in WSL (the Windows Subsystem
rem for Linux). This file starts scripts\windows\install.ps1, which checks for
rem WSL and offers to install it, sets up Ubuntu, copies YuriOS into it and runs
rem ./install.sh there. Options after install.bat go to install.sh, e.g.
rem     install.bat --thin
rem Run "install.bat --help" for the list.
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows\install.ps1" %*
exit /b %ERRORLEVEL%
