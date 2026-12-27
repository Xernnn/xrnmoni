# What xrnmoni is doing on this PC: its logon tasks, processes, settings, whether the hub
# takes its token, the browser bridge, and the end of the log. status.bat runs this.
$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'common.ps1')
# Windows PowerShell 5.1 may still offer only TLS 1.0 to an https:// hub.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Show([string]$Name, [string]$Value, [string]$Color = 'Gray') {
    Write-Host ('  {0,-16}{1}' -f $Name, $Value) -ForegroundColor $Color
}

Write-Host 'Start at logon'
$tasks = @(Get-XrnTasks)
if ($tasks.Count -eq 0) {
    if (Test-Path -LiteralPath $XrnStartup) { Show 'shortcut' $XrnStartup }
    else { Show 'nothing' 'not installed for this user: run install.ps1' 'Red' }
}
foreach ($t in $tasks) {
    $i = $t | Get-ScheduledTaskInfo
    # 0x41301 running, 0 finished fine, 0x41303 not run yet, 0x800710E0 refused (not logged on)
    $color = 'Gray'
    if ($t.State -eq 'Disabled') { $color = 'Yellow' }
    Show $t.TaskName ('{0}; last started {1}, result 0x{2:X}' -f $t.State, $i.LastRunTime, $i.LastTaskResult) $color
}

Write-Host 'Processes'
$procs = @(Get-XrnProcesses)
if (@(Get-XrnProcesses -Role agent).Count -eq 0) { Show 'agent' 'not running' 'Red' }
foreach ($p in $procs) { Show "pid $($p.ProcessId)" ('{0} (since {1})' -f $p.ExecutablePath, $p.CreationDate) }

Write-Host 'Settings'
$hub = Read-XrnConfigValue 'server_url'
$token = Read-XrnConfigSecret 'token'
$check = $null
if ($hub -and $token) {
    # Not just /healthz, which answers anyone: the token itself, as the agent posts with it.
    $check = Test-XrnToken $hub $token (Read-XrnConfigValue 'device')
}
Show 'config' $XrnConfig
Show 'hub' $hub
# The name the hub gives this PC's posts (its token's), when it says; else the config's.
if ($check -and $check.Device) { Show 'device' $check.Device }
else { Show 'device' (Read-XrnConfigValue 'device') }
if ($hub -and -not $token) {
    Show 'token' 'missing, or sealed for another Windows account: double-click install.bat' 'Red'
} elseif ($check) {
    switch ($check.Result) {
        'accepted'      { Show 'token' 'token accepted' 'Green' }
        'refused'       { Show 'token' 'token refused: make a new one on the dashboard (Devices), then double-click install.bat' 'Red' }
        'locked out'    { Show 'token' 'refused for 15 minutes after too many wrong tokens' 'Red' }
        'wrong address' { Show 'token' 'not checked: the hub address answers, but not as an xrnmoni hub' 'Red' }
        default         { Show 'token' 'hub not reachable' 'Yellow' }
    }
}

# How the hub last answered the agent itself (its own network path: proxy, certificates),
# which the check above can't show: the agent writes it beside its spool.
$state = Join-Path $XrnHome 'hub-state.json'
if (Test-Path -LiteralPath $state) {
    try {
        $s = Get-Content -LiteralPath $state -Raw -Encoding UTF8 | ConvertFrom-Json
        $when = [DateTimeOffset]::FromUnixTimeSeconds([int64]$s.at).LocalDateTime.ToString('g')
        switch ($s.hub) {
            'ok'      { Show 'agent posts' "hub ok ($when)" 'Green' }
            'refused' { Show 'agent posts' "hub refused the token, $($s.code) ($when)" 'Red' }
            default   { Show 'agent posts' "hub not reachable from the agent ($when): see the log below" 'Yellow' }
        }
    } catch {
        Show 'agent posts' "unreadable $state" 'Yellow'
    }
} else {
    Show 'agent posts' 'nothing posted yet' 'Yellow'
}

$port = 8129
if (Test-Path -LiteralPath $XrnConfig) {
    $m = Select-String -LiteralPath $XrnConfig -Pattern '^\s*bridge_port\s*=\s*(\d+)' | Select-Object -First 1
    if ($m) { $port = [int]$m.Matches[0].Groups[1].Value }
}
$listen = @(Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
if ($listen.Count -gt 0) { Show 'browser bridge' "127.0.0.1:$port (pid $($listen[0].OwningProcess))" 'Green' }
else { Show 'browser bridge' "nothing listens on 127.0.0.1:$port" 'Red' }

$logFile = Join-Path $XrnLogs 'agent.log'
Write-Host "Last lines of $logFile"
if (Test-Path -LiteralPath $logFile) {
    Get-Content -LiteralPath $logFile -Tail 15 -Encoding UTF8 | ForEach-Object { Write-Host "  $_" }
} else {
    Write-Host '  (no log yet)'
}
exit 0
