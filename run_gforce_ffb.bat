@echo off
rem Starts the SC G-Force FFB tray GUI (no console window).
rem For the console version instead, run:  python gforce_ffb.py
cd /d "%~dp0"
start "" pythonw gui.pyw %*
