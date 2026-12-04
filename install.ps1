[CmdletBinding()]
param([string] $InstallRoot, [switch] $NoShortcut)

. (Join-Path $PSScriptRoot 'scripts\install-common.ps1')
$root = Resolve-InstallRoot $InstallRoot
$source = (Resolve-Path -LiteralPath $PSScriptRoot).Path
if ($source -ieq $root -or $source.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Run install.ps1 from the new download or checkout, not from the installed directory.'
}
$version = (Get-Content -LiteralPath (Join-Path $source 'VERSION') -Raw -Encoding ASCII).Trim()
if ($version -cnotmatch '^\d+\.\d+\.\d+(-[a-z0-9.-]+)?$') { throw 'The package VERSION is invalid.' }

$pythonPrefix = @()
$python = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($python) { $pythonPrefix = @('-3') }
else { $python = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1 }
if (!$python) { throw 'Install Python 3.12 or newer with Tk first.' }
& $python.Source @pythonPrefix -B -c 'import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 12) and sys.maxsize > 2**32 else 1)'
if ($LASTEXITCODE -ne 0) { throw 'The launcher requires 64-bit Python 3.12 or newer with Tk.' }
$node = Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (!$node) { throw 'Install Node.js 22 or newer first.' }
$nodeVersion = (& $node.Source --version).Trim()
if ($LASTEXITCODE -ne 0 -or $nodeVersion -notmatch '^v(\d+)\.' -or [int]$Matches[1] -lt 22) {
    throw 'Install Node.js 22 or newer first.'
}

$shortcut = $null
$shortcutBackup = $null
$shortcutTouched = $false
$target = Join-Path $root 'GPT PowerTool.cmd'
if (!$NoShortcut) {
    $shortcut = Get-ShortcutPath
    if (Test-Path -LiteralPath $shortcut) {
        if ((Get-ShortcutOwner $shortcut) -ine $target) {
            throw 'A different shortcut already uses the standalone Start menu name; it was not overwritten.'
        }
        $shortcutBackup = [IO.File]::ReadAllBytes($shortcut)
    }
}

$lock = Enter-CompanionLock
$stage = $old = $null
$activated = $committed = $false
try {
    if (Test-Path -LiteralPath $root) { $null = Assert-OwnedInstall $root }
    $parent = Split-Path -LiteralPath $root
    [void] [IO.Directory]::CreateDirectory($parent)
    Assert-PlainDirectory $parent
    if ((Resolve-Path -LiteralPath $parent).Path -ine $parent) { throw 'Install parent does not resolve as expected.' }
    $stage = New-TransactionPath $parent 'stage'
    [void] [IO.Directory]::CreateDirectory($stage)

    foreach ($name in 'GPT PowerTool.cmd','VERSION','README.md','THIRD_PARTY_NOTICES.md','build-theme.mjs','uninstall.ps1') {
        Copy-Item -LiteralPath (Join-Path $source $name) -Destination (Join-Path $stage $name)
    }
    [void] [IO.Directory]::CreateDirectory((Join-Path $stage 'scripts'))
    Copy-Item -LiteralPath (Join-Path $source 'scripts\install-common.ps1') -Destination (Join-Path $stage 'scripts\install-common.ps1')
    foreach ($name in 'assets','docs','powertool','styles','vendor') {
        $tree = Join-Path $source $name
        Assert-PlainDirectory $tree
        [void] [IO.Directory]::CreateDirectory((Join-Path $stage $name))
        foreach ($entry in Get-TreeEntries $tree ($name + '\')) {
            if ($entry.Relative -match '(^|\\)__pycache__(\\|$)' -or $entry.Relative -match '\.py[co]$') { continue }
            $destination = Join-Path $stage $entry.Relative
            if ($entry.File.PSIsContainer) { [void] [IO.Directory]::CreateDirectory($destination) }
            else { Copy-Item -LiteralPath $entry.File.FullName -Destination $destination }
        }
    }

    $bin = Join-Path $stage 'bin'
    [void] [IO.Directory]::CreateDirectory($bin)
    $bridge = Join-Path $source 'bin\PowerToolTiming.exe'
    $timing = Join-Path $bin 'PowerToolTiming.exe'
    if (Test-Path -LiteralPath $bridge -PathType Leaf) {
        Copy-Item -LiteralPath $bridge -Destination $timing
    }
    else {
        $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
        if (Test-Path -LiteralPath $compiler -PathType Leaf) {
            & $compiler /nologo /optimize+ /target:exe /reference:System.Web.Extensions.dll "/out:$timing" (Join-Path $stage 'powertool\timing-bridge.cs')
            if ($LASTEXITCODE -ne 0) { throw 'Request timing build failed. Use the release ZIP with the prebuilt helper.' }
        }
        else { Write-Warning 'Continuous request timing was not installed. Use the release ZIP to add it.' }
    }

    # Check only the program and registered native tools. This does not launch
    # Codex, read auth or call the rate-limit endpoint.
    Push-Location $stage
    try {
        & $python.Source @pythonPrefix -B -c 'from powertool import gui, native, windows; native.codex_executable(); windows.installed_executable(); windows.desktop_execution_alias()'
        if ($LASTEXITCODE -ne 0) { throw 'Desktop or CLI preflight failed. Install the Microsoft Store version of Codex and the official Codex CLI.' }
    } finally { Pop-Location }

    $entries = @(Get-TreeEntries $stage | ForEach-Object { $_.Relative })
    @{ app=$script:Product; schema=1; version=$version; root=$root; entries=$entries } |
        ConvertTo-Json -Depth 3 | Set-Content -LiteralPath (Join-Path $stage $script:Marker) -Encoding UTF8
    if (Test-Path -LiteralPath $root) {
        $old = New-TransactionPath $parent 'old'
        Move-Item -LiteralPath $root -Destination $old
    }
    Move-Item -LiteralPath $stage -Destination $root
    $activated = $true
    if ($shortcut) {
        $shortcutTouched = $true
        Set-CompanionShortcut $shortcut $target $root
        if ((Get-ShortcutOwner $shortcut) -ine $target) { throw 'Shortcut target verification failed.' }
    }
    $installed = Assert-OwnedInstall $root
    if ($installed.version -cne $version) { throw 'Installed version verification failed.' }
    $committed = $true
} catch {
    $installError = $_
    # Restore the program first. A shortcut error must not discard a previous install.
    if ($activated) { Move-Item -LiteralPath $root -Destination $stage }
    if ($old -and (Test-Path -LiteralPath $old)) { Move-Item -LiteralPath $old -Destination $root }
    if ($shortcutTouched) {
        if ($null -ne $shortcutBackup) { [IO.File]::WriteAllBytes($shortcut, $shortcutBackup) }
        elseif (Test-Path -LiteralPath $shortcut) { Remove-Item -LiteralPath $shortcut -Force }
    }
    throw $installError
} finally {
    try {
        if ($stage -and (Test-Path -LiteralPath $stage)) { Remove-TransactionDirectory $stage $parent }
        if ($committed -and $old -and (Test-Path -LiteralPath $old)) { Remove-TransactionDirectory $old $parent }
    } finally {
        $lock.ReleaseMutex()
        $lock.Dispose()
    }
}
Write-Output "GPT PowerTool $version installed: $root"
if ($shortcut) { Write-Output "Start menu: GPT PowerTool (Standalone)" }
else { Write-Output "Start: $target" }
