<#
  wsl-lan-expose.ps1 -- publish the front end (WSL2, TCP 5174) to the office LAN.
  Procedure and validation steps: docs/WSL2-LAN-ACCESS.md. Run from an elevated PowerShell:
    powershell -ExecutionPolicy Bypass -File .\wsl-lan-expose.ps1 -Action Check
  Actions:
    Check         Report Windows and WSL versions and which method applies. Changes nothing.
    Mirrored      Windows 11 22H2+: mirrored networking + firewall rules.
    PortProxy     Older Windows: portproxy + firewall rule.
    Boot          Start WSL and, in NAT mode, refresh the portproxy. Used by the scheduled task.
    RegisterTask  Copy this script to ProgramData and run -Action Boot at startup.
    Status        Show what is in effect. Changes nothing.
    Remove        Undo the firewall rules, portproxy, and scheduled task.
  Only TCP 5174 is opened, on every network profile, so a network Windows treats as Public needs no
  profile change. The Windows Firewall rule is limited to the local subnet. The Hyper-V rule has no
  source filter. Do not open 8250: the UI proxies /api to the BFF locally.
  -Distro names the WSL distro; without it, the default distro is used. -NoStoredPassword registers
  the task without saving a password, for when none can be typed, such as over SSH.
#>
param(
  [Parameter(Mandatory=$true)]
  [ValidateSet('Check','Mirrored','PortProxy','Boot','RegisterTask','Status','Remove')]
  [string]$Action,
  [string]$Distro = '',
  [int]$Port = 5174,
  [switch]$NoStoredPassword
)
$ErrorActionPreference = 'Stop'
$WslCreatorId = '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
$RuleName     = "FrontEnd-LAN-$Port"
$TaskName     = 'FrontEnd-WSL-LAN'
$InstallDir   = Join-Path $env:ProgramData 'FrontEndLan'
$WslConfig    = Join-Path $env:USERPROFILE '.wslconfig'
$DistroArgs   = @(); if ($Distro) { $DistroArgs = @('-d', $Distro) }

function Assert-Admin {
  $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
  if (-not $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this from an elevated (Run as administrator) PowerShell.'
  }
}

function Set-IniValue([string]$Path, [string]$Section, [string]$Key, [string]$Value) {
  $lines = @(); if (Test-Path $Path) { $lines = @(Get-Content $Path) }
  $out = New-Object System.Collections.ArrayList
  $inSection = $false; $sectionSeen = $false; $done = $false
  foreach ($l in $lines) {
    if ($l -match '^\s*\[(.+)\]\s*$') {
      if ($inSection -and -not $done) { [void]$out.Add("$Key=$Value"); $done = $true }
      $inSection = ($Matches[1] -eq $Section)
      if ($inSection) { $sectionSeen = $true }
    } elseif ($inSection -and $l -match "^\s*$Key\s*=") {
      [void]$out.Add("$Key=$Value"); $done = $true; continue
    }
    [void]$out.Add($l)
  }
  if (-not $done) {
    if (-not $sectionSeen) { [void]$out.Add("[$Section]") }
    [void]$out.Add("$Key=$Value")
  }
  Set-Content -Path $Path -Value $out -Encoding ASCII
}

