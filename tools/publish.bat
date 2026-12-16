@echo off
rem publish.bat <edge|chrome|ix|all> [zip or folder of the new version]
rem Needs: Python, Git and the GitHub CLI (gh auth login) on this PC, inside the cloned repository.
setlocal
cd /d "%~dp0.."
if "%~1"=="" (
  echo Usage: tools\publish.bat edge^|chrome^|ix^|all [new_version.zip]
  exit /b 1
)
if "%~2"=="" (
  py -3 tools\publish.py %1 || python tools\publish.py %1
) else (
  py -3 tools\publish.py %1 --from "%~2" || python tools\publish.py %1 --from "%~2"
)
pause
