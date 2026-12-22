<#
.SYNOPSIS
    Stops and removes the EasyTrade reports Windows service. The venv, logs and data are kept.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File service\uninstall-service.ps1
#>
[CmdletBinding()]
param(
    [string]$ServiceName = 'EasyTradeReports',
    [string]$DisplayName = 'EasyTrade Reports'
)

$ErrorActionPreference = 'Stop'

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an elevated (Administrator) PowerShell.'
}

$svc = Get-Service $ServiceName -ErrorAction SilentlyContinue
if (-not $svc) {
    Write-Host "Service $ServiceName is not installed."
} else {
    if ($svc.Status -ne 'Stopped') {
        Write-Host "Stopping $ServiceName"
        Stop-Service $ServiceName -Force
        $svc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
    }
    & sc.exe delete $ServiceName | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "sc.exe delete $ServiceName failed with exit code $LASTEXITCODE" }
    for ($i = 0; $i -lt 30 -and (Get-Service $ServiceName -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Seconds 1 }
    Write-Host "Service $ServiceName removed."
}

Get-NetFirewallRule -DisplayName "$DisplayName (TCP *)" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
Remove-Item (Join-Path $PSScriptRoot "$ServiceName.xml") -ErrorAction SilentlyContinue
