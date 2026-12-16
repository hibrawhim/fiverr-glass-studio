@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
set "HERE=%~dp0"
title Fiverr Glass Studio (ixBrowser Edition) - Setup

:: Already set up -> just launch (re-run setup by deleting .setup_ix_complete)
if exist "!HERE!.setup_ix_complete" if exist "!HERE!launch_ix_silent.vbs" (
    start "" wscript.exe "!HERE!launch_ix_silent.vbs"
    exit /b 0
)

echo ====================================================================
echo   FIVERR GLASS STUDIO (IXBROWSER EDITION) - ONE-TIME SETUP
echo ====================================================================
echo.

:: ---------------------------------------------------------------- 1. Python
set "PY_EXE="
call :find_python
if not defined PY_EXE call :install_python
if not defined PY_EXE (
    echo [ERROR] Could not find or install Python 3.10+ ^(stable release^).
    echo         Install Python 3.12 from python.org ^(tick "Add to PATH"^) and run this again.
    pause
    exit /b 1
)
echo [1/4] Using Python: "!PY_EXE!"

:: ---------------------------------------------------------------- 2. Libraries
echo [2/4] Installing required Python libraries...
"!PY_EXE!" -m pip install --upgrade pip --quiet
"!PY_EXE!" -m pip install --upgrade customtkinter playwright requests certifi winotify pillow "ixbrowser-local-api>=1.2.9" --quiet
"!PY_EXE!" -c "import customtkinter, playwright, ixbrowser_local_api, PIL, tkinter" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Library install failed. Check your internet connection and run setup again.
    pause
    exit /b 1
)
:: Note: no "playwright install chromium" - the studio attaches to ixBrowser's own browser.

:: ---------------------------------------------------------------- 3. Launcher
echo [3/4] Creating windowless launcher (launch_ix_silent.vbs)...
"!PY_EXE!" -c "import sys,os;open('.pyw.txt','w').write(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))"
set "PYW_EXE="
if exist ".pyw.txt" set /p PYW_EXE=<".pyw.txt"
del /q ".pyw.txt" >nul 2>&1
if not exist "!PYW_EXE!" set "PYW_EXE=!PY_EXE!"
(
echo Set WshShell = CreateObject^("WScript.Shell"^)
echo WshShell.CurrentDirectory = "!HERE!"
echo WshShell.Run """!PYW_EXE!"" ""!HERE!fiverr_ix_app.py""", 0, False
) > "!HERE!launch_ix_silent.vbs"

:: ---------------------------------------------------------------- 4. Shortcuts
echo [4/4] Creating Desktop and Start Menu shortcuts...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$Wsh = New-Object -ComObject WScript.Shell; $here = $env:HERE;" ^
    "$Desktop = [Environment]::GetFolderPath('Desktop');" ^
    "$StartMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs';" ^
    "$AppIcon = 'cmd.exe,0';" ^
    "foreach ($c in @((Join-Path $env:LOCALAPPDATA 'ixBrowser\ixbrowser.exe'), 'D:\ixBrowser\ixbrowser.exe')) { if (Test-Path $c) { $AppIcon = $c + ',0'; break } }" ^
    "foreach ($dir in @($Desktop, $StartMenu)) {" ^
    "  $lnk = $Wsh.CreateShortcut((Join-Path $dir 'Fiverr Glass Studio (ixBrowser).lnk'));" ^
    "  $lnk.TargetPath = 'wscript.exe';" ^
    "  $q = [char]34; $lnk.Arguments = $q + (Join-Path $here 'launch_ix_silent.vbs') + $q;" ^
    "  $lnk.WorkingDirectory = $here;" ^
    "  $lnk.IconLocation = $AppIcon;" ^
    "  $lnk.Description = 'Fiverr Glass Studio (ixBrowser Edition)';" ^
    "  $lnk.Save();" ^
    "}"

:: Give the shortcuts the studio's own icon
"!PY_EXE!" "!HERE!app_icon.py" --shortcuts >nul 2>&1

echo %DATE% %TIME% > "!HERE!.setup_ix_complete"
echo.
echo ====================================================================
echo   SETUP COMPLETE! Launching Fiverr Glass Studio (ixBrowser)...
echo ====================================================================
start "" wscript.exe "!HERE!launch_ix_silent.vbs"
timeout /t 3 >nul
exit /b 0


:: =================================================================== helpers
:find_python
:: Stable (non-preview) Python 3.10+ only: preview builds often have no wheels for pillow / greenlet.
for %%V in (3.13 3.12 3.11 3.14 3.10) do (
    if not defined PY_EXE call :try_python py -%%V
)
if not defined PY_EXE call :try_python python
for %%V in (313 312 311 314 310) do (
    if not defined PY_EXE if exist "!LOCALAPPDATA!\Programs\Python\Python%%V\python.exe" call :try_python "!LOCALAPPDATA!\Programs\Python\Python%%V\python.exe"
)
exit /b 0

:try_python
del /q ".pyexe.txt" >nul 2>&1
%* -c "import sys;ok=sys.version_info[:2]>=(3,10) and sys.version_info.releaselevel=='final';ok and open('.pyexe.txt','w').write(sys.executable)" >nul 2>&1
if exist ".pyexe.txt" set /p PY_EXE=<".pyexe.txt"
del /q ".pyexe.txt" >nul 2>&1
exit /b 0

:install_python
echo [1/4] Python 3.10+ not found - installing it...
set "INST="
:: Only use a local installer if it is a FINAL release (python-3.X.Y-amd64.exe, not rc/alpha/beta)
for %%F in ("python-3.*-amd64.exe") do (
    echo %%~nxF| findstr /r /i "^python-3\.[0-9][0-9]*\.[0-9][0-9]*-amd64\.exe$" >nul && set "INST=%%~fF"
)
if not defined INST (
    echo       Downloading Python 3.12.10 from python.org...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile 'python_web_setup.exe'"
    if exist "python_web_setup.exe" set "INST=!HERE!python_web_setup.exe"
)
if not defined INST exit /b 0
echo       Installing "!INST!" silently (current user)...
"!INST!" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_launcher=1 Include_tcltk=1
del /q "python_web_setup.exe" >nul 2>&1
call :find_python
exit /b 0
