# tfam remote side for Windows (EXPERIMENTAL). PowerShell 5.1. tfam.py copies this file and the
# files of an action into the ssh user's folder (mesh-controller\tfam\<net>\<name>\) with scp, then
# runs it through a short -EncodedCommand launcher as a scriptblock (so the execution policy does
# not apply and is never changed). Actions: probe | install | genkey | apply | status | ping.
# Output: key=value lines, like the POSIX scripts. -Sandbox <dir under the user's home>: every path
# under it, no service, no adapter needed (tests).
param(
    [string]$Action, [string]$Net, [string]$Name, [string]$Iface,
    [string]$Stage = '', [string]$Extra = '', [int]$Restart = 0, [string]$Sandbox = ''
)
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

if ($Sandbox) {
    $Root = Join-Path $env:USERPROFILE $Sandbox
    $Prefix = Join-Path $Root 'Program Files\tinc-fam'
    $Conf = Join-Path $Root "ProgramData\tinc-fam\$Net"
} else {
    $Prefix = Join-Path $env:ProgramFiles 'tinc-fam'
    $Conf = Join-Path $env:ProgramData "tinc-fam\$Net"
}
$Tincd = Join-Path $Prefix 'tincd.exe'
$Tinc = Join-Path $Prefix 'tinc.exe'
$Svc = "tinc.$Net"

