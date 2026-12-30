# Shared by install.ps1, update.ps1, start.ps1, stop.ps1, uninstall.ps1 and status.ps1 (dot-source it).
# Written for Windows PowerShell 5.1, which Windows 10 and 11 ship, and PowerShell 7.
# Everything is per user: nothing here needs an administrator.

$XrnHome      = Join-Path $env:LOCALAPPDATA 'xrnmoni'   # program, venv, logs, spool, hub data
$XrnConfDir   = Join-Path $env:APPDATA 'xrnmoni'
$XrnConfig    = Join-Path $XrnConfDir 'config.toml'
$XrnApp       = Join-Path $XrnHome 'app'                # a copy of agent\, windows\ (and server\)
$XrnVenv      = Join-Path $XrnHome 'venv'
$XrnBin       = Join-Path $XrnHome 'bin'                # xrnmoni-agent.exe, with -UseExe
$XrnLogs      = Join-Path $XrnHome 'logs'
$XrnHubData   = Join-Path $XrnHome 'hub'
$XrnAgentPid  = Join-Path $XrnHome 'agent.pid'
$XrnPythonw   = Join-Path $XrnVenv 'Scripts\pythonw.exe'
$XrnVenvPy    = Join-Path $XrnVenv 'Scripts\python.exe'
$XrnLauncher  = Join-Path $XrnApp 'windows\launcher.py'
$XrnHubScript = Join-Path $XrnApp 'server\xrnmoni.py'
$XrnExe       = Join-Path $XrnBin 'xrnmoni-agent.exe'
$XrnExtension = Join-Path $XrnHome 'extension'          # load this one unpacked in the browser
$XrnAgentTask = 'xrnmoni agent'
$XrnHubTask   = 'xrnmoni hub'
$XrnStartup   = Join-Path ([Environment]::GetFolderPath('Startup')) 'xrnmoni agent.lnk'

function Get-XrnUserId {
    [Security.Principal.WindowsIdentity]::GetCurrent().Name   # PC\name, or AzureAD\Name
}

function Invoke-Native {
    # Run a program and return its exit code and output. Windows PowerShell turns a native
    # program's stderr into errors (fatal under -ErrorAction Stop) once it is redirected, so
    # the preference is relaxed for the call.
    param([string]$Exe, [string[]]$Arguments = @())
    if (-not (Get-Command $Exe -ErrorAction SilentlyContinue)) {
        return [pscustomobject]@{ Code = -1; Output = "$Exe not found" }
    }
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $old
    }
    [pscustomobject]@{ Code = $code; Output = (@($out) -join "`n") }
}

function Test-XrnPath([string]$Text, [string]$Path) {
    $Text -and $Path -and $Text.IndexOf($Path, [StringComparison]::OrdinalIgnoreCase) -ge 0
}

function Get-XrnProcesses {
    # xrnmoni's own processes, and nothing else: the agent is our pythonw running our
    # launcher.py, or our xrnmoni-agent.exe; the hub is a python running our server script.
    # Never "every pythonw.exe": other programs use Python too.
    param([ValidateSet('agent', 'hub', 'all')] [string]$Role = 'all')
    $filter = "Name='pythonw.exe' OR Name='python.exe' OR Name='xrnmoni-agent.exe'"
    foreach ($p in @(Get-CimInstance Win32_Process -Filter $filter -ErrorAction SilentlyContinue)) {
        $cmd = [string]$p.CommandLine
        $exe = [string]$p.ExecutablePath
        $agent = ($exe -and $exe -ieq $XrnExe) -or (Test-XrnPath $cmd $XrnLauncher)
        $hub = Test-XrnPath $cmd $XrnHubScript
        if (($agent -and $Role -ne 'hub') -or ($hub -and $Role -ne 'agent')) { $p }
    }
}

function Test-SameProcess($Proc) {
    # The id still belongs to the process we found (ids are reused after a process ends).
    $now = Get-CimInstance Win32_Process -Filter "ProcessId=$($Proc.ProcessId)" -ErrorAction SilentlyContinue
    $now -and $now.CreationDate -eq $Proc.CreationDate
}

