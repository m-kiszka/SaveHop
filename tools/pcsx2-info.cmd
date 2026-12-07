@echo off
rem Runs pcsx2-info.ps1 (in this folder) without requiring a signed script.
rem The script only reads information; it changes nothing.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$code = Get-Content -Raw -Encoding UTF8 -LiteralPath '%~dp0pcsx2-info.ps1'; Invoke-Expression $code"
echo.
pause
