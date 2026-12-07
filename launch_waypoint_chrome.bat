@echo off
REM Opens your Google Chrome with WayPoint's own profile (C:\WayPoint\chrome_profile)
REM and remote debugging on port 9222, so auto-fill drives this window.
REM Sign in to job sites here once; logins stay. Your normal Chrome profile is untouched.
set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" (
  echo Google Chrome not found. Install it or set CHROME_PATH in backend\.env.
  pause
  exit /b 1
)
start "" "%CHROME%" --remote-debugging-port=9222 --user-data-dir="%~dp0chrome_profile" --no-first-run --no-default-browser-check