function Stop-XrnProcesses {
    # Stop the agent politely first: taskkill without /f closes its hidden window, and the
    # agent writes its open interval to the spool and exits. Whatever is left after
    # $TimeoutSec, and the hub (which has no window), is ended outright.
    param([ValidateSet('agent', 'hub', 'all')] [string]$Role = 'all', [int]$TimeoutSec = 20)
    $procs = @(Get-XrnProcesses -Role $Role)
    if ($procs.Count -eq 0) { return 0 }
    $polite = @($procs | Where-Object { -not (Test-XrnPath ([string]$_.CommandLine) $XrnHubScript) })
    foreach ($p in $polite) { Invoke-Native 'taskkill.exe' @('/pid', "$($p.ProcessId)") | Out-Null }
    if ($polite.Count -gt 0) {
        $deadline = (Get-Date).AddSeconds($TimeoutSec)
        while ((Get-Date) -lt $deadline -and @($polite | Where-Object { Test-SameProcess $_ }).Count -gt 0) {
            Start-Sleep -Milliseconds 500
        }
    }
    foreach ($p in $procs) {
        if (Test-SameProcess $p) {
            Write-Host "  ending process $($p.ProcessId) ($($p.Name)) outright"
            Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    return $procs.Count
}

function Copy-XrnFolder([string]$From, [string]$To, [string[]]$Options = @()) {
    # Make $To hold what $From holds, file by file (robocopy, part of Windows), trying again for
    # 10 seconds where a file is in use. Deleting $To first and copying anew stopped halfway, with
    # part of the program gone, when an antivirus or another window had something in it open.
    # The copies then lose the "downloaded from the internet" mark that a browser's zip gives
    # every file in it, or Windows would ask about status.bat every time.
    New-Item -ItemType Directory -Force -Path $To | Out-Null
    $r = Invoke-Native 'robocopy.exe' (@($From.TrimEnd('\'), $To.TrimEnd('\'), '/MIR', '/R:5', '/W:2',
        '/NFL', '/NDL', '/NJH', '/NJS', '/NP') + $Options)
    if ($r.Code -lt 0 -or $r.Code -ge 8) {   # below 8 is robocopy's "copied", "nothing to copy" and so on
        $said = @(($r.Output -split "`n") | Where-Object { $_.Trim() } | Select-Object -First 2) -join ' '
        throw "a file in $To could not be replaced. $said"
    }
    Get-ChildItem -LiteralPath $To -Recurse -File -Force | Unblock-File
}

function Get-XrnTasks {
    foreach ($name in @($XrnAgentTask, $XrnHubTask)) {
        Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    }
}

function ConvertTo-TomlString([string]$Text) {
    # A TOML basic string: quote and backslash escaped, control characters as \uXXXX.
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    foreach ($ch in $Text.ToCharArray()) {
        $code = [int]$ch
        if ($ch -eq [char]'"') { [void]$sb.Append('\"') }
        elseif ($ch -eq [char]'\') { [void]$sb.Append('\\') }
        elseif ($code -lt 0x20 -or $code -eq 0x7f) { [void]$sb.Append(('\u{0:X4}' -f $code)) }
        else { [void]$sb.Append($ch) }
    }
    [void]$sb.Append('"')
    $sb.ToString()
}

function Read-XrnConfigValue([string]$Key) {
    # Good enough for the file install.ps1 writes: key = "string" on one line.
    if (-not (Test-Path -LiteralPath $XrnConfig)) { return $null }
    foreach ($line in [IO.File]::ReadAllLines($XrnConfig)) {
        if ($line -match ('^\s*' + [regex]::Escape($Key) + '\s*=\s*"((?:[^"\\]|\\.)*)"')) {
            return [regex]::Unescape($Matches[1])
        }
    }
    $null
}

function Protect-XrnText([string]$Text) {
    # The device token and the bridge secret are written sealed with DPAPI for this Windows
    # account, 'dpapi:' and base64, so opening config.toml in Notepad shows neither. Any
    # program run in this account can still unseal them, as the agent does (agent.py, reveal).
    Add-Type -AssemblyName System.Security
    $sealed = [Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes($Text), $null,
        [Security.Cryptography.DataProtectionScope]::CurrentUser)
    'dpapi:' + [Convert]::ToBase64String($sealed)
}

function Unprotect-XrnText([string]$Text) {
    # What Protect-XrnText sealed, in plain text; plain text (an older config, or one written
    # by hand) as it is; $null when this account can't unseal it.
    if (-not $Text -or -not $Text.StartsWith('dpapi:', [StringComparison]::Ordinal)) { return $Text }
    Add-Type -AssemblyName System.Security
    try {
        $plain = [Security.Cryptography.ProtectedData]::Unprotect([Convert]::FromBase64String($Text.Substring(6)), $null,
            [Security.Cryptography.DataProtectionScope]::CurrentUser)
        return [Text.Encoding]::UTF8.GetString($plain)
    } catch {
        return $null
    }
}

function Read-XrnConfigSecret([string]$Key) {
    # A sealed setting (token, bridge_secret), unsealed: $null if missing or unreadable here.
    Unprotect-XrnText (Read-XrnConfigValue $Key)
}

function Read-XrnConfigArray([string]$Key) {
    # The strings in `key = [...]`, on one line or several; commented-out entries don't count.
    if (-not (Test-Path -LiteralPath $XrnConfig)) { return @() }
    $text = (([IO.File]::ReadAllLines($XrnConfig)) | Where-Object { $_ -notmatch '^\s*#' }) -join "`n"
    $m = [regex]::Match($text, '(?ms)^\s*' + [regex]::Escape($Key) + '\s*=\s*\[(.*?)\]')
    if (-not $m.Success) { return @() }
    foreach ($s in [regex]::Matches($m.Groups[1].Value, '"((?:[^"\\]|\\.)*)"')) { [regex]::Unescape($s.Groups[1].Value) }
}

function Write-XrnConfig($Values) {
    # Write $Values (key -> TOML value text) at the top of config.toml, in place of their old
    # lines, and keep every other line, so settings added by hand survive a reinstall.
    $kept = New-Object System.Collections.Generic.List[string]
    if (Test-Path -LiteralPath $XrnConfig) {
        $inArray = $false
        foreach ($line in [IO.File]::ReadAllLines($XrnConfig)) {
            if ($inArray) { if ($line -match '\]') { $inArray = $false }; continue }
            if ($line -match '^\s*#\s*(Written by windows|Settings below this line)') { continue }
            if ($line -match '^\s*([A-Za-z0-9_-]+)\s*=' -and $Values.Contains($Matches[1])) {
                if ($line -match '=\s*\[' -and $line -notmatch '\]') { $inArray = $true }
                continue
            }
            $kept.Add($line)
        }
    }
    $out = New-Object System.Collections.Generic.List[string]
    $out.Add('# Written by windows\install.ps1; run it again (with -Reconfigure to be asked again) to')
    $out.Add('# change these. Settings below this line, from agent\config.example.toml, are kept.')
    foreach ($k in $Values.Keys) { $out.Add("$k = $($Values[$k])") }
    foreach ($line in $kept) { $out.Add($line) }
    New-Item -ItemType Directory -Force -Path (Split-Path $XrnConfig -Parent) | Out-Null
    # UTF-8 without a byte-order mark: Python's TOML reader refuses one, and Windows
    # PowerShell's Set-Content would write one (or the ANSI code page) instead.
    [IO.File]::WriteAllText($XrnConfig, (($out -join "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
}

function New-XrnSecret {
    $bytes = New-Object byte[] 24
    $rng = New-Object System.Security.Cryptography.RNGCryptoServiceProvider
    $rng.GetBytes($bytes)
    [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

function Get-XrnExtensionId([string]$Folder) {
    # Chrome, Edge and Brave name an extension whose manifest has a "key" after that key,
    # wherever its folder is: SHA-256 of the key (a public key, base64 in the manifest), the
    # first 32 hex digits written with the letters a-p for 0-f. $null if there is no key.
    $manifest = [IO.File]::ReadAllText((Join-Path $Folder 'manifest.json')) | ConvertFrom-Json
    if (-not $manifest.key) { return $null }
    $sha = [Security.Cryptography.SHA256]::Create()
    $hash = $sha.ComputeHash([Convert]::FromBase64String($manifest.key))
    -join ($hash[0..15] | ForEach-Object { [string][char](97 + ($_ -shr 4)) + [char](97 + ($_ -band 15)) })
}

function Get-XrnVersion([string]$Extension) {
    # The version of the package whose extension is in this folder: a release gives the agent and
    # the extension one number, and the exe doesn't show its own. $null when there is none.
    try { ([IO.File]::ReadAllText((Join-Path $Extension 'manifest.json')) | ConvertFrom-Json).version } catch { $null }
}

function Test-XrnNewer([string]$There, [string]$Here) {
    # Whether version $There is newer than $Here: by number, so 1.10.0 is newer than 1.9.0.
    try { return [version]$There -gt [version]$Here } catch { return $false }
}

function Test-XrnToken([string]$Hub, [string]$Token, [string]$Device) {
    # Ask the hub whether it takes this device token: an empty batch posted with it, as the
    # agent posts. .Result is 'accepted' (200 and the hub's own answer), 'refused' (401 or
    # 403: a wrong or revoked token), 'locked out' (429: too many wrong tries from this
    # address), 'wrong address' (an answer that isn't the hub's: a 404, a web page) or
    # 'unreachable' (no answer, or a 5xx: the hub, or the front before it, is down).
    # .Device is the name the hub files this token's posts under, when it says (1.2.2 on).
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $json = ConvertTo-Json -Compress @{ device = $Device; os = 'windows'; events = @() }
    $bytes = [Text.Encoding]::UTF8.GetBytes($json)
    $result = 'unreachable'
    $name = $null
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 15 -Method Post -Uri "$($Hub.TrimEnd('/'))/api/events" `
            -Headers @{ Authorization = "Bearer $Token" } -ContentType 'application/json; charset=utf-8' -Body $bytes
        $reply = $null
        try { $reply = $r.Content | ConvertFrom-Json } catch {}
        if ($reply -and $reply.ok -eq $true) {
            $result = 'accepted'
            $d = $reply.device
            if ($d -is [string] -and $d.Trim() -and $d.Length -le 64 -and $d -notmatch '[\x00-\x1f\x7f]') { $name = $d }
        } else {
            $result = 'wrong address'
        }
    } catch {
        $code = 0
        if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
        if ($code -eq 401 -or $code -eq 403) { $result = 'refused' }
        elseif ($code -eq 429) { $result = 'locked out' }
        elseif ($code -ge 300 -and $code -lt 500) { $result = 'wrong address' }
    }
    [pscustomobject]@{ Result = $result; Device = $name }
}

function Show-XrnToken([string]$Result) {
    # The one line that says how Test-XrnToken went (its .Result).
    switch ($Result) {
        'accepted'      { Write-Host '  token accepted by the hub' -ForegroundColor Green }
        'refused'       { Write-Host '  token refused by the hub' -ForegroundColor Red }
        'locked out'    { Write-Host '  the hub refuses this address for 15 minutes after too many wrong tokens' -ForegroundColor Red }
        'wrong address' { Write-Host '  that address answers, but not as an xrnmoni hub: the Get page on the hub shows its address' -ForegroundColor Red }
        default         { Write-Host '  no answer from the hub: check the address and this PC''s internet' -ForegroundColor Red }
    }
}

function Get-XrnNow {
    [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000   # as the agent writes times
}

function Wait-XrnPost([double]$Since, [int]$TimeoutSec = 60) {
    # Wait until the hub has taken a post from the agent started at $Since: 'ok', from what the
    # agent writes beside its spool (hub-state.json) after each answer. Otherwise 'stopped' (it
    # runs no longer), or once the time is up the hub's last answer to it ('refused',
    # 'unreachable') or 'silent' (it runs, and has posted nothing).
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $last = 'silent'
    $gone = 0
    while ((Get-Date) -lt $deadline) {
        try {
            $s = [IO.File]::ReadAllText((Join-Path $XrnHome 'hub-state.json')) | ConvertFrom-Json
            if ($s.at -ge $Since) {
                if ($s.hub -eq 'ok') { return 'ok' }
                if ($s.hub) { $last = "$($s.hub)" }
            }
        } catch {}   # not there yet, or being replaced
        if (@(Get-XrnProcesses -Role agent).Count -gt 0) { $gone = 0 } else { $gone++ }
        if ($gone -ge 5) { return 'stopped' }
        Start-Sleep -Seconds 1
    }
    return $last
}

function Test-XrnElevated {
    # True when this process was raised with "Run as administrator": an elevated token split
    # off a limited one (TokenElevationTypeFull). In a standard account that runs as the
    # administrator who typed the password, so xrnmoni would be set up for the wrong person.
    # An account with no limited token to give (UAC off) runs everything elevated: not that.
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { return $false }
    try {
        if (-not ('XrnMoni.TokenInfo' -as [type])) {
            Add-Type -Namespace XrnMoni -Name TokenInfo -MemberDefinition @'
[DllImport("advapi32.dll", SetLastError = true)]
public static extern bool GetTokenInformation(IntPtr token, int infoClass, out int info, int length, out int returned);
'@
        }
        $type = 0
        $returned = 0
        # TokenElevationType (18): 1 default (no split token), 2 full (raised), 3 limited
        if ([XrnMoni.TokenInfo]::GetTokenInformation($identity.Token, 18, [ref]$type, 4, [ref]$returned)) {
            return $type -eq 2
        }
    } catch {}
    return $true
}
