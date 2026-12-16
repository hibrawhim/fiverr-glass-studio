@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Fiverr Glass Studio (Chrome) - Uninstall
rem ---------------------------------------------------------------------------
rem  Uninstalls Fiverr Glass Studio (Chrome Edition).
rem
rem  Always removed (after one confirmation):
rem    - running Studio app window (fiverr_studio_app.py)
rem    - Desktop + Start Menu shortcuts "Fiverr Glass Studio (Chrome).lnk"
rem    - settings and logs in this folder: config_chrome.json (holds your Telegram token), alert_state.json,
rem      profiles.chrome.backup.json, *.log, launch_chrome_silent.vbs,
rem      .setup_chrome_complete, runs\ (saved inbox reads), __pycache__
rem
rem  Asked separately (default = keep):
rem    - Chrome profile data folders (your Fiverr logins!)  - must type DELETE
rem    - Python packages installed for the Studio
rem    - the program files themselves (only the Studio's own files are deleted;
rem      other files in this folder are left alone)
rem
rem  Your normal Google Chrome / Edge and their profiles are never touched.
rem ---------------------------------------------------------------------------

cd /d "%~dp0"
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

set "PRIMARY_ROOT=%USERPROFILE%\FiverrStudioChromeProfiles"
if defined CHROME_PROFILES_ROOT set "PRIMARY_ROOT=%CHROME_PROFILES_ROOT%"
set "LEGACY_ROOT=%USERPROFILE%\FiverrChromeStudioProfiles"
if defined CHROME_LEGACY_ROOT set "LEGACY_ROOT=%CHROME_LEGACY_ROOT%"
set "EXTRA_ROOT1=%USERPROFILE%\ChromeScrapeProfiles"

set "PS=powershell -NoProfile -ExecutionPolicy Bypass -Command"
set "DATA_DELETED=no"

echo.
echo  ==============================================================
echo    Fiverr Glass Studio (Chrome Edition) - Uninstall
echo  ==============================================================
echo.
echo   Program folder : %APP_DIR%
echo   Profile data   : %PRIMARY_ROOT%
echo.
echo   This will stop the Studio, remove its shortcuts, settings and logs.
echo   You will be asked separately before profile data, Python packages
echo   or program files are deleted.
echo.
if not exist "%APP_DIR%\fiverr_studio_app.py" echo   NOTE: fiverr_studio_app.py was not found next to this file.
choice /C YN /N /M "  Continue with the uninstall? [Y/N] "
if errorlevel 2 goto :cancel

rem ---------------------------------------------------------------- 1. stop app
echo.
echo [1/6] Stopping the Studio app...
%PS% "$p = Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw|py|pyw)\.exe$' -and $_.CommandLine -and $_.CommandLine -like '*fiverr_studio_app.py*' }; if (-not $p) { Write-Host '      not running' }; foreach ($x in $p) { Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host ('      stopped process ' + $x.ProcessId) }"

rem ---------------------------------------------------------------- 2. shortcuts
echo.
echo [2/6] Removing shortcuts...
%PS% "$found = $false; foreach ($dir in @([Environment]::GetFolderPath('Desktop'), (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'))) { $l = Join-Path $dir 'Fiverr Glass Studio (Chrome).lnk'; if (Test-Path -LiteralPath $l) { Remove-Item -LiteralPath $l -Force; Write-Host ('      removed ' + $l); $found = $true } }; if (-not $found) { Write-Host '      none found' }"

rem ---------------------------------------------------------------- 3. settings/logs
echo.
echo [3/6] Removing settings, alert history and logs...
for %%F in (config_chrome.json alert_state.json alert_state.tmp profiles.chrome.backup.json profiles.chrome.backup.json.bak profiles.chrome.backup.tmp profiles.chrome.backup.bak chrome_launch_debug.log launch_chrome_silent.vbs .setup_chrome_complete) do if exist "%APP_DIR%\%%F" del /f /q "%APP_DIR%\%%F" && echo       removed %%F
for %%F in ("%APP_DIR%\chrome_stdio_*.log") do del /f /q "%%~fF" && echo       removed %%~nxF
if exist "%APP_DIR%\runs\inbox" rmdir /s /q "%APP_DIR%\runs\inbox" && echo       removed runs\inbox
if exist "%APP_DIR%\runs" rmdir "%APP_DIR%\runs" 2>nul
for %%F in (update_state.json updater.log _update_pending.json) do if exist "%APP_DIR%\%%F" del /f /q "%APP_DIR%\%%F" && echo       removed %%F
for %%F in ("%APP_DIR%\studio_icon_*.ico" "%APP_DIR%\studio_icon_*.png") do del /f /q "%%~fF" && echo       removed %%~nxF
for %%D in (_update_backup _update_staging) do if exist "%APP_DIR%\%%D" rmdir /s /q "%APP_DIR%\%%D" && echo       removed %%D
if exist "%APP_DIR%\__pycache__" rmdir /s /q "%APP_DIR%\__pycache__" && echo       removed __pycache__

