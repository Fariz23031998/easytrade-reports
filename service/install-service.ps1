<#
.SYNOPSIS
    Installs the EasyTrade reports web server (uvicorn app.main:app) as a Windows service.

.DESCRIPTION
    Idempotent; safe to re-run after code or requirements changes.
      1. Reuses venv\ if it works. Otherwise finds Python >= 3.10 (or installs it for all
         users from python.org) and (re)creates venv\.
      2. Installs requirements.txt into the venv when it changed since the last install.
      3. Downloads the WinSW service wrapper into service\ if missing.
      4. (Re)registers the service (automatic start, restart on failure) and starts it.
    Service output goes to logs\<ServiceName>.out.log / .err.log.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File service\install-service.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File service\install-service.ps1 -BindHost 0.0.0.0 -Port 8001 -OpenFirewall
#>
[CmdletBinding()]
param(
    [string]$ServiceName = 'EasyTradeReports',
    [string]$DisplayName = 'EasyTrade Reports',
    [string]$BindHost = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$Port = 8001,
    # Installed only when no usable Python (>= 3.10) is found.
    [string]$PythonVersion = '3.13.11',
    [string]$WinSWVersion = '2.12.0',
    # Reinstall requirements even if requirements.txt did not change.
    [switch]$ForceRequirements,
    # Allow inbound TCP on -Port (only useful with a non-loopback -BindHost).
    [switch]$OpenFirewall
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$MinPython = [version]'3.10'
$ProjectDir = Split-Path $PSScriptRoot -Parent
$Requirements = Join-Path $ProjectDir 'requirements.txt'
$VenvDir = Join-Path $ProjectDir 'venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
$RequirementsStamp = Join-Path $VenvDir '.requirements.sha256'
$LogDir = Join-Path $ProjectDir 'logs'
$Wrapper = Join-Path $PSScriptRoot "$ServiceName.exe"
$WrapperXml = Join-Path $PSScriptRoot "$ServiceName.xml"

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "'$Exe $($Arguments -join ' ')' failed with exit code $LASTEXITCODE" }
}

# Returns the real interpreter path if $Exe runs and is >= $MinPython, otherwise $null.
function Test-Python([string]$Exe, [string[]]$PrefixArgs = @()) {
    if (-not $Exe) { return $null }
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $Exe @PrefixArgs -c "import sys, venv; print(sys.executable); print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0 -or @($out).Count -lt 2) { return $null }
        if ([version]$out[1] -lt $MinPython) { return $null }
        return $out[0]
    } catch { return $null }
}

function Find-Python {
    # Machine-wide installs first: the service runs as LocalSystem, not as the current user.
    $candidates = New-Object System.Collections.Generic.List[string]
    foreach ($root in 'HKLM:\SOFTWARE\Python\PythonCore', 'HKLM:\SOFTWARE\WOW6432Node\Python\PythonCore', 'HKCU:\SOFTWARE\Python\PythonCore') {
        Get-ChildItem $root -ErrorAction SilentlyContinue | Sort-Object { try { [version]($_.PSChildName -replace '[^\d.]', '') } catch { [version]'0.0' } } -Descending | ForEach-Object {
            $ip = Get-ItemProperty (Join-Path $_.PSPath 'InstallPath') -ErrorAction SilentlyContinue
            if ($ip.ExecutablePath) { $candidates.Add($ip.ExecutablePath) }
            elseif ($ip.'(default)') { $candidates.Add((Join-Path $ip.'(default)' 'python.exe')) }
        }
    }
    Get-ChildItem "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $candidates.Add($_.FullName) }
    Get-Command python.exe, python3.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike '*\WindowsApps\*' } | ForEach-Object { $candidates.Add($_.Source) }

    foreach ($c in $candidates) {
        $exe = Test-Python $c
        if ($exe) { return $exe }
    }
    $py = Get-Command py.exe -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike '*\WindowsApps\*' } | Select-Object -First 1
    if ($py) { return (Test-Python $py.Source @('-3')) }
    return $null
}

