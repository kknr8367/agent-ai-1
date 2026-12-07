<#
.SYNOPSIS
  Prevent Windows Server idle sleep while the Claude Code bridge runs.
#>
[CmdletBinding()]
param(
  [switch]$Enable,
  [switch]$Disable
)

$ErrorActionPreference = "Stop"

Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class Power {
  public const uint ES_CONTINUOUS = 0x80000000;
  public const uint ES_SYSTEM_REQUIRED = 0x00000001;
  [DllImport("kernel32.dll")]
  public static extern uint SetThreadExecutionState(uint esFlags);
}
"@

if ($Disable) {
  [Power]::SetThreadExecutionState([Power]::ES_CONTINUOUS) | Out-Null
  Write-Host "KeepAwake cleared"
  return
}

$flags = [Power]::ES_CONTINUOUS -bor [Power]::ES_SYSTEM_REQUIRED
if ([Power]::SetThreadExecutionState($flags) -eq 0) {
  Write-Warning "Windows did not grant the keep-awake request."
} else {
  Write-Host "KeepAwake requested for this process; machine power settings unchanged."
}
