@echo off
setlocal
cd /d "%~dp0"
python -m personal_butler.butler.cli %*
exit /b %ERRORLEVEL%

