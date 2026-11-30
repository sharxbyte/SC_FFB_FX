@echo off
rem Starts the G-force FFB scaler minimized. Close its window (or Ctrl+C) to stop; gain resets to idle_gain.
cd /d "%~dp0"
start "SC G-force FFB" /min python gforce_ffb.py %*
