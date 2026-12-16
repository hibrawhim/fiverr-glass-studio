@echo off
setlocal
cd /d "%~dp0"
title Fiverr Glass Studio (ixBrowser) - Uninstaller

echo ====================================================================
echo   FIVERR GLASS STUDIO (IXBROWSER) - UNINSTALLER
echo ====================================================================
echo.
echo TIP: close the studio normally first (it closes the ixBrowser profiles it opened).
echo.
pause

echo [1/3] Stopping Fiverr Glass Studio (only this app's Python processes)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and ($_.CommandLine -like '*fiverr_ix_app.py*' -or $_.CommandLine -like '*fiverr_auto_ix.py*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo       Done.

echo [2/3] Removing shortcuts...
del /q "%USERPROFILE%\Desktop\Fiverr Glass Studio (ixBrowser).lnk" >nul 2>&1
for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('Desktop')"`) do del /q "%%D\Fiverr Glass Studio (ixBrowser).lnk" >nul 2>&1
del /q "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Fiverr Glass Studio (ixBrowser).lnk" >nul 2>&1
echo       Done.

echo [3/3] Removing launcher, settings and control files...
for %%F in (launch_ix_silent.vbs .setup_ix_complete .fiverr_auto_ix.pid .fiverr_auto_ix.stop config_ix.json config_ix.tmp config_ix_overrides.json profile_flags.json profile_flags.tmp account_status.json account_status.tmp alert_state.json alert_state.tmp) do del /q "%%F" >nul 2>&1
echo       Done. (Log files ix_studio_debug.log / ix_studio_gui_debug.log are kept.)

echo.
echo ====================================================================
echo   UNINSTALL COMPLETE - you can now delete this folder.
echo ====================================================================
pause
