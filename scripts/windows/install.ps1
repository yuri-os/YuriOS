# YuriOS installer for Windows. install.bat runs this; see the comment there.
#
# YuriOS runs on Linux. On Windows it lives in WSL 2, so this script does what a
# Linux user would do by hand, one checked step at a time:
#
#   1. WSL itself      - missing: say so, offer to install it (one UAC prompt,
#                        then one Windows restart, after which this reopens)
#   2. a distribution  - none: offer to install Ubuntu (it asks for a Linux user)
#   3. her copy        - git clone this folder into WSL's own disk (~/YuriOS),
#                        where npm, the venv and her Vault are fast; run from
#                        /mnt/c every one of them crawls across the 9p bridge
#   4. ./install.sh    - inside WSL, with every option given to install.bat
#
# Keep this file ASCII: Windows PowerShell 5.1 reads a script without a BOM in
# the ANSI code page, so one em dash can break the parse on another machine.

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$DefaultDistro = 'Ubuntu'
$LinuxDirName = 'YuriOS'
# Distributions that exist to run something else and are no place for her.
$OtherToolsDistros = '^(docker-desktop(-data)?|rancher-desktop(-data)?|podman-machine.*)$'
# wsl.exe's own messages are UTF-16 unless told otherwise (Linux programs'
# output is passed through untouched either way).
$env:WSL_UTF8 = '1'
$StateDir = Join-Path $env:LOCALAPPDATA 'YuriOS'
$RebootMarker = Join-Path $StateDir 'wsl-installed-at-boot.txt'
$RunOnceKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce'

# --- output and questions -----------------------------------------------------

function Say([string]$Text) { Write-Host ''; Write-Host "==> $Text" -ForegroundColor Cyan }
function Note([string]$Text) { Write-Host "    $Text" }
function Warn([string]$Text) { Write-Host ''; Write-Host "==> $Text" -ForegroundColor Yellow }

function Test-Interactive {
    return (-not [Console]::IsInputRedirected) -and [Environment]::UserInteractive
}

# The console's input mode as we found it. An interactive wsl.exe session
# (Ubuntu's first-run setup, ./install.sh) switches it to VT input and does
# not always switch it back, and in that mode Read-Host can return at once
# with nobody having typed: a question answered "no" by itself, and a
# "press Enter" that closes the window before it can be read.
$ConsoleMode = $null
try {
    Add-Type -Namespace YuriOS -Name ConsoleIn -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int n);
[DllImport("kernel32.dll")] public static extern bool GetConsoleMode(IntPtr h, out uint m);
[DllImport("kernel32.dll")] public static extern bool SetConsoleMode(IntPtr h, uint m);
'@
    [uint32]$mode = 0
    if ([YuriOS.ConsoleIn]::GetConsoleMode([YuriOS.ConsoleIn]::GetStdHandle(-10), [ref]$mode)) {
        $ConsoleMode = $mode
    }
} catch { }

function Restore-Console {
    if ($null -ne $ConsoleMode) {
        [void][YuriOS.ConsoleIn]::SetConsoleMode([YuriOS.ConsoleIn]::GetStdHandle(-10), $ConsoleMode)
    }
    try { $Host.UI.RawUI.FlushInputBuffer() } catch { }
}

function Ask([string]$Question, [bool]$DefaultYes) {
    # Nobody there to answer means no: nothing here is done to a machine
    # whose owner isn't watching.
    if (-not (Test-Interactive)) { Note "$Question -> no (nobody here to answer)"; return $false }
    $hint = if ($DefaultYes) { '[Y/n]' } else { '[y/N]' }
    Restore-Console
    $answer = Read-Host "    $Question $hint"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $DefaultYes }
    return ($answer.Trim() -match '^(y|yes)$')
}

function Test-LaunchedFromExplorer {
    # Double-clicked (or reopened after a restart): the console window closes
    # the moment we exit, taking the last thing we said with it.
    try {
        $me = Get-CimInstance Win32_Process -Filter "ProcessId=$PID"
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($me.ParentProcessId)"
        if (-not $parent) { return $false }
        if ($parent.Name -ne 'cmd.exe') { return ($parent.Name -eq 'explorer.exe') }
        $grand = Get-CimInstance Win32_Process -Filter "ProcessId=$($parent.ParentProcessId)"
        return ($null -ne $grand -and $grand.Name -eq 'explorer.exe')
    } catch {
        return $false
    }
}
$PauseAtEnd = Test-LaunchedFromExplorer

