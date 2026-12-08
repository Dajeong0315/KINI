[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$checker = Join-Path $PSScriptRoot 'run.ps1'
Write-Host 'Step 1/2: A13 spoken quantity follow-up'
& $checker -Suite followup
Write-Host 'Step 2/2: Original 18 recording regression'
& $checker -Suite legacy
Write-Host 'Both audio suites completed. See their separate Results directories.'