rem ---------------------------------------------------------------- 4. profile data
echo.
echo [4/6] Chrome profile data (logins, cookies, extensions of every Studio profile)
set "ANY_ROOT=no"
if exist "%PRIMARY_ROOT%\" set "ANY_ROOT=yes"
if exist "%LEGACY_ROOT%\" set "ANY_ROOT=yes"
if exist "%EXTRA_ROOT1%\" set "ANY_ROOT=yes"
if "%ANY_ROOT%"=="no" echo       no profile folders found & goto :packages

echo       Found:
if exist "%PRIMARY_ROOT%\" echo         %PRIMARY_ROOT%
if exist "%LEGACY_ROOT%\" echo         %LEGACY_ROOT%
if exist "%EXTRA_ROOT1%\" echo         %EXTRA_ROOT1%
echo.
echo       Deleting these signs every Fiverr account in the Studio OUT for good.
echo       Press Enter to KEEP them (recommended if you may reinstall).
set "CONFIRM="
set /p "CONFIRM=      Type DELETE to permanently delete them: "
if /I not "%CONFIRM%"=="DELETE" echo       kept - profile data was not touched & goto :packages

echo       Closing Chrome windows that belong to Studio profiles (your normal Chrome stays open)...
%PS% "$roots = @($env:PRIMARY_ROOT, $env:LEGACY_ROOT, $env:EXTRA_ROOT1) | Where-Object { $_ } | ForEach-Object { $_.TrimEnd('\').ToLower() }; $n = 0; Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'chrome.exe' -and $_.CommandLine } | ForEach-Object { $cl = $_.CommandLine.ToLower(); foreach ($r in $roots) { if ($cl.Contains($r)) { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $n++; break } } }; Write-Host ('      closed ' + $n + ' Chrome process(es)')"
timeout /t 2 /nobreak >nul
call :delete_root "%PRIMARY_ROOT%"
call :delete_root "%LEGACY_ROOT%"
call :delete_root "%EXTRA_ROOT1%"
set "DATA_DELETED=yes"

rem ---------------------------------------------------------------- 5. python packages
:packages
echo.
echo [5/6] Python packages
set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY where python >nul 2>&1 && set "PY=python"
if not defined PY echo       Python not found - skipped & goto :programfiles
echo       Studio-only packages: customtkinter, winotify
choice /C YN /N /M "      Uninstall them? [Y/N] "
if errorlevel 2 goto :shared_packages
%PY% -m pip uninstall -y customtkinter winotify
:shared_packages
echo       Shared packages: playwright, pillow, requests, cryptography  (other Python tools may use these)
choice /C YN /N /M "      Uninstall them too? [Y/N] "
if errorlevel 2 goto :programfiles
%PY% -m pip uninstall -y playwright pillow requests cryptography

rem ---------------------------------------------------------------- 6. program files
:programfiles
echo.
echo [6/6] Program files in %APP_DIR%
echo       (only the Studio's own files; anything else in the folder is kept)
choice /C YN /N /M "      Delete the program files too? [Y/N] "
if errorlevel 2 goto :done_keep_files

for %%F in (fiverr_studio_app.py studio_engine.py chrome_profiles.py clean_caches.py inbox_reader.py profile_transfer.py account_status.py speed_check.py version.py app_icon.py updater.py update_ui.py setup_and_install.bat CHANGES.md) do if exist "%APP_DIR%\%%F" del /f /q "%APP_DIR%\%%F" && echo       removed %%F
call :summary
echo       Removing uninstall.bat and the folder if it is now empty...
echo.
pause
cd /d "%TEMP%"
rem The batch file deletes itself as its very last action.
(goto) 2>nul & del /f /q "%~f0" & rmdir "%APP_DIR%" 2>nul

:done_keep_files
call :summary
echo.
pause
exit /b 0

rem ======================================================================= helpers
:delete_root
if "%~1"=="" exit /b 0
if not exist "%~1\" exit /b 0
rem Safety: never delete the user folder, a drive root or the program folder itself.
if /I "%~f1"=="%USERPROFILE%" echo       SKIPPED unsafe path %~1 & exit /b 0
if /I "%~f1"=="%~d1\" echo       SKIPPED unsafe path %~1 & exit /b 0
if /I "%~f1"=="%APP_DIR%" echo       SKIPPED program folder %~1 & exit /b 0
rmdir /s /q "%~1" 2>nul
rem (no parenthesised blocks here: a ")" in a path would break them)
if exist "%~1\" echo       could not fully delete %~1 - close any window using it and delete it by hand & exit /b 0
echo       deleted %~1
exit /b 0

:summary
echo.
echo  ==============================================================
echo    Uninstall finished.
if "%DATA_DELETED%"=="no" echo    Profile data was KEPT in: %PRIMARY_ROOT%
if "%DATA_DELETED%"=="no" echo    (reinstall the Studio and it will find those profiles again)
echo  ==============================================================
exit /b 0

:cancel
echo.
echo   Cancelled - nothing was changed.
echo.
pause
exit /b 0