function Set-FirewallRule {
  if (-not (Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Action Allow -Protocol TCP `
      -LocalPort $Port -RemoteAddress LocalSubnet | Out-Null
    Write-Host "Windows Firewall: allowed TCP $Port from the local subnet."
  } else { Write-Host "Windows Firewall: rule already present." }
}

function Test-MirroredConfigured {
  if (-not (Test-Path $WslConfig)) { return $false }
  return [bool](Select-String -Path $WslConfig -Pattern '^\s*networkingMode\s*=\s*mirrored' -Quiet)
}

function Remove-PortProxy {
  # Windows PowerShell 5.1 turns a native command's redirected stderr into a terminating error under 'Stop'.
  $ErrorActionPreference = 'Continue'
  & netsh interface portproxy delete v4tov4 listenport=$Port listenaddress=0.0.0.0 2>$null | Out-Null
}

function Update-PortProxy {
  $raw = (& wsl.exe @DistroArgs hostname -I) -join ' '
  $ip = ($raw -split '\s+' | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1)
  if (-not $ip) { throw "Could not read the WSL address from distro '$Distro'. Got: '$raw'" }
  Set-Service -Name iphlpsvc -StartupType Automatic
  Start-Service -Name iphlpsvc
  Remove-PortProxy
  & netsh interface portproxy add v4tov4 listenport=$Port listenaddress=0.0.0.0 connectport=$Port connectaddress=$ip | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "netsh portproxy add failed (exit $LASTEXITCODE)" }
  Write-Host "Portproxy: 0.0.0.0:$Port -> ${ip}:$Port"
}

switch ($Action) {
  'Check' {
    $build = [Environment]::OSVersion.Version.Build
    Write-Host "Windows build: $build"
    & wsl.exe --version
    & wsl.exe -l -v
    if ($build -ge 22621) { Write-Host "RESULT: use -Action Mirrored (Windows 11 22H2 or later)." }
    else { Write-Host "RESULT: use -Action PortProxy (older than Windows 11 22H2)." }
  }
  'Mirrored' {
    Assert-Admin
    if ([Environment]::OSVersion.Version.Build -lt 22621) { throw 'Mirrored mode needs Windows 11 22H2 or later. Use -Action PortProxy.' }
    if (Test-Path $WslConfig) { Copy-Item $WslConfig "$WslConfig.bak-$(Get-Date -Format yyyyMMddHHmmss)" }
    Set-IniValue $WslConfig 'wsl2' 'networkingMode' 'mirrored'
    Set-IniValue $WslConfig 'wsl2' 'vmIdleTimeout' '-1'
    Set-IniValue $WslConfig 'general' 'instanceIdleTimeout' '-1'
    if (-not (Get-NetFirewallHyperVRule -Name $RuleName -ErrorAction SilentlyContinue)) {
      New-NetFirewallHyperVRule -Name $RuleName -DisplayName $RuleName -Direction Inbound `
        -VMCreatorId $WslCreatorId -Protocol TCP -LocalPorts $Port | Out-Null
      Write-Host "Hyper-V firewall: allowed TCP $Port into WSL."
    } else { Write-Host "Hyper-V firewall: rule already present." }
    Set-FirewallRule
    & wsl.exe --shutdown
    Start-Sleep -Seconds 8
    & wsl.exe @DistroArgs -e /bin/true
    if ($LASTEXITCODE -ne 0) { throw "Could not start distro '$Distro' (exit $LASTEXITCODE)" }
    Write-Host 'Done. Now run the validation in docs/WSL2-LAN-ACCESS.md.'
  }
  'PortProxy' {
    Assert-Admin
    if (Test-Path $WslConfig) { Copy-Item $WslConfig "$WslConfig.bak-$(Get-Date -Format yyyyMMddHHmmss)" }
    Set-IniValue $WslConfig 'wsl2' 'vmIdleTimeout' '-1'
    Set-IniValue $WslConfig 'general' 'instanceIdleTimeout' '-1'
    & wsl.exe --shutdown
    Start-Sleep -Seconds 8
    & wsl.exe @DistroArgs -e /bin/true
    if ($LASTEXITCODE -ne 0) { throw "Could not start distro '$Distro' (exit $LASTEXITCODE)" }
    Update-PortProxy
    Set-FirewallRule
    Write-Host 'Done. The WSL address can change: run -Action RegisterTask, then validate.'
  }
  'Boot' {
    & wsl.exe @DistroArgs -e /bin/true
    if (-not (Test-MirroredConfigured)) { Update-PortProxy }
  }
  'RegisterTask' {
    Assert-Admin
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    $dest = Join-Path $InstallDir 'wsl-lan-expose.ps1'
    Copy-Item $PSCommandPath $dest -Force
    $bootArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$dest`" -Action Boot -Port $Port"
    if ($Distro) { $bootArgs += " -Distro `"$Distro`"" }
    $act  = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $bootArgs
    $trg  = New-ScheduledTaskTrigger -AtStartup
    $me   = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    if ($NoStoredPassword) {
      $prn = New-ScheduledTaskPrincipal -UserId $me -LogonType S4U -RunLevel Highest
      Register-ScheduledTask -TaskName $TaskName -Action $act -Trigger $trg -Principal $prn -Force | Out-Null
    } else {
      $cred = Get-Credential -UserName $me -Message 'The account that owns the WSL distro'
      Register-ScheduledTask -TaskName $TaskName -Action $act -Trigger $trg -RunLevel Highest `
        -User $cred.UserName -Password $cred.GetNetworkCredential().Password -Force | Out-Null
    }
    Write-Host "Task '$TaskName' runs at startup, whether or not anyone signs in."
  }
  'Status' {
    Write-Host "--- .wslconfig"; if (Test-Path $WslConfig) { Get-Content $WslConfig } else { Write-Host '(none)' }
    Write-Host "--- portproxy"; & netsh interface portproxy show v4tov4
    Write-Host "--- firewall"; Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Select-Object DisplayName,Enabled,Action | Format-Table
    Write-Host "--- task"; Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Select-Object TaskName,State | Format-Table
    Write-Host "--- this PC's addresses"; Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notmatch '^(127|169\.254)\.' } | Select-Object InterfaceAlias,IPAddress | Format-Table
    Write-Host "--- local test"; Test-NetConnection -ComputerName localhost -Port $Port | Select-Object ComputerName,RemotePort,TcpTestSucceeded | Format-Table
  }
  'Remove' {
    Assert-Admin
    Remove-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
    if (Get-Command Remove-NetFirewallHyperVRule -ErrorAction SilentlyContinue) { Remove-NetFirewallHyperVRule -Name $RuleName -ErrorAction SilentlyContinue }
    Remove-PortProxy
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host 'Removed the rules, portproxy, and task. .wslconfig is unchanged; backups are beside it.'
  }
}
