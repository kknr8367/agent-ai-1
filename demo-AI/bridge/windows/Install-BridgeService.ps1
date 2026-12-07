<#
.SYNOPSIS
  Run the Claude Code worker under the current Windows user, at logon or at boot.

.EXAMPLE
  $env:AGENT_URL = "http://127.0.0.1:8080"
  $env:BRIDGE_TOKEN = "same-as-gcp-vm"
  .\Install-BridgeService.ps1 -Instance cloudops-agent -Project my-project
#>
[CmdletBinding()]
param(
  [string]$TaskName = "CloudOpsClaudeBridge",
  [string]$AgentUrl = $env:AGENT_URL,
  [string]$BridgeToken = $env:BRIDGE_TOKEN,
  [string]$Workspace = $env:BRIDGE_WORKSPACE,
  [string]$Instance = "",
  [string]$Zone = "us-central1-a",
  [string]$Project = $env:CLOUDSDK_CORE_PROJECT,
  [switch]$AtStartup,
  [switch]$Remove
)

$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
if ($TaskName -notmatch '^[A-Za-z0-9_-]+$') { throw "Invalid task name." }
$state = Join-Path $env:LOCALAPPDATA "CloudOps\$TaskName"
$configFile = Join-Path $state "worker.json"
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent()

if ($Remove) {
  Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  Remove-Item -LiteralPath $configFile -ErrorAction SilentlyContinue
  Write-Host "Removed task $TaskName"
  return
}

if (-not $AgentUrl) { $AgentUrl = "http://127.0.0.1:8080" }
if (-not $BridgeToken) { throw "Set BRIDGE_TOKEN" }
if ($AtStartup -and -not $Instance) { throw "Supply -Instance for a worker that starts its own IAP tunnel at boot." }
if (-not $Workspace) { throw "Set BRIDGE_WORKSPACE to the product checkout directory outside the agent repository." }
$Workspace = (Resolve-Path -LiteralPath $Workspace).Path
New-Item -ItemType Directory -Force -Path $state | Out-Null
$encrypted = ConvertTo-SecureString $BridgeToken -AsPlainText -Force | ConvertFrom-SecureString
@{
  encrypted_token = $encrypted; agent_url = $AgentUrl; workspace = $Workspace
  instance = $Instance; zone = $Zone; project = $Project
  qa_enabled = $env:BRIDGE_QA_ENABLED; qa_python = $env:BRIDGE_QA_PYTHON; qa_script = $env:BRIDGE_TARGET_QA_SCRIPT
} | ConvertTo-Json | Set-Content -LiteralPath $configFile -Encoding UTF8

$runner = Join-Path $PSScriptRoot "Run-BridgeTask.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -File `"$runner`" -Config `"$configFile`""
$trigger = if ($AtStartup) { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn -User $user.Name }

$settings = New-ScheduledTaskSettingsSet `
  -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries `
  -StartWhenAvailable `
  -RestartCount 10 `
  -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -MultipleInstances IgnoreNew

$registration = @{
  TaskName = $TaskName; Action = $action; Trigger = $trigger; Settings = $settings; Force = $true
}
if ($AtStartup) {
  $workerCredential = Get-Credential -UserName $user.Name -Message "Password for this dedicated worker account (stored by Windows Task Scheduler)"
  if (-not $workerCredential) { throw "Startup task registration cancelled." }
  $taskAccount = [System.Security.Principal.NTAccount]::new($workerCredential.UserName)
  $taskSid = $taskAccount.Translate([System.Security.Principal.SecurityIdentifier])
  if ($taskSid.Value -ne $user.User.Value) { throw "Use the same account that authenticated Claude Code and encrypted the bridge token." }
  $password = $workerCredential.GetNetworkCredential().Password
  try {
    Register-ScheduledTask @registration -User $user.Name -Password $password -RunLevel Limited | Out-Null
  } finally { Remove-Variable password, workerCredential -ErrorAction SilentlyContinue }
} else {
  $principal = New-ScheduledTaskPrincipal -UserId $user.Name -LogonType Interactive -RunLevel Limited
  Register-ScheduledTask @registration -Principal $principal | Out-Null
}

Start-ScheduledTask -TaskName $TaskName
Write-Host "Installed and started Scheduled Task: $TaskName"
Write-Host "Logs: $state\bridge.log"
if (-not $Instance) { Write-Host "This task expects an existing tunnel to $AgentUrl." }
if (Test-Path -LiteralPath (Join-Path $PSScriptRoot "bridge.env.ps1")) {
  Write-Warning "A legacy plaintext bridge.env.ps1 remains. Rotate its token and remove the old file."
}
