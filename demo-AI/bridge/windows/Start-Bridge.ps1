<#
.SYNOPSIS
  Production Claude Code bridge for Windows Server → GCP Linux VM agent.

.DESCRIPTION
  Outbound-only: heartbeats, claims work, runs `claude.exe` (Claude Code),
  git commit/push. No Anthropic API. Designed for always-on Windows Server.

.EXAMPLE
  $env:AGENT_URL = "http://127.0.0.1:8080"
  $env:BRIDGE_TOKEN = "…"
  .\Start-Bridge.ps1
#>
[CmdletBinding()]
param(
  [string]$AgentUrl = $(if ($env:AGENT_URL) { $env:AGENT_URL } else { "http://127.0.0.1:8080" }),
  [string]$BridgeToken = $env:BRIDGE_TOKEN,
  [string]$Workspace = $(if ($env:BRIDGE_WORKSPACE) { $env:BRIDGE_WORKSPACE } else { "" }),
  [string]$ClaudeBin = $(if ($env:CLAUDE_BIN) { $env:CLAUDE_BIN } else { "claude" }),
  [string]$Python = $(if ($env:PYTHON_EXE) { $env:PYTHON_EXE } else { "python" }),
  [switch]$DryRun,
  [switch]$KeepAwake
)

$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$BridgePy = Join-Path $Root "bridge\bridge_client.py"
$Req = Join-Path $Root "bridge\requirements.txt"

if (-not $BridgeToken) {
  throw "BRIDGE_TOKEN is required (must match GCP VM /etc/cloudops/env)"
}

if (-not $Workspace) {
  throw "Set BRIDGE_WORKSPACE to the product checkout directory outside the agent repository."
}
$Workspace = (Resolve-Path -LiteralPath $Workspace).Path

# Prevent Windows Server sleep while bridge runs
if ($KeepAwake -or $env:BRIDGE_KEEP_AWAKE -eq "1") {
  & (Join-Path $PSScriptRoot "KeepAwake.ps1") -Enable
}

# Prefer py launcher / python3 on Server
$pyCandidates = @($Python, "py", "python3", "python")
$PythonExe = $null
foreach ($c in $pyCandidates) {
  try {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd) { $PythonExe = $cmd.Source; break }
  } catch {}
}
if (-not $PythonExe) { throw "Python 3.11+ not found. Install from python.org or winget." }

& $PythonExe -c "import httpx"
if ($LASTEXITCODE -ne 0) {
  Write-Host "Installing bridge dependencies..."
  & $PythonExe -m pip install -q -r $Req
  if ($LASTEXITCODE -ne 0) { throw "Bridge dependency installation failed (exit $LASTEXITCODE)." }
}

# Resolve Claude Code CLI (Windows installs often use claude.cmd)
$claudeCmd = Get-Command $ClaudeBin -ErrorAction SilentlyContinue
if (-not $claudeCmd) {
  $guess = @(
    "$env:LOCALAPPDATA\Programs\claude\claude.exe",
    "$env:USERPROFILE\.local\bin\claude.exe",
    "$env:USERPROFILE\AppData\Roaming\npm\claude.cmd",
    "C:\Program Files\Claude\claude.exe"
  ) | Where-Object { Test-Path $_ } | Select-Object -First 1
  if ($guess) { $ClaudeBin = $guess }
}

$env:AGENT_URL = $AgentUrl
$env:BRIDGE_TOKEN = $BridgeToken
$env:BRIDGE_WORKSPACE = $Workspace
$env:CLAUDE_BIN = $ClaudeBin
$env:BRIDGE_REQUIRE_CLAUDE = "1"
$env:BRIDGE_POLL_SECONDS = $(if ($env:BRIDGE_POLL_SECONDS) { $env:BRIDGE_POLL_SECONDS } else { "0.75" })
$env:BRIDGE_HEARTBEAT_SECONDS = $(if ($env:BRIDGE_HEARTBEAT_SECONDS) { $env:BRIDGE_HEARTBEAT_SECONDS } else { "15" })
$Workers = $(if ($env:BRIDGE_WORKERS) { $env:BRIDGE_WORKERS } else { "2" })
$env:BRIDGE_WORKERS = "$Workers"

$argsList = @(
  $BridgePy, "--require-claude",
  "--agent-url", $AgentUrl,
  "--workspace", $Workspace,
  "--claude-bin", $ClaudeBin,
  "--workers", "$Workers",
  "--poll", $env:BRIDGE_POLL_SECONDS
)
if ($DryRun) { $argsList += "--dry-run"; $argsList += "--no-require-claude" }

Write-Host "Claude Code bridge → $AgentUrl"
Write-Host "Workspace: $Workspace"
Write-Host "Claude: $ClaudeBin"
Write-Host "Brain: Claude Code subscription (no Anthropic API)"

& $PythonExe @argsList
exit $LASTEXITCODE