function Install-Python {
    $v = [version]$PythonVersion
    $target = Join-Path $env:ProgramFiles ("Python{0}{1}" -f $v.Major, $v.Minor)
    $url = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-amd64.exe"
    $installer = Join-Path $env:TEMP "python-$PythonVersion-amd64.exe"
    Write-Step "Downloading Python $PythonVersion from $url"
    Invoke-WebRequest $url -OutFile $installer -UseBasicParsing
    Write-Step "Installing Python $PythonVersion to $target (all users)"
    $argLine = "/quiet InstallAllUsers=1 PrependPath=1 Include_launcher=1 Include_test=0 Shortcuts=0 `"TargetDir=$target`""
    $p = Start-Process $installer -ArgumentList $argLine -Wait -PassThru
    Remove-Item $installer -ErrorAction SilentlyContinue
    if ($p.ExitCode -notin 0, 3010) { throw "Python installer failed with exit code $($p.ExitCode)" }
    $exe = Test-Python (Join-Path $target 'python.exe')
    if (-not $exe) { throw "Python was installed but $target\python.exe is not usable" }
    return $exe
}

function Get-ServiceProcessInfo([int]$LocalPort) {
    Get-NetTCPConnection -State Listen -LocalPort $LocalPort -ErrorAction SilentlyContinue | ForEach-Object {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)"
        "PID $($_.OwningProcess): $($proc.CommandLine)"
    } | Select-Object -Unique
}

# --- preconditions -----------------------------------------------------------------------

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an elevated (Administrator) PowerShell.'
}
if (-not (Test-Path (Join-Path $ProjectDir 'app\main.py'))) { throw "app\main.py not found under $ProjectDir" }
if (-not (Test-Path $Requirements)) { throw "requirements.txt not found under $ProjectDir" }
New-Item -ItemType Directory -Force $LogDir | Out-Null

# --- python + venv -----------------------------------------------------------------------

if (Test-Python $VenvPython) {
    Write-Step "Using existing venv: $VenvDir"
} else {
    $basePython = Find-Python
    if ($basePython) { Write-Step "Found Python: $basePython" } else { $basePython = Install-Python }
    if (Test-Path $VenvDir) {
        Write-Step "Existing venv is broken (base Python missing?); recreating"
        Remove-Item $VenvDir -Recurse -Force
    }
    Write-Step "Creating venv: $VenvDir"
    Invoke-Native $basePython @('-m', 'venv', $VenvDir)
    if (-not (Test-Python $VenvPython)) { throw "venv creation failed: $VenvPython is not usable" }
}

# --- requirements ------------------------------------------------------------------------

$reqHash = (Get-FileHash $Requirements -Algorithm SHA256).Hash
$installedHash = if (Test-Path $RequirementsStamp) { (Get-Content $RequirementsStamp -Raw).Trim() } else { '' }
& $VenvPython -c "import uvicorn, fastapi" 2>$null
$importsOk = ($LASTEXITCODE -eq 0)

if ($ForceRequirements -or -not $importsOk -or $reqHash -ne $installedHash) {
    Write-Step 'Installing requirements'
    & $VenvPython -m pip --version *> $null
    if ($LASTEXITCODE -ne 0) { Invoke-Native $VenvPython @('-m', 'ensurepip', '--upgrade') }
    Invoke-Native $VenvPython @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', $Requirements)
    Set-Content $RequirementsStamp $reqHash -Encoding ASCII
} else {
    Write-Step 'Requirements are up to date'
}

# --- service wrapper ---------------------------------------------------------------------

$existing = Get-Service $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Step "Removing existing service $ServiceName"
    if ($existing.Status -ne 'Stopped') { Stop-Service $ServiceName -Force; $existing.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30)) }
    Invoke-Native sc.exe @('delete', $ServiceName) | Out-Null
    for ($i = 0; $i -lt 30 -and (Get-Service $ServiceName -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Seconds 1 }
    if (Get-Service $ServiceName -ErrorAction SilentlyContinue) { throw "Service $ServiceName is still registered; close services.msc and retry" }
}

$busy = Get-ServiceProcessInfo $Port
if ($busy) {
    throw "Port $Port is already in use:`n$($busy -join "`n")`nStop that process or pass -Port <other>."
}

if (-not (Test-Path $Wrapper)) {
    $url = "https://github.com/winsw/winsw/releases/download/v$WinSWVersion/WinSW-x64.exe"
    Write-Step "Downloading WinSW $WinSWVersion"
    Invoke-WebRequest $url -OutFile $Wrapper -UseBasicParsing
}

function X([string]$s) { [Security.SecurityElement]::Escape($s) }
$xml = @"
<service>
  <id>$(X $ServiceName)</id>
  <name>$(X $DisplayName)</name>
  <description>EasyTrade reports web server (http://${BindHost}:$Port), $(X $ProjectDir)</description>
  <executable>$(X $VenvPython)</executable>
  <arguments>-m uvicorn app.main:app --host $(X $BindHost) --port $Port</arguments>
  <workingdirectory>$(X $ProjectDir)</workingdirectory>
  <startmode>Automatic</startmode>
  <stoptimeout>15 sec</stoptimeout>
  <onfailure action="restart" delay="10 sec"/>
  <onfailure action="restart" delay="30 sec"/>
  <onfailure action="restart" delay="60 sec"/>
  <resetfailure>1 hour</resetfailure>
  <env name="PYTHONUNBUFFERED" value="1"/>
  <env name="PYTHONIOENCODING" value="utf-8"/>
  <logpath>$(X $LogDir)</logpath>
  <log mode="roll-by-size">
    <sizeThreshold>10240</sizeThreshold>
    <keepFiles>8</keepFiles>
  </log>
</service>
"@
[IO.File]::WriteAllText($WrapperXml, $xml, (New-Object Text.UTF8Encoding($false)))

Write-Step "Registering service $ServiceName"
Invoke-Native $Wrapper @('install')

if ($OpenFirewall) {
    $ruleName = "$DisplayName (TCP $Port)"
    Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow | Out-Null
    Write-Step "Firewall rule added: $ruleName"
}

# --- start + health check ----------------------------------------------------------------

Write-Step "Starting service $ServiceName"
Start-Service $ServiceName

$probeHost = if ($BindHost -in '0.0.0.0', '::', '*') { '127.0.0.1' } else { $BindHost }
$url = "http://${probeHost}:$Port/"
$ok = $false
for ($i = 0; $i -lt 30 -and -not $ok; $i++) {
    Start-Sleep -Seconds 1
    try { $ok = (Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 5).StatusCode -lt 500 } catch { }
}

$errLog = Join-Path $LogDir "$ServiceName.err.log"
if (-not $ok) {
    if (Test-Path $errLog) { Get-Content $errLog -Tail 30 | Write-Host -ForegroundColor Yellow }
    throw "Service $ServiceName did not respond at $url within 30 s (status: $((Get-Service $ServiceName).Status)). See $errLog"
}

Write-Host ''
Write-Host "$DisplayName is running at http://${BindHost}:$Port/" -ForegroundColor Green
Write-Host "  Logs:      $LogDir\$ServiceName.{out,err,wrapper}.log"
Write-Host "  Manage:    Restart-Service $ServiceName | Stop-Service $ServiceName"
Write-Host "  Uninstall: powershell -ExecutionPolicy Bypass -File `"$PSScriptRoot\uninstall-service.ps1`""