function Finish([int]$Code) {
    if ($PauseAtEnd -and (Test-Interactive)) {
        Write-Host ''
        Restore-Console
        Read-Host 'Press Enter to close this window' | Out-Null
    }
    try { Stop-Transcript | Out-Null } catch { }
    exit $Code
}

# Anything unforeseen still ends with what went wrong on screen, in a window
# that stays open, rather than a console that vanishes mid-install.
trap {
    Write-Host ''
    Write-Host '==> The installer stopped on an unexpected error' -ForegroundColor Red
    Write-Host "    $($_.Exception.Message)"
    Write-Host "    $($_.InvocationInfo.PositionMessage)"
    Write-Host "    A log of this run is in $LogFile"
    Finish 1
}

# A record of what this window said, for when it is gone. Output of the Linux
# side (./install.sh) goes straight to the console and is not in it.
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
$LogFile = Join-Path $StateDir 'install-windows.log'
try { Start-Transcript -Path $LogFile -Append | Out-Null } catch { }

# --- arguments ----------------------------------------------------------------

$Distro = ''
$PassArgs = New-Object System.Collections.Generic.List[string]
$WantHelp = $false
for ($i = 0; $i -lt $args.Count; $i++) {
    $a = [string]$args[$i]
    if ($a -eq '--distro') {
        if ($i + 1 -ge $args.Count) { Write-Host 'Error: --distro needs a name'; Finish 2 }
        $i++; $Distro = [string]$args[$i]
    } elseif ($a -like '--distro=*') {
        $Distro = $a.Substring(9)
    } elseif ($a -in @('-h', '--help', '/?')) {
        $WantHelp = $true
    } else {
        $PassArgs.Add($a)
    }
}

if ($WantHelp) {
    Write-Host @'
Usage: install.bat [--distro NAME] [install.sh options]

Installs YuriOS on Windows. YuriOS runs on Linux, so it lives in WSL 2:
this checks for WSL and offers to install it, installs Ubuntu if there is no
Linux distribution yet, copies YuriOS into it (~/YuriOS) and runs ./install.sh
there. Rerun it any time; every step it has already done is skipped.

  --distro NAME   Install into this WSL distribution instead of the default
                  one (Ubuntu if there is none)

Every other option is passed to ./install.sh:
'@
    $sh = Get-Content -Raw -LiteralPath (Join-Path $RepoRoot 'install.sh')
    $m = [regex]::Match($sh, "(?s)\nOptions:\n(.*?)\nEOF")
    if ($m.Success) { Write-Host $m.Groups[1].Value } else { Write-Host '  (see install.sh)' }
    exit 0
}

# --- WSL ----------------------------------------------------------------------

function Invoke-Wsl([string[]]$Arguments) {
    # wsl.exe with its output captured, never shown. Native stderr through 2>&1
    # is an error record in Windows PowerShell, so 'Stop' must not see it.
    $ErrorActionPreference = 'Continue'
    # Linux programs answer in UTF-8 (a path under C:\Users\Jose with an
    # accent, say); read them as the console's code page and it is mangled.
    $encoding = [Console]::OutputEncoding
    try {
        [Console]::OutputEncoding = [Text.Encoding]::UTF8
        $lines = & wsl.exe @Arguments 2>&1 | ForEach-Object { "$_" }
        $code = $LASTEXITCODE
    } finally {
        [Console]::OutputEncoding = $encoding
    }
    # The inbox wsl.exe ignores WSL_UTF8 and writes UTF-16; drop the NULs.
    $text = (($lines -join "`n") -replace "`0", '').Trim()
    return [pscustomobject]@{ Code = $code; Text = $text }
}

function Test-WslInstalled {
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) { return $false }
    # WslService is the WSL package (what wsl --install puts there today);
    # LxssManager the older Windows feature. Either one is a WSL that runs.
    return [bool](Get-Service -Name WslService, LxssManager -ErrorAction SilentlyContinue)
}

