# v2 目前仅支持 macOS / Linux（POSIX flock 与 dev 软链）。
# Windows 不使用本脚本分发：配置、锁与清理必须 fail closed，不能伪装成可用。
$ErrorActionPreference = "Stop"
if ($env:OS -eq "Windows_NT" -or $PSVersionTable.Platform -eq "Win32NT") {
  Write-Error "agent-dev v2 is POSIX-only (macOS/Linux); Windows is not supported. Use a POSIX host."
  exit 2
}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Pack = Join-Path $Root "skills"

node --experimental-strip-types (Join-Path (Join-Path $Pack "scripts") "gen-skill-docs.ts") --check
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$PythonCache = Get-ChildItem -Path $Pack -Recurse -Force | Where-Object { $_.Name -eq "__pycache__" -or $_.Name -match '\.py[cod]$' } | Select-Object -First 1
if ($PythonCache) {
  Write-Error "refuse: Python cache artifacts found under $Pack; remove them before sync"
  exit 1
}

$FlatItems = @("ceo-office","pd-plan","issue","prd","pd-review","review","how","why","recall","orca","tech-spec","issue-split","implement","ai-review","setup-dev","prototype","handoff","shared")

function Sync-Flat($TargetRoot) {
  New-Item -ItemType Directory -Force $TargetRoot | Out-Null
  foreach ($Item in $FlatItems) {
    $Dst = Join-Path $TargetRoot $Item
    if (Test-Path $Dst) { Remove-Item -Recurse -Force $Dst }
    Copy-Item -Recurse (Join-Path $Pack $Item) $Dst
  }
  Write-Host "synced (flat)   -> $TargetRoot"
}

$ClaudeRoot = Join-Path $HOME ".claude"
if (Test-Path $ClaudeRoot) { Sync-Flat (Join-Path $ClaudeRoot "skills") } else { Write-Host "skip: ~/.claude 不存在（宿主未安装）" }
$KimiRoot = Join-Path $HOME ".kimi-code"
if (Test-Path $KimiRoot) { Sync-Flat (Join-Path $KimiRoot "skills") } else { Write-Host "skip: ~/.kimi-code 不存在（宿主未安装）" }
$CodexRoot = Join-Path $HOME ".codex"
if (Test-Path $CodexRoot) { Sync-Flat (Join-Path $CodexRoot "skills") } else { Write-Host "skip: ~/.codex 不存在（宿主未安装）" }

# Grok CLI 只同步 skills。
$GrokRoot = Join-Path $HOME ".grok"
if (Test-Path $GrokRoot) { Sync-Flat (Join-Path $GrokRoot "skills") } else { Write-Host "skip: ~/.grok 不存在（宿主未安装）" }

# Antigravity 当前全局目录；兼容已有旧版 IDE skills 目录。
$GeminiRoot = Join-Path $HOME ".gemini"
$GeminiConfig = Join-Path $GeminiRoot "config"
$AntigravityRoot = Join-Path $GeminiRoot "antigravity"
$AntigravityIde = Join-Path $GeminiRoot "antigravity-ide"
$AntigravityCli = Join-Path $GeminiRoot "antigravity-cli"
if ((Test-Path $GeminiConfig) -or (Test-Path $AntigravityRoot) -or (Test-Path $AntigravityIde) -or (Test-Path $AntigravityCli)) {
  Sync-Flat (Join-Path $GeminiConfig "skills")
} else {
  Write-Host "skip: Antigravity 配置目录不存在（宿主未安装）"
}
if (Test-Path $AntigravityRoot) { Sync-Flat (Join-Path $AntigravityRoot "skills") }

# DeepSeek Harness（DSH）同步 skills。
$DSHRoot = Join-Path $HOME ".dsh"
if ($env:DSH_HOME) { $DSHRoot = $env:DSH_HOME }
if (Test-Path $DSHRoot) { Sync-Flat (Join-Path $DSHRoot "skills") } else { Write-Host "skip: $DSHRoot 不存在（宿主未安装）" }
