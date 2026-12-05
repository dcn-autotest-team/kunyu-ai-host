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
# 内网服务（150 的 TTS/ASR）必须直连：系统代理（如 FlClash 127.0.0.1:7890）
# 对 192.168.x.x 会返回 502，导致 OmniTTS/ASR 误降级。保留已有条目，只补内网。
$noProxy = @()
if ($env:NO_PROXY) { $noProxy = $env:NO_PROXY.Split(",") }
foreach ($entry in @("192.168.41.150", "192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")) {
    if (-not ($noProxy -contains $entry)) { $noProxy += $entry }
}
$env:NO_PROXY = ($noProxy -join ",")
$env:no_proxy = $env:NO_PROXY
Write-Host "启动鲲语 AI 会议主持：avatar=$AvatarId port=$Port model=$Model" -ForegroundColor Cyan
& ".\.venv\Scripts\python.exe" app.py `
    --transport webrtc `
    --model $Model `
    --avatar_id $AvatarId `
    --listenport $Port
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
