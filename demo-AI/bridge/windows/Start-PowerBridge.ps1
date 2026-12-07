<#
.SYNOPSIS
  POWER MODE Claude Code bridge — parallel workers for max throughput.
#>
[CmdletBinding()]
param(
  [string]$AgentUrl = $(if ($env:AGENT_URL) { $env:AGENT_URL } else { "http://127.0.0.1:8080" }),
  [string]$BridgeToken = $env:BRIDGE_TOKEN,
  [int]$Workers = $(if ($env:BRIDGE_WORKERS) { [int]$env:BRIDGE_WORKERS } else { 2 })
)

$ErrorActionPreference = "Stop"
if (-not $BridgeToken) { throw "BRIDGE_TOKEN required" }

$env:AGENT_URL = $AgentUrl
$env:BRIDGE_TOKEN = $BridgeToken
$env:BRIDGE_WORKERS = "$Workers"
$env:BRIDGE_POLL_SECONDS = "0.5"
$env:BRIDGE_KEEP_AWAKE = "1"
$env:BRIDGE_REQUIRE_CLAUDE = "1"

& "$PSScriptRoot\KeepAwake.ps1" -Enable
& "$PSScriptRoot\Start-Bridge.ps1" -KeepAwake
