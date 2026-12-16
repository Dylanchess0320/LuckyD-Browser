@echo off
rem LuckyD 69 - Phase 0 chain: selftest -> baseline -> begin (cycle 1)
rem Each step gates the next via exit codes. Status lands in phase0-status.txt.
cd /d "%~dp0..\.."
set "PY=py -3"
where py >nul 2>nul || set "PY=python"

%PY% scripts\luckyd69\luckyd69.py selftest >nul 2>&1
if errorlevel 1 (
  echo SELFTEST FAILED - open scripts\luckyd69\selftest-report.txt > scripts\luckyd69\phase0-status.txt
  exit /b 1
)
echo SELFTEST OK > scripts\luckyd69\phase0-status.txt

%PY% scripts\luckyd69\luckyd69.py baseline >> scripts\luckyd69\phase0-status.txt 2>&1
if errorlevel 1 (
  echo BASELINE FAILED - see output above >> scripts\luckyd69\phase0-status.txt
  exit /b 1
)

%PY% scripts\luckyd69\luckyd69.py begin >> scripts\luckyd69\phase0-status.txt 2>&1
if errorlevel 1 (
  echo BEGIN REFUSED - see output above >> scripts\luckyd69\phase0-status.txt
  exit /b 1
)
echo PHASE 0 COMPLETE - cycle 1 is open. Point an agent at cycle-prompt.md. >> scripts\luckyd69\phase0-status.txt
exit /b 0
