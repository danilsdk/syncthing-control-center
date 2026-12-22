param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('install', 'uninstall')]
    [string] $Action,
    [string] $Python,
    [string] $HomeDir = (Join-Path $env:LOCALAPPDATA 'SCC Device Agent'),
    [ValidatePattern('^[a-z0-9-]{0,32}$')]
    [string] $Instance = ''
)

$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Account = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$Name = "SCC Device Agent $($Account.User.Value)"
if ($Instance) {
    $Name = "$Name $Instance"
}
$Existing = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
if ($Action -eq 'uninstall') {
    if ($Existing) {
        Stop-ScheduledTask -TaskName $Name
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
    }
    return
}

if (-not $Python) {
    $Python = Join-Path $Root '.venv\Scripts\pythonw.exe'
}
$Python = (Resolve-Path $Python).Path
$HomeDir = (Resolve-Path -LiteralPath $HomeDir).Path
$ProfileFile = Join-Path $HomeDir 'profile.json'
if (-not (Test-Path -LiteralPath $ProfileFile -PathType Leaf)) {
    throw 'Claim an invitation before installing the scheduled task.'
}
if ($Existing) {
    Stop-ScheduledTask -TaskName $Name
}

$TaskAction = New-ScheduledTaskAction -Execute $Python -Argument ('-m agent --home "{0}" run' -f $HomeDir) -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $Account.Name
$Principal = New-ScheduledTaskPrincipal -UserId $Account.Name -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $Name -Action $TaskAction -Trigger $Trigger `
    -Principal $Principal -Settings $Settings -Force | Out-Null
Start-ScheduledTask -TaskName $Name
