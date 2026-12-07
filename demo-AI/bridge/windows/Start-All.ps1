<#
.SYNOPSIS
  Start the agent-only IAP tunnel and Claude Code bridge.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$Instance,
  [string]$Zone = "us-central1-a",
  [string]$Project = $env:CLOUDSDK_CORE_PROJECT,
  [string]$BridgeToken = $env:BRIDGE_TOKEN,
  [string]$AgentUrl = $(if ($env:AGENT_URL) { $env:AGENT_URL } else { "http://127.0.0.1:8080" })
)

$ErrorActionPreference = "Stop"
if (-not $BridgeToken) { throw "Set BRIDGE_TOKEN" }

$endpoint = [uri]$AgentUrl
if ($endpoint.Scheme -ne "http" -or $endpoint.Host -ne "127.0.0.1" -or
    $endpoint.PathAndQuery -ne "/" -or $endpoint.UserInfo -or $endpoint.Fragment) {
  throw "AgentUrl must be a loopback HTTP origin, for example http://127.0.0.1:8080"
}
if ([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port -contains $endpoint.Port) {
  throw "Port $($endpoint.Port) is already in use. For an existing tunnel use Start-Bridge.ps1."
}
$env:AGENT_URL = $AgentUrl
$env:BRIDGE_TOKEN = $BridgeToken
$env:BRIDGE_KEEP_AWAKE = "1"

$tunnel = Start-Job -ScriptBlock {
  param($Inst, $Z, $Proj, $Script, $Port)
  Remove-Item Env:\BRIDGE_TOKEN -ErrorAction SilentlyContinue
  & $Script -Instance $Inst -Zone $Z -Project $Proj -LocalPort $Port -NoProduct
} -ArgumentList $Instance, $Zone, $Project, (Join-Path $PSScriptRoot "Start-IapTunnel.ps1"), $endpoint.Port

$exitCode = 1
try {
  $deadline = [DateTime]::UtcNow.AddSeconds(60)
  $ready = $false
  do {
    if ($tunnel.State -in @("Failed", "Stopped", "Completed")) { break }
    try {
      $response = Invoke-RestMethod -Uri "$($AgentUrl.TrimEnd('/'))/health" -UseBasicParsing -TimeoutSec 2
      $ready = $response.status -eq "ok" -and $response.brain -eq "claude_code_local"
    } catch { $ready = $false }
    if (-not $ready) { Start-Sleep -Milliseconds 750 }
  } while (-not $ready -and [DateTime]::UtcNow -lt $deadline)
  if (-not $ready) { throw "IAP did not reach the agent in 60 seconds. Check gcloud login, SSH setup, and VM health." }

  $powershell = (Get-Process -Id $PID).Path
  & $powershell -NoProfile -File (Join-Path $PSScriptRoot "Start-Bridge.ps1") -KeepAwake
  $exitCode = $LASTEXITCODE
} finally {
  Stop-Job -Job $tunnel -ErrorAction SilentlyContinue
  Receive-Job -Job $tunnel -ErrorAction Continue
  Remove-Job -Job $tunnel -Force
}
exit $exitCode
