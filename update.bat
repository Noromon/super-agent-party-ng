@echo off
REM ============================================================
REM Super Agent Party - S372 one-click update (Windows entry)
REM Thin launcher: hands over to update.ps1 (native, zero new
REM deps beyond git; python/uv and npm only when lockfiles moved).
REM Old 一键更新(update).bat is kept as-is; prefer this entry.
REM ============================================================
title Super Agent Party - Update
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1" %*
if errorlevel 1 (
  echo.
  echo [update] Finished with an error. See messages above.
)
pause
