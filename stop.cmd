@echo off
setlocal
chcp 65001 >nul
set "PID_JSON=%LOCALAPPDATA%\OkHarness\server.json"
if not exist "%PID_JSON%" (
  echo ok-harness 服务当前未记录运行状态。
  exit /b 0
)
powershell -NoProfile -Command "$j = Get-Content -Raw -Encoding UTF8 '%PID_JSON%' | ConvertFrom-Json; if ($j.pid) { Stop-Process -Id $j.pid -Force -ErrorAction SilentlyContinue; Remove-Item -Force '%PID_JSON%' -ErrorAction SilentlyContinue; Write-Host ('已停止 ok-harness 服务 PID=' + $j.pid) }"