function Get-Distros {
    # The registry, not `wsl --list`: wsl.exe's listing is localized and its
    # encoding varies by version, while these keys have not changed in years.
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
    if (-not (Test-Path $key)) { return @() }
    $root = Get-ItemProperty $key
    $default = if ($root.PSObject.Properties['DefaultDistribution']) { $root.DefaultDistribution } else { '' }
    $found = @()
    foreach ($sub in Get-ChildItem $key) {
        $p = Get-ItemProperty $sub.PSPath
        if (-not $p.PSObject.Properties['DistributionName']) { continue }
        $version = if ($p.PSObject.Properties['Version']) { [int]$p.Version } else { 2 }
        $found += [pscustomobject]@{
            Name = [string]$p.DistributionName
            Version = $version
            Default = ($sub.PSChildName -eq $default)
        }
    }
    return $found
}

function Get-BootTime {
    return (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToString('o')
}

function Test-RestartPending {
    # True between `wsl --install` and the restart it needs: the package is
    # there, but its Virtual Machine Platform is not running yet.
    if (-not (Test-Path $RebootMarker)) { return $false }
    return ((Get-Content -Raw $RebootMarker).Trim() -eq (Get-BootTime))
}

function Show-WslStartFailure([string]$Name, [string]$Text) {
    Warn "WSL could not start $Name"
    if ($Text) { $Text -split "`n" | ForEach-Object { Note $_ } }
    if ($Text -match 'HCS_E_HYPERV_NOT_INSTALLED|0x80370102|Virtual Machine Platform|virtualization|BIOS') {
        Write-Host ''
        Note 'WSL 2 needs hardware virtualization. Turn on "Intel VT-x" / "AMD-V" (sometimes'
        Note 'called SVM or Virtualization Technology) in this PC''s BIOS/UEFI settings,'
        Note 'and make sure "Virtual Machine Platform" is ticked in'
        Note '"Turn Windows features on or off". Then run install.bat again.'
    } elseif ($Text -match 'restart|reboot|0x80370114') {
        Write-Host ''
        Note 'Windows needs to restart to finish installing WSL. Restart, then run install.bat again.'
    }
}

function Install-Wsl {
    Say 'WSL (Windows Subsystem for Linux) is not installed'
    Note 'YuriOS runs on Linux. On Windows it runs inside WSL, the Linux that'
    Note 'Microsoft builds into Windows. Installing it:'
    Note '  - asks for administrator approval once (a UAC prompt)'
    Note '  - downloads WSL from Microsoft'
    Note '  - needs Windows to restart once before it can be used'
    $hyperv = $false; $firmware = $true
    try {
        $hyperv = [bool](Get-CimInstance Win32_ComputerSystem).HypervisorPresent
        $firmware = [bool](Get-CimInstance Win32_Processor | Select-Object -First 1).VirtualizationFirmwareEnabled
    } catch { }
    if (-not $hyperv -and -not $firmware) {
        Write-Host ''
        Note 'Note: hardware virtualization looks switched off in this PC''s BIOS/UEFI.'
        Note 'WSL installs anyway, but it will not start until "Intel VT-x" / "AMD-V"'
        Note '(also called SVM or Virtualization Technology) is turned on there.'
    }
    Write-Host ''
    if (-not (Ask 'Install WSL now?' $true)) {
        Write-Host ''
        Note 'Nothing was changed. To install WSL yourself, open PowerShell as'
        Note 'administrator, run:  wsl --install --no-distribution'
        Note 'restart Windows, then run install.bat again.'
        Finish 1
    }

    Say 'Installing WSL (approve the UAC prompt)'
    try {
        $p = Start-Process -FilePath wsl.exe -ArgumentList '--install', '--no-distribution' `
            -Verb RunAs -Wait -PassThru
    } catch {
        Warn 'WSL was not installed: the administrator prompt was declined or failed'
        Note "$($_.Exception.Message)"
        Note 'Run install.bat again and approve the prompt to continue.'
        Finish 1
    }
    if ($p.ExitCode -ne 0) {
        Warn "wsl --install failed (exit code $($p.ExitCode))"
        Note 'Open PowerShell as administrator and run:  wsl --install --no-distribution'
        Note 'to see what went wrong, then run install.bat again.'
        Finish 1
    }

    New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
    Set-Content -Path $RebootMarker -Value (Get-BootTime)
    # Pick up where we left off after the restart, without the user having
    # to find this folder again. RunOnce executes under cmd.exe, so reject
    # any cmd.exe metacharacters and allowlist forwarded installer flags (MED-16).
    $allowedFlags = @(
        '--desktop', '--no-desktop', '--voice', '--thin', '--no-voice',
        '--forge-local', '--forge-krea2', '--gpu-voice',
        '--web-search', '--no-web-search', '--tray', '--no-tray',
        '--lmstudio-bridge', '--no-lmstudio-bridge',
        '--cpu-torch', '--cuda-torch', '--pinned', '--latest', '--skip-system'
    )
    $cmdUnsafe = '["&|<>%^!;`\r\n]'
    $batPath = Join-Path $RepoRoot 'install.bat'
    $safeRunOnce = ($batPath -notmatch $cmdUnsafe)
    foreach ($a in $PassArgs) {
        if ($allowedFlags -notcontains $a) { $safeRunOnce = $false; break }
    }
    if ($Distro -and ($Distro -notmatch '^[A-Za-z0-9._-]+$')) {
        $safeRunOnce = $false
    }
    if ($safeRunOnce) {
        $command = '"' + $batPath + '"'
        foreach ($a in $PassArgs) { $command += ' ' + $a }
        if ($Distro) { $command += ' --distro ' + $Distro }
        try {
            New-ItemProperty -Path $RunOnceKey -Name 'YuriOS install' -Value $command `
                -PropertyType String -Force | Out-Null
            $resume = 'After the restart this installer opens again by itself and carries on.'
        } catch {
            $resume = "After the restart, run install.bat again (in $RepoRoot) to carry on."
        }
    } else {
        $resume = "After the restart, run install.bat again (in $RepoRoot) to carry on."
    }

    Say 'WSL is installed. Windows needs to restart before it can be used.'
    Note $resume
    Write-Host ''
    if (Ask 'Restart Windows now?' $false) {
        Restart-Computer
        exit 0
    }
    Note 'Restart whenever you are ready.'
    Finish 0
}

function Install-Distro([string]$Name) {
    # Call this as a statement of its own, never inside an expression or an
    # assignment: there wsl.exe's output would become the caller's return
    # value instead of reaching the screen, Ubuntu's setup could not talk to
    # the user, and the "distribution" handed back would be a list of strings.
    Say "Installing $Name into WSL"
    Note "$Name will ask you to create a Linux user name and password. They are"
    Note 'separate from your Windows account; remember the password, because'
    Note 'the installer asks for it (sudo) to install system packages.'
    Note "$Name may ask a question of its own after that (such as whether to share"
    Note 'usage reports); answer it as you like.'
    Note "If $Name then shows a prompt ending in `$, type  exit  and press Enter"
    Note 'to come back here and continue.'
    Write-Host ''
    & wsl.exe --install -d $Name
    $code = $LASTEXITCODE
    Restore-Console
    if (-not (Get-Distros | Where-Object { $_.Name -eq $Name })) {
        Warn "$Name was not installed (wsl --install exit code $code)"
        if (Test-RestartPending) {
            Note 'Windows has not restarted since WSL was installed. Restart, then run install.bat again.'
        } else {
            Note "Try it yourself with:  wsl --install -d $Name"
            Note 'then run install.bat again.'
        }
        Finish 1
    }
}

function Find-Distro {
    # The distribution to use, or $null when there is none yet. Never installs:
    # see Install-Distro for why that has to happen at the top level.
    $all = @(Get-Distros)
    if ($Distro) {
        return @($all | Where-Object { $_.Name -eq $Distro })[0]
    }
    $usable = @($all | Where-Object { $_.Name -notmatch $OtherToolsDistros })
    $pick = @($usable | Where-Object { $_.Default })[0]
    if (-not $pick) { $pick = $usable[0] }
    return $pick
}

$DiskChecked = $false
function Confirm-DiskSpace {
    # Before a first install only: WSL keeps the distribution, and everything
    # installed into it, in a virtual disk on the system drive. Measured on a
    # clean Windows 11: WSL, Ubuntu and the default install took 7.5 GB of C:.
    if ($script:DiskChecked) { return }
    $script:DiskChecked = $true
    $free = (Get-PSDrive -Name ($env:SystemDrive.TrimEnd(':'))).Free / 1GB
    if ($free -ge 12) { return }
    Warn ('Only {0:N1} GB is free on {1}' -f $free, $env:SystemDrive)
    Note 'A Linux distribution and a default YuriOS install take about 8 GB there'
    Note '(the CUDA Torch build about 4 GB more), and the model you choose later'
    Note 'adds its own size. Short of that, it can stop partway with "No space left'
    Note 'on device".'
    if (-not (Ask 'Continue anyway?' $false)) { Finish 1 }
}

function Invoke-In([string]$Name, [string[]]$Command) {
    return Invoke-Wsl (@('-d', $Name, '--exec') + $Command)
}

# --- the steps ----------------------------------------------------------------

Write-Host 'YuriOS installer for Windows'
Note "This folder: $RepoRoot"

if ($RepoRoot -match '^\\\\wsl(\.localhost|\$)\\([^\\]+)\\(.*)$') {
    # Cloned inside WSL already and started from Explorer: install in place.
    $Distro = $Matches[2]
    $LinuxRepo = '/' + ($Matches[3] -replace '\\', '/')
    $InPlace = $true
} else {
    $InPlace = $false
}

$build = [Environment]::OSVersion.Version.Build
if ($build -lt 19041) {
    Warn "This Windows (build $build) is too old for WSL 2"
    Note 'YuriOS needs Windows 10 version 2004 (build 19041) or newer, or Windows 11.'
    Note 'Update Windows, then run install.bat again.'
    Finish 1
}

if (-not (Test-WslInstalled)) { Install-Wsl }
if (Test-RestartPending) {
    Warn 'Windows has not restarted since WSL was installed'
    Note 'WSL cannot start until it does. Restart Windows; this installer reopens by itself afterwards.'
    Finish 1
}

$picked = Find-Distro
if (-not $picked) {
    Confirm-DiskSpace
    $want = if ($Distro) { $Distro } else { $DefaultDistro }
    if ($Distro) {
        Say "There is no WSL distribution called $want"
    } else {
        Say 'WSL has no Linux distribution to install YuriOS into'
        Note "YuriOS installs into $want (about 1.5 GB)."
    }
    Write-Host ''
    if (-not (Ask "Install $want now?" $true)) {
        Note "Nothing was changed. Install one with:  wsl --install -d $want"
        Note 'then run install.bat again.'
        Finish 1
    }
    Install-Distro $want
    $picked = @(Get-Distros | Where-Object { $_.Name -eq $want })[0]
    if (-not $picked) { Warn "No WSL distribution called $want to install into"; Finish 1 }
}
$Name = $picked.Name
Say "Using the WSL distribution $Name"

if ($picked.Version -eq 1) {
    Warn "$Name runs on WSL 1"
    Note 'YuriOS is built and tested on WSL 2, which is faster and runs real Linux.'
    if (Ask "Convert $Name to WSL 2 now? (keeps everything in it; takes a few minutes)" $true) {
        & wsl.exe --set-version $Name 2
        $converted = $LASTEXITCODE
        Restore-Console
        if ($converted -ne 0) { Warn 'The conversion failed; continuing on WSL 1' }
    }
}

$probe = Invoke-In $Name @('true')
if ($probe.Code -ne 0) { Show-WslStartFailure $Name $probe.Text; Finish 1 }
if (Test-Path $RebootMarker) { Remove-Item -Force $RebootMarker -ErrorAction SilentlyContinue }

$home_ = (Invoke-In $Name @('printenv', 'HOME')).Text
if (-not $home_) { Warn "Could not find your home folder in $Name"; Finish 1 }
if (-not $InPlace) { $LinuxRepo = "$home_/$LinuxDirName" }
if ((Invoke-In $Name @('test', '-d', "$LinuxRepo/.venv")).Code -ne 0) { Confirm-DiskSpace }

if (-not $InPlace) {
    $source = (Invoke-In $Name @('wslpath', '-a', '-u', $RepoRoot)).Text
    $exists = (Invoke-In $Name @('test', '-e', $LinuxRepo)).Code -eq 0
    $isCheckout = (Invoke-In $Name @('test', '-f', "$LinuxRepo/install.sh")).Code -eq 0

    if (-not (Invoke-In $Name @('sh', '-c', 'command -v git')).Text) {
        # Ubuntu has git; a minimal distribution may not. Root in your own
        # distribution needs no password (wsl -u root), so no sudo prompt here.
        Say "Installing git in $Name"
        $r = Invoke-Wsl @('-d', $Name, '-u', 'root', '--exec', 'sh', '-c',
            'apt-get update -q && apt-get install -y -q git || dnf install -y git || zypper --non-interactive install git || pacman -Sy --noconfirm git')
        if ($r.Code -ne 0) { Warn "Could not install git in $Name"; Note $r.Text; Finish 1 }
    }

    if (-not $exists) {
        Say "Copying YuriOS into $Name at ~/$LinuxDirName"
        Note 'Linux tools are many times faster on WSL''s own disk than on C:,'
        Note 'so YuriOS installs and runs from there. This folder stays as it is.'
        $r = Invoke-In $Name @('git', '-c', "safe.directory=$source", 'clone', '--quiet', $source, $LinuxRepo)
        if ($r.Code -ne 0) { Warn 'git clone failed'; Note $r.Text; Finish 1 }
        # Later `git pull`s should come from where this folder came from.
        $origin = ''
        if (Get-Command git.exe -ErrorAction SilentlyContinue) {
            $ErrorActionPreference = 'Continue'
            $origin = (& git.exe -C $RepoRoot remote get-url origin 2>$null | Out-String).Trim()
            $ErrorActionPreference = 'Stop'
        }
        if ($origin) {
            Invoke-In $Name @('git', '-C', $LinuxRepo, 'remote', 'set-url', 'origin', $origin) | Out-Null
        }
    } elseif ($isCheckout) {
        Say "Using your YuriOS in $Name at ~/$LinuxDirName"
        # Bring it up to this folder's commit when that is a plain fast-forward
        # (you pulled on Windows and ran this again); otherwise leave it alone.
        $f = Invoke-In $Name @('git', '-c', "safe.directory=$source", '-C', $LinuxRepo, 'fetch', '--quiet', $source, 'HEAD')
        if ($f.Code -eq 0) {
            $m = Invoke-In $Name @('git', '-C', $LinuxRepo, 'merge', '--ff-only', '--quiet', 'FETCH_HEAD')
            if ($m.Code -ne 0) {
                Note 'It has changes this folder does not, so it was left as it is.'
            }
        }
    } else {
        Warn "~/$LinuxDirName in $Name already exists and is not YuriOS"
        Note "Move it aside (in ${Name}: mv ~/$LinuxDirName ~/$LinuxDirName.old), then run install.bat again."
        Finish 1
    }
}

Say "Running ./install.sh in $Name"
Note 'It asks a few questions first, then downloads for a while (several GB).'
Note "When it asks for a password (sudo), type your $Name (Linux) password;"
Note 'nothing shows on screen while you type it.'
$pass = $PassArgs.ToArray()
& wsl.exe -d $Name --cd $LinuxRepo --exec bash ./install.sh @pass
$code = $LASTEXITCODE
Restore-Console
if ($code -ne 0) {
    Warn "./install.sh stopped with exit code $code"
    Note 'The lines above say why. Fix that and run install.bat again: every step'
    Note 'that already finished is kept and skipped.'
    Finish $code
}

$unc = "\\wsl.localhost\$Name" + ($LinuxRepo -replace '/', '\')
Say 'YuriOS is installed'
Note "For a browser sign-in link, open $Name and run in a private terminal:"
Note '  yurios pair --url http://localhost:8768'
Write-Host ''
Note "She lives in WSL ($Name), at $unc"
Note "To manage her, open $Name from the Start menu and use:"
Note '  yurios status | yurios start | yurios stop | yurios restart'
Note "or from Windows:  wsl -d $Name -- ~/.local/bin/yurios status"
Finish 0
