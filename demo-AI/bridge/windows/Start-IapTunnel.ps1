<#
.SYNOPSIS
  Keep a gcloud IAP tunnel open from Windows Server to the GCP Linux agent VM.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$Instance,
  [string]$Zone = "us-central1-a",
  [int]$LocalPort = 8080,
  [int]$RemotePort = 8080,
  [string]$Project = $env:CLOUDSDK_CORE_PROJECT,
  [switch]$Direct,
  [switch]$AgentOnly,
  [switch]$NoProduct
)

$ErrorActionPreference = "Stop"
$gcloud = Get-Command gcloud -ErrorAction SilentlyContinue
if (-not $gcloud) { throw "gcloud CLI not found. Install Google Cloud SDK for Windows." }

$projArgs = @()
if ($Project) { $projArgs += @("--project", $Project) }

Write-Host "IAP tunnel: 127.0.0.1:$LocalPort -> ${Instance}:$RemotePort (zone $Zone)"
$sshFlags = @("-N", "-T", "-o", "ExitOnForwardFailure=yes", "-o", "BatchMode=yes",
  "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3",
  "-L", "127.0.0.1:${LocalPort}:127.0.0.1:${RemotePort}")
if (-not $AgentOnly -and -not $Direct) {
  $sshFlags += @("-L", "127.0.0.1:3100:127.0.0.1:3100")
  Write-Host "Company console: http://127.0.0.1:3100"
}
while ($true) {
  try {
    if ($Direct) {
      & gcloud compute start-iap-tunnel $Instance $RemotePort `
        --local-host-port="127.0.0.1:$LocalPort" --zone $Zone --quiet @projArgs
    } else {
      & gcloud compute ssh $Instance --zone $Zone --tunnel-through-iap --quiet @projArgs -- @sshFlags
    }
    Write-Warning "Tunnel process exited (code $LASTEXITCODE). Restarting in 5s..."
  } catch {
    Write-Warning "Tunnel exited: $_. Restarting in 5s…"
  }
  Start-Sleep -Seconds 5
}
