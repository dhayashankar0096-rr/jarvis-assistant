@echo off
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*src.hotkey_daemon*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
echo Jarvis background hotkey listener stopped.
pause
