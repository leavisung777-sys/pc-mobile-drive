@echo off
powershell -NoProfile -ExecutionPolicy Bypass -Command "Remove-NetFirewallRule -DisplayName 'PCFileWeb_8090' -ErrorAction SilentlyContinue; New-NetFirewallRule -DisplayName 'PCFileWeb_8090' -Direction Inbound -Protocol TCP -LocalPort 8090 -Action Allow -Profile Any | Format-Table DisplayName, Enabled, Action, Profile"
if %errorlevel% equ 0 (
    echo.
    echo [OK] Firewall port 8090 allowed for ALL profiles (Public + Private + Tailscale)!
) else (
    echo.
    echo [ERROR] Please right-click this file and choose Run as administrator.
)
pause
