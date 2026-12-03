param(
    [string]$AvatarId = "",
    [int]$Port = 8010,
    [string]$Model = "musetalk"
)

$ErrorActionPreference = "Stop"
Set-Location -Path (Split-Path -Parent $PSScriptRoot)
if (-not $AvatarId) { $AvatarId = $env:AVATAR_ID }
if (-not $AvatarId) { throw "请通过 -AvatarId 或环境变量 AVATAR_ID 指定已部署的形象 ID" }
if (-not $env:SENSETIME_API_KEY -and -not $env:SENSETIME_KEY_DB) {
    Write-Host "WARN: 未设置 SENSETIME_API_KEY / SENSETIME_KEY_DB，TTS 会失败" -ForegroundColor Yellow
}
$env:PYTHONIOENCODING = "utf-8"
Write-Host "启动鲲语 AI 会议主持：avatar=$AvatarId port=$Port model=$Model" -ForegroundColor Cyan
& ".\.venv\Scripts\python.exe" app.py `
    --transport webrtc `
    --model $Model `
    --avatar_id $AvatarId `
    --listenport $Port
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
