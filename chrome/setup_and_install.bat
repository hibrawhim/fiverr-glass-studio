@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title Fiverr Glass Studio (Chrome Edition) - One-Time Setup ^& Installer

:: If setup already completed AND the launcher still exists, just launch.
if exist "%~dp0.setup_chrome_complete" if exist "%~dp0launch_chrome_silent.vbs" (
    start "" wscript.exe "%~dp0launch_chrome_silent.vbs"
    exit /b 0
)

echo ====================================================================
echo   FIVERR GLASS STUDIO (CHROME EDITION) - ONE-TIME ENVIRONMENT SETUP
echo ====================================================================
echo.

set "PY_EXE="
call :find_python
if defined PY_EXE goto :have_python

:: ---------------------------------------------------------------- install Python
echo [1/4] Python 3.9+ not detected.
set "LOCAL_INSTALLER="
for %%F in ("%~dp0python*.exe") do (
    rem Skip pre-release installers (rc / alpha / beta): Playwright has no wheels for them yet.
    echo %%~nF| findstr /R /I "[0-9]rc[0-9] [0-9]a[0-9] [0-9]b[0-9]" >nul
    if errorlevel 1 set "LOCAL_INSTALLER=%%~fF"
)
if defined LOCAL_INSTALLER (
    echo       Installing local installer "!LOCAL_INSTALLER!" silently...
    "!LOCAL_INSTALLER!" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_launcher=1
    call :find_python
)
if not defined PY_EXE (
    echo       Downloading official Python 3.12.10 from python.org...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
        "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile '%TEMP%\python_web_setup.exe'"
    if exist "%TEMP%\python_web_setup.exe" (
        echo       Installing Python 3.12.10 silently...
        "%TEMP%\python_web_setup.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_launcher=1
        del /q "%TEMP%\python_web_setup.exe" >nul 2>&1
    )
    call :find_python
)
if not defined PY_EXE (
    echo [ERROR] Could not install or locate Python automatically.
    echo         Install Python 3.12 from https://www.python.org/downloads/ and run this file again.
    pause
    exit /b 1
)

:have_python
echo       Using Python: "%PY_EXE%"
set "PYW_EXE=%PY_EXE:python.exe=pythonw.exe%"
if not exist "%PYW_EXE%" set "PYW_EXE=%PY_EXE%"

:: ---------------------------------------------------------------- libraries
echo [2/4] Installing required Python libraries (CustomTkinter, Playwright, Winotify, Pillow, cryptography)...
"%PY_EXE%" -m pip install --upgrade pip --quiet
"%PY_EXE%" -m pip install customtkinter playwright requests winotify pillow cryptography --quiet
if errorlevel 1 (
    echo [ERROR] Library installation failed. Check your internet connection and run this file again.
    pause
    exit /b 1
)
"%PY_EXE%" -c "import customtkinter, playwright, PIL" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Libraries installed but cannot be imported with "%PY_EXE%".
    pause
    exit /b 1
)

:: ---------------------------------------------------------------- launcher
echo [3/4] Creating windowless background launcher (launch_chrome_silent.vbs)...
:: Written line by line (not inside a ( ) block) so folder names containing ( ) cannot break it.
set "VBS=%~dp0launch_chrome_silent.vbs"
> "%VBS%" echo Set WshShell = CreateObject("WScript.Shell")
>> "%VBS%" echo WshShell.CurrentDirectory = "%~dp0"
>> "%VBS%" echo On Error Resume Next
>> "%VBS%" echo WshShell.Run """%PYW_EXE%"" ""%~dp0fiverr_studio_app.py""", 0, False
>> "%VBS%" echo If Err.Number ^<^> 0 Then
>> "%VBS%" echo     Err.Clear
>> "%VBS%" echo     WshShell.Run "pyw -3 ""%~dp0fiverr_studio_app.py""", 0, False
>> "%VBS%" echo End If

:: ---------------------------------------------------------------- shortcuts
echo [4/4] Creating Desktop and Start Menu shortcuts...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$Wsh = New-Object -ComObject WScript.Shell; " ^
    "$Desktop = [Environment]::GetFolderPath('Desktop'); " ^
    "$StartMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'; " ^
    "$ChromeExe = 'chrome.exe,0'; " ^
    "if (Test-Path \"$env:ProgramFiles\Google\Chrome\Application\chrome.exe\") { $ChromeExe = \"$env:ProgramFiles\Google\Chrome\Application\chrome.exe,0\" } " ^
    "elseif (Test-Path \"${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe\") { $ChromeExe = \"${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe,0\" } " ^
    "elseif (Test-Path \"$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe\") { $ChromeExe = \"$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe,0\" } " ^
    "foreach ($dir in @($Desktop, $StartMenu)) { " ^
    "  $lnk = $Wsh.CreateShortcut((Join-Path $dir 'Fiverr Glass Studio (Chrome).lnk')); " ^
    "  $lnk.TargetPath = 'wscript.exe'; " ^
    "  $lnk.Arguments = '\"%~dp0launch_chrome_silent.vbs\"'; " ^
    "  $lnk.WorkingDirectory = '%~dp0'; " ^
    "  $lnk.IconLocation = $ChromeExe; " ^
    "  $lnk.Description = 'Fiverr Glass Studio (Chrome Edition)'; " ^
    "  $lnk.Save(); " ^
    "}"

:: Give the shortcuts the studio's own icon (replaces the Chrome icon when it works)
"%PY_EXE%" "%~dp0app_icon.py" --shortcuts >nul 2>&1

:: Only mark setup complete after everything above succeeded
echo %DATE% %TIME% > "%~dp0.setup_chrome_complete"

echo.
echo ====================================================================
echo   SETUP COMPLETE! Launching Fiverr Glass Studio (Chrome)...
echo ====================================================================
start "" wscript.exe "%~dp0launch_chrome_silent.vbs"
timeout /t 3 >nul
exit /b 0


:: =================================================================== helpers
:find_python
:: Sets PY_EXE to a full python.exe path, preferring stable 3.12 / 3.13 / 3.11.
:: Works right after a silent install, when this window's PATH has not been refreshed yet.
set "PY_EXE="
set "PY_CHECK=import sys; assert sys.version_info >= (3,9) and (sys.hexversion >> 4) & 15 == 15; print(sys.executable)"
set "PY_LAUNCHER=py"
if exist "%LocalAppData%\Programs\Python\Launcher\py.exe" set "PY_LAUNCHER=%LocalAppData%\Programs\Python\Launcher\py.exe"
for %%V in (3.12 3.13 3.11 3.10 3) do (
    if not defined PY_EXE (
        for /f "delims=" %%P in ('call "%PY_LAUNCHER%" -%%V -c "%PY_CHECK%" 2^>nul') do set "PY_EXE=%%P"
    )
)
if defined PY_EXE exit /b 0
for /f "delims=" %%P in ('python -c "%PY_CHECK%" 2^>nul') do set "PY_EXE=%%P"
if defined PY_EXE exit /b 0
for %%V in (312 313 311 310) do (
    if not defined PY_EXE if exist "%LocalAppData%\Programs\Python\Python%%V\python.exe" set "PY_EXE=%LocalAppData%\Programs\Python\Python%%V\python.exe"
)
exit /b 0
