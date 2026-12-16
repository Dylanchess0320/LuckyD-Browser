@echo off
rem LuckyD 69 - manual cycle trigger. Double-click me.
cd /d "%~dp0..\.."
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 scripts\luckyd69\luckyd69.py begin
) else (
  python scripts\luckyd69\luckyd69.py begin
)
echo.
pause
