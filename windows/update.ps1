# Update xrnmoni on this PC from its own hub: update.bat runs this, in the child's account.
#
#   powershell -ExecutionPolicy Bypass -File update.ps1
#
# It asks the hub in config.toml, with this PC's own token, what its Get page offers. If the
# Windows package there is newer than the version here, it downloads that, checks it against the
# SHA-256 the hub lists, unpacks it in a new folder under %TEMP% and runs its install.ps1, which
# keeps the settings and what isn't sent yet. Nothing comes from anywhere but that hub.

[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Windows PowerShell spends more on the bar than on the download
. (Join-Path $PSScriptRoot 'common.ps1')
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Fail([string]$Text) { Write-Host $Text -ForegroundColor Red; exit 1 }
trap {
    Write-Host "The update stopped: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

if (Test-XrnElevated) { Fail "Double-click update.bat in the child's account; don't use Run as administrator." }

$url = "$(Read-XrnConfigValue 'server_url')".TrimEnd('/')
$have = Get-XrnVersion $XrnExtension      # the package's one version: the agent's and the extension's
if (-not $url -or -not $have) { Fail 'xrnmoni is not installed for this user: use the Windows file on the Get page.' }
if (Test-Path -LiteralPath $XrnHubScript) { Fail 'This PC runs the hub too: update it from a newer copy of the folder.' }
# Over plain HTTP anyone on the way could swap the package and the SHA-256 it is checked against.
# What counts as this PC is install.ps1's rule; an https:// address never gets as far as asking.
if ($url -match '^\s*http:' -and -not ([Uri]$url).IsLoopback) {
    Fail "Not updated: $url is plain HTTP, where an update could be swapped on the way. Use the hub's https:// address (install.bat -Reconfigure asks for it)."
}
$token = Read-XrnConfigSecret 'token'
if (-not $token) { Fail 'The token cannot be read by this account: double-click install.bat, beside this file.' }

$files = $null
try {
    $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 30 -MaximumRedirection 0 -Uri "$url/api/downloads" `
        -Headers @{ Authorization = "Bearer $token"; 'X-Xrn-Client' = 'xrnmoni' }
    try { $files = ($r.Content | ConvertFrom-Json).files } catch {}
} catch {
    $code = 0
    if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
    if ($code -eq 401 -or $code -eq 403) { Fail 'The hub refuses this PC''s token: double-click install.bat, beside this file, for a new one.' }
    if ($code -eq 429) { Fail 'The hub refuses this address after too many wrong tokens: wait 15 minutes.' }
    if ($code) { Fail "The hub answered $code. Try again later." }
    Fail "No answer from the hub ($url): check this PC's internet."
}
if ($null -eq $files) { Fail "$url answers, but not as an xrnmoni hub." }
$file = @($files | Where-Object { $_.kind -eq 'Windows' }) | Select-Object -First 1
if (-not $file) { Fail 'The hub has no Windows file: nothing to update from.' }
$there = $null
if ($file.name -match '-(\d+(\.\d+){1,3})\.zip$') { $there = $Matches[1] }
if (-not $there) { Fail "The hub's Windows file ($($file.name)) has no version in its name." }
if (-not (Test-XrnNewer $there $have)) {
    Write-Host "Up to date: xrnmoni $have." -ForegroundColor Green
    exit 0
}

# A link under the hub's own address, never a whole one the list could name.
if ($file.href -notmatch '^downloads/[A-Za-z0-9][A-Za-z0-9._-]*\.zip\?k=[A-Za-z0-9._=-]+$' -or
    $file.sha256 -notmatch '^[0-9a-f]{64}$') { Fail "The hub's list is not one this version understands." }
Write-Host "xrnmoni $have is here, $there on the hub. Downloading $($file.name)..."
$dir = Join-Path ([IO.Path]::GetTempPath()) ('xrnmoni-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
New-Item -ItemType Directory -Path $dir | Out-Null
$code = 1
try {
    $zip = Join-Path $dir 'package.zip'
    Invoke-WebRequest -UseBasicParsing -TimeoutSec 300 -MaximumRedirection 0 -Uri "$url/$($file.href)" -OutFile $zip
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash
    if ($hash -ine $file.sha256) { throw 'the download is not the file the hub lists (its SHA-256 differs). Try again.' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, (Join-Path $dir 'new'))
    $install = Join-Path $dir 'new\xrnmoni-windows\windows\install.ps1'
    if (-not (Test-Path -LiteralPath $install)) { throw 'the package holds no installer.' }
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $install
    $code = $LASTEXITCODE
} finally {
    Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
}
if ($code -ne 0) { Fail 'The update is not finished: see the lines above.' }
Write-Host "`nxrnmoni $there is on this PC." -ForegroundColor Green
Write-Host "The browser takes the new extension by itself within a minute of use: chrome://extensions then says $there."
exit 0
