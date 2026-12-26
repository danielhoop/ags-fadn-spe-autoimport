@echo off
setlocal
cd /d "%~dp0.."
if not "%~1"=="" set "SPE_HTTP_PORT=%~1"
".\.venv\Scripts\python.exe" -m spe_autoimport.http
exit /b %errorlevel%
