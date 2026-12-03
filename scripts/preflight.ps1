param(
    [string]$App = "http://127.0.0.1:8010",
    [string]$TtsHealth = "http://192.168.41.150:8002/health",
    [string]$TtsVoices = "http://192.168.41.150:8002/v1/audio/voices",
    [string]$AsrHealth = "http://192.168.41.150:8001/health",
    [int]$MinFreeGpuMb = 12000,
    [string]$Voice = "zh_female_ref1"
)

$ErrorActionPreference = "Continue"
$fail = 0
function Check($name, $ok, $detail) {
    if ($ok) { Write-Host ("[PASS] {0}  {1}" -f $name, $detail) -ForegroundColor Green }
    else { Write-Host ("[FAIL] {0}  {1}" -f $name, $detail) -ForegroundColor Red; $script:fail++ }
}

Write-Host "== 鲲语上线预检 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ==" -ForegroundColor Cyan

# 1) 应用进程与端口：必须且只能有一个监听者
$listeners = @(Get-NetTCPConnection -LocalPort 8010 -State Listen -ErrorAction SilentlyContinue)
Check "8010 监听" ($listeners.Count -eq 1) ("listeners=" + $listeners.Count)
try {
    $status = Invoke-RestMethod "$App/api/host/status" -TimeoutSec 5
    Check "应用 API" ($status.code -eq 0) ("running=" + $status.data.running + " tts=" + $status.data.tts_backend)
} catch { Check "应用 API" $false $_.Exception.Message }

# 2) 150 TTS（omnitts）
try {
    $h = Invoke-WebRequest $TtsHealth -TimeoutSec 5 -UseBasicParsing
    Check "TTS 服务" ($h.StatusCode -eq 200) $TtsHealth
} catch { Check "TTS 服务" $false $TtsHealth }
try {
    $voices = Invoke-RestMethod $TtsVoices -TimeoutSec 5
    $names = @($voices.voices)
    Check ("TTS 音色 " + $Voice) ($names -contains $Voice) ("available=" + ($names -join ","))
} catch { Check "TTS 音色" $false $_.Exception.Message }

# 3) ASR：150 直连 Qwen3 + 隧道 SenseVoice
try {
    $h = Invoke-WebRequest $AsrHealth -TimeoutSec 5 -UseBasicParsing
    Check "Qwen3-ASR" ($h.StatusCode -eq 200) $AsrHealth
} catch { Check "Qwen3-ASR" $false $AsrHealth }
try {
    $h = Invoke-WebRequest "http://127.0.0.1:18800/healthz" -TimeoutSec 5 -UseBasicParsing
    Check "SenseVoice(隧道)" ($h.StatusCode -eq 200) "127.0.0.1:18800"
} catch { Check "SenseVoice(隧道)" $false "127.0.0.1:18800（先起 ssh -N -L 18800 ...）" }

# 4) GPU 余量
try {
    $mem = & nvidia-smi --query-gpu=memory.total,memory.used --format=csv,noheader,nounits |
        Select-Object -First 1
    $parts = ($mem -split ",") | ForEach-Object { $_.Trim() }
    $free = [int]$parts[0] - [int]$parts[1]
    Check "GPU 显存余量" ($free -ge $MinFreeGpuMb) ("free=${free}MiB, need>=${MinFreeGpuMb}MiB (关掉 ComfyUI/其他占卡进程)")
} catch { Check "GPU 显存余量" $false "nvidia-smi 不可用" }

# 5) 纪要目录可写
$minutes = Join-Path $PSScriptRoot "..\meeting_host\minutes"
try {
    New-Item -ItemType Directory -Path $minutes -Force | Out-Null
    $probe = Join-Path $minutes ".preflight"
    "ok" | Set-Content -Path $probe -Encoding utf8
    Remove-Item $probe -Force
    Check "纪要目录可写" $true $minutes
} catch { Check "纪要目录可写" $false $minutes }

Write-Host ""
if ($fail -eq 0) {
    Write-Host "预检通过：可以按 scripts/start_windows.ps1 -AvatarId a36 -Port 8010 启动演示。" -ForegroundColor Green
    exit 0
} else {
    Write-Host "预检失败 $fail 项：先修复再开场。" -ForegroundColor Red
    exit 1
}
