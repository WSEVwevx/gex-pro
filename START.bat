@echo off
rem Starts GEX PRO for NQ + ES and opens the website.
rem Data: OCC open interest + VIX-family vols (Yahoo) - SPX+SPY options for ES, NDX+QQQ for NQ.
cd /d "%~dp0"
title GEX PRO - keep this window open
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=py"
rem Hosts this computer never asks (the hosted site still does): feeds/hostswitch.py
set "GEX_OFF_HOSTS=api.nasdaq.com,cboe.com"
rem The OCC chain's per-strike smile from London Strategic Edge (your key in %USERPROFILE%\.lse_key): this PC only
set "GEX_LSE=1"
rem Your Tradier full option chain (token in %USERPROFILE%\.tradier_key), read-only, this PC only; OCC if it fails
set "GEX_TRADIER=1"
rem The one dependency (time zone data) is installed once; after that GEX PRO starts without the internet.
"%PY%" -c "import tzdata" >nul 2>&1
if errorlevel 1 (
  echo Installing dependencies...
  "%PY%" -m pip install --disable-pip-version-check -q --user -r requirements.txt
  if errorlevel 1 (
    echo.
    echo Could not install dependencies. Is Python 3.12 installed?  winget install Python.Python.3.12 --scope user
    pause
    exit /b 1
  )
)
start "" http://127.0.0.1:8765
"%PY%" -m gexpro --log-level WARNING serve --auto
echo.
echo The service stopped. If it says the port is in use, it is probably already running in another window.
pause
