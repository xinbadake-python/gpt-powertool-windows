Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$script:Product = 'GPTPowerTool'
$script:Marker = '.gpt-powertool-install.json'

function Resolve-InstallRoot([string] $Path) {
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is not set.' }
    if (-not $Path) { $Path = Join-Path $env:LOCALAPPDATA 'Programs\GPTPowerTool' }
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $data = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'GPTPowerTool')).TrimEnd('\')
    if ([IO.Path]::GetFileName($full) -ine $script:Product) { throw 'InstallRoot must end in GPTPowerTool.' }
    if ($full -ieq $data -or $full.StartsWith($data + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The user data directory is not an installation target.'
    }
    return $full
}

function Assert-PlainDirectory([string] $Path) {
    $item = Get-Item -LiteralPath $Path -Force
    if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Expected an ordinary directory: $Path"
    }
}

function Get-TreeEntries([string] $Directory, [string] $Prefix = '') {
    foreach ($item in Get-ChildItem -LiteralPath $Directory -Force) {
        $relative = $Prefix + $item.Name
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Refusing linked file or directory: $relative"
        }
        [pscustomobject]@{ Relative = $relative; File = $item }
        if ($item.PSIsContainer) {
            Get-TreeEntries $item.FullName ($relative + '\')
        }
    }
}

function Assert-OwnedInstall([string] $Root) {
    Assert-PlainDirectory $Root
    $marker = Join-Path $Root $script:Marker
    $item = Get-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue
    if (!$item -or $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Not a managed GPT PowerTool installation: $Root"
    }
    $state = Get-Content -LiteralPath $marker -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($state.app -cne $script:Product -or $state.root -ine $Root -or $state.schema -ne 1) {
        throw "The installation marker does not match: $Root"
    }
    $allowed = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    [void] $allowed.Add($script:Marker)
    foreach ($entry in $state.entries) { [void] $allowed.Add([string] $entry) }
    foreach ($entry in Get-TreeEntries $Root) {
        if (!$allowed.Contains($entry.Relative) -and
            $entry.Relative -notmatch '(^|\\)__pycache__(\\[^\\]+\.pyc)?$') {
            throw "Extra file in the program directory: $($entry.Relative). Move it to a safe location before continuing."
        }
    }
    return $state
}

function New-TransactionPath([string] $Parent, [string] $Purpose) {
    $id = [guid]::NewGuid().ToString('N')
    $path = Join-Path $Parent ".gpt-powertool-$Purpose-$id"
    if ((Split-Path -LiteralPath $path) -ine $Parent -or (Test-Path -LiteralPath $path)) {
        throw 'Cannot allocate an installation transaction directory.'
    }
    return $path
}

function Remove-TransactionDirectory([string] $Path, [string] $Parent) {
    if (!(Test-Path -LiteralPath $Path)) { return }
    Assert-PlainDirectory $Path
    $absolute = (Resolve-Path -LiteralPath $Path).Path
    if ((Split-Path -LiteralPath $absolute) -ine $Parent -or
        [IO.Path]::GetFileName($absolute) -notmatch '^\.gpt-powertool-(stage|old|removed)-[a-f0-9]{32}$') {
        throw "Refusing to remove an unexpected directory: $absolute"
    }
    # Check descendants for junctions before doing any recursive removal.
    $null = @(Get-TreeEntries $absolute)
    Remove-Item -LiteralPath $absolute -Recurse -Force
}

function Enter-CompanionLock {
    $mutex = [Threading.Mutex]::new($false, 'Local\GPTPowerTool.Standalone')
    $owned = $false
    try {
        try { $owned = $mutex.WaitOne(0) }
        catch [Threading.AbandonedMutexException] { $owned = $true }
        if (!$owned) {
            throw 'GPT PowerTool is running. Close its control window after saving your work, then retry. Codex is not closed by this script.'
        }
        return $mutex
    } finally {
        if (!$owned) { $mutex.Dispose() }
    }
}

function Get-ShortcutPath {
    return (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\GPT PowerTool (Standalone).lnk')
}

function Get-ShortcutOwner([string] $Path) {
    $shell = New-Object -ComObject WScript.Shell
    try { return $shell.CreateShortcut($Path).TargetPath }
    finally { [void] [Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
}

function Set-CompanionShortcut([string] $Path, [string] $Target, [string] $Root) {
    [void] [IO.Directory]::CreateDirectory((Split-Path -LiteralPath $Path))
    $shell = New-Object -ComObject WScript.Shell
    try {
        $link = $shell.CreateShortcut($Path)
        $link.TargetPath = $Target
        $link.WorkingDirectory = $Root
        $link.Description = 'GPT PowerTool for Windows: local Codex quota, speed and backgrounds'
        $link.Save()
    } finally { [void] [Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
}