# Over the mesh, Restart-Service takes the TAP adapter down under our own ssh session: the session dies
# before 'restarted=1' is written and tfam reports "apply failed" though the restart happened (seen
# 2026-12-04). So then the restart runs detached: a one-shot scheduled task as SYSTEM (outside the ssh
# session's job object, which OpenSSH kills when the session ends) restarts the service a few seconds
# after we have answered, and removes itself; tfam checks afterwards that the service runs again.
function OverMesh {
    $c = "$env:SSH_CONNECTION".Split(' ')
    if ($c.Count -lt 3 -or $Sandbox) { return $false }
    $mine = @(Get-NetIPAddress -InterfaceAlias $Iface -ErrorAction SilentlyContinue | ForEach-Object { $_.IPAddress })
    return ($mine -contains $c[2])
}
function Restart-Detached {
    $task = "tfam-restart-$Net"
    $cmd = "Start-Sleep -Seconds 3; Restart-Service -Name '$Svc' -Force; " +
           "Unregister-ScheduledTask -TaskName '$task' -Confirm:`$false"
    $act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -Command `"$cmd`""
    $who = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName $task -Action $act -Principal $who -Force | Out-Null
    Start-ScheduledTask -TaskName $task
}
function Sha([string]$Path) { (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLower() }
function Service { Get-Service -Name $Svc -ErrorAction SilentlyContinue }
function Running {
    if ($Sandbox) { return $false }
    $s = Service
    return [bool]($s -and $s.Status -eq 'Running')
}
# Disconnected on this machine (mesh-node's Disconnect: Stop-Service + StartupType Disabled). A deploy then
# updates files and binary but never starts or restarts the service.
function Disconnected {
    if ($Sandbox) { return $false }
    $s = Service
    return [bool]($s -and $s.StartType -eq 'Disabled')
}
function Tap {
    # The adapter tinc opens: Interface = <name>; it must be a TAP-Windows adapter.
    $a = Get-NetAdapter -Name $Iface -IncludeHidden -ErrorAction SilentlyContinue
    if (-not $a) { return 'missing' }
    if ($a.InterfaceDescription -like 'TAP-Windows*') { return 'present' }
    return "wrong:$($a.InterfaceDescription)"
}
function Lock-Conf {
    # The private key lives here: only SYSTEM and Administrators may read it.
    New-Item -ItemType Directory -Force (Join-Path $Conf 'hosts') | Out-Null
    & icacls.exe $Conf /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' 2>&1 | Out-Null
}
function Rel([string]$Base, [string]$Path) { $Path.Substring($Base.Length + 1).Replace('\', '/') }

switch ($Action) {
'probe' {
    'os=Windows'
    "arch=$env:PROCESSOR_ARCHITECTURE"
    'systemd=0'
    'service=windows'
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($admin) { 'root=1' } else { 'root=0' }
    if ($Sandbox) { "sandbox=$Root" }
    $Cli = Join-Path $Prefix 'tinc.exe'
    if (Test-Path -LiteralPath $Tincd) { "bin=$(Sha $Tincd):$(if (Test-Path -LiteralPath $Cli) { Sha $Cli })" } else { 'bin=-' }
    $pub = Join-Path $Conf 'ed25519_key.pub'
    if ((Test-Path (Join-Path $Conf 'ed25519_key.priv')) -and (Test-Path $pub)) { "key=$((Get-Content -Raw $pub).Trim())" } else { 'key=-' }
    if (Running) { 'running=1' } else { 'running=0' }
    if (Disconnected) { 'disconnected=1' } else { 'disconnected=0' }
    if (Service) { 'svc=1' } else { 'svc=0' }
    "tap=$(Tap)"
    if (Test-Path -LiteralPath $Conf) {
        foreach ($f in @('tinc.conf', 'tinc-up.bat', 'tinc-down.bat')) {
            $p = Join-Path $Conf $f
            if (Test-Path -LiteralPath $p) { "file:$f=$(Sha $p)" }
        }
        Get-ChildItem -File (Join-Path $Conf 'hosts') -ErrorAction SilentlyContinue | ForEach-Object { "file:hosts/$($_.Name)=$(Sha $_.FullName)" }
        $m = Join-Path $Conf '.tfam-managed'
        if (Test-Path $m) { Get-Content $m | ForEach-Object { "managed:$_" } }
    }
}
'install' {
    New-Item -ItemType Directory -Force $Prefix | Out-Null
    $wasRunning = Running
    if ($wasRunning) { Stop-Service -Name $Svc -Force }
    # tinc.exe can be busy for a moment (mesh-node runs it every few seconds): retry the swap, then say so
    $failed = @()
    foreach ($b in 'tincd.exe', 'tinc.exe') {
        $dst = Join-Path $Prefix $b
        Copy-Item -Force (Join-Path $Stage "bin\$b") "$dst.new"
        $done = $false
        for ($i = 0; $i -lt 40 -and -not $done; $i++) {
            try { Move-Item -Force "$dst.new" $dst -ErrorAction Stop; $done = $true } catch { Start-Sleep -Milliseconds 250 }
        }
        if (-not $done) { $failed += $b }
    }
    if ($wasRunning) { Start-Service -Name $Svc }
    if ($failed) { "error=could not replace $($failed -join ', ') (in use for 10 s); the new copy is beside it as .new"; exit 1 }
    "bin=$(Sha $Tincd):$(Sha (Join-Path $Prefix 'tinc.exe'))"
}
'genkey' {
    Lock-Conf
    $tc = Join-Path $Conf 'tinc.conf'
    if (-not (Test-Path $tc)) { [IO.File]::WriteAllText($tc, "Name = $Name`n") }
    if (-not (Test-Path (Join-Path $Conf 'ed25519_key.priv'))) {
        & $Tinc -c $Conf -b generate-ed25519-keys 2>&1 | Out-Null
    }
    $pub = Join-Path $Conf 'ed25519_key.pub'
    if (-not (Test-Path $pub)) {
        $line = Get-Content (Join-Path $Conf "hosts\$Name") -ErrorAction SilentlyContinue |
            Where-Object { $_ -like 'Ed25519PublicKey*' } | Select-Object -Last 1
        if ($line) { [IO.File]::WriteAllText($pub, "$line`n") }
    }
    if (-not (Test-Path $pub)) { 'error=key generation failed'; exit 1 }
    "key=$((Get-Content -Raw $pub).Trim())"
}
'apply' {
    if (-not $Sandbox -and (Tap) -ne 'present') { "error=no TAP-Windows adapter named $Iface ($(Tap))"; exit 1 }
    Lock-Conf
    $src = Join-Path $Stage 'files'
    $changed = 0
    $want = @(Get-ChildItem -Recurse -File $src | ForEach-Object { Rel $src $_.FullName } | Sort-Object)
    foreach ($f in $want) {
        $from = Join-Path $src $f; $to = Join-Path $Conf $f
        if (-not (Test-Path -LiteralPath $to) -or (Sha $from) -ne (Sha $to)) {
            Copy-Item -Force $from "$to.tfam-new"; Move-Item -Force "$to.tfam-new" $to
            $changed++; "wrote=$f"
        }
    }
    $m = Join-Path $Conf '.tfam-managed'
    if (Test-Path $m) {
        foreach ($f in Get-Content $m) {
            $p = Join-Path $Conf $f
            if ($f -and ($want -notcontains $f) -and (Test-Path -LiteralPath $p)) { Remove-Item -Force $p; $changed++; "removed=$f" }
        }
    }
    [IO.File]::WriteAllLines($m, [string[]]$want)
    if ($Sandbox) {
        'service=skipped (sandbox)'; 'restarted=0'
    } elseif (Disconnected) {
        'disconnected=1'; 'restarted=0'
    } elseif (-not (Service)) {
        # tincd.exe without -D installs the service tinc.<net> with these arguments and starts it.
        & $Tincd -n $Net -c $Conf "--logfile=$(Join-Path $Conf 'tinc.log')" 2>&1 | ForEach-Object { "tincd:$_" }
        'restarted=1'
    } elseif ($changed -gt 0 -or $Restart -eq 1 -or -not (Running)) {
        if (OverMesh) { Restart-Detached; 'restarted=1'; 'restart=detached' }
        else { Restart-Service -Name $Svc -Force; 'restarted=1' }
    } else { 'restarted=0' }
    "changed=$changed"
}
'status' {
    if (Running) { 'running=1' } else { 'running=0' }
    & $Tinc -c $Conf dump reachable nodes 2>&1 | ForEach-Object { "node:$_" }
}
'ping' {
    # A reply counts only when the route to that address goes through tinc's adapter: another
    # program's tunnel answers Test-Connection for every address.
    if (-not (Running)) { 'ping:skipped=not running'; break }
    foreach ($ip in ($Extra -split ' ' | Where-Object { $_ })) {
        $via = @(Find-NetRoute -RemoteIPAddress $ip -ErrorAction SilentlyContinue |
            Where-Object { $_.InterfaceAlias } | ForEach-Object InterfaceAlias | Select-Object -Unique)
        if ($via -notcontains $Iface) { "ping:$ip=offvpn"; continue }
        if (Test-Connection -ComputerName $ip -Count 1 -Quiet) { "ping:$ip=ok" } else { "ping:$ip=fail" }
    }
}
default { "error=unknown action $Action"; exit 2 }
}
