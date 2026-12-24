@echo off
chcp 65001 >nul
cd /d "%~dp0pcfileweb"

echo [Start] Launching PC Mobile Drive on http://127.0.0.1:8090 ...
echo [Tip] First run will auto-generate a strong initial password in pcfileweb\initial_password.txt
python server.py
pause
