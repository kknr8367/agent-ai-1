[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$Config)

$ErrorActionPreference = "Stop"
$settings = Get-Content -LiteralPath $Config -Raw | ConvertFrom-Json
$secret = ConvertTo-SecureString $settings.encrypted_token
$handle = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try {
  $env:BRIDGE_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($handle)
} finally {
  [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($handle)
  $secret.Dispose()
}
$env:AGENT_URL = $settings.agent_url
$env:BRIDGE_WORKSPACE = $settings.workspace
if ($settings.qa_enabled) { $env:BRIDGE_QA_ENABLED = $settings.qa_enabled }
if ($settings.qa_python) { $env:BRIDGE_QA_PYTHON = $settings.qa_python }
if ($settings.qa_script) { $env:BRIDGE_TARGET_QA_SCRIPT = $settings.qa_script }
$log = Join-Path (Split-Path -Parent $Config) "bridge.log"
if ((Test-Path -LiteralPath $log) -and (Get-Item -LiteralPath $log).Length -gt 10MB) {
  Move-Item -LiteralPath $log -Destination "$log.previous" -Force
}
$entry = if ($settings.instance) { "Start-All.ps1" } else { "Start-Bridge.ps1" }
$options = if ($settings.instance) {
  @("-Instance", $settings.instance, "-Zone", $settings.zone)
} else { @("-KeepAwake") }
if ($settings.instance -and $settings.project) { $options += @("-Project", $settings.project) }
$powershell = (Get-Process -Id $PID).Path
& $powershell -NoProfile -File (Join-Path $PSScriptRoot $entry) @options *>> $log
exit $LASTEXITCODE
