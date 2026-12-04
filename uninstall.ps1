[CmdletBinding()]
param([string] $InstallRoot, [switch] $NoShortcut)

. (Join-Path $PSScriptRoot 'scripts\install-common.ps1')
$root = Resolve-InstallRoot $InstallRoot
if (!(Test-Path -LiteralPath $root)) {
    Write-Output "GPT PowerTool is not installed at $root."
    return
}
$lock = Enter-CompanionLock
try {
    $null = Assert-OwnedInstall $root
    $parent = Split-Path -LiteralPath $root
    Assert-PlainDirectory $parent
    $quarantine = New-TransactionPath $parent 'removed'
    $shortcut = $null
    if (!$NoShortcut) {
        $link = Get-ShortcutPath
        $target = Join-Path $root 'GPT PowerTool.cmd'
        if ((Test-Path -LiteralPath $link) -and (Get-ShortcutOwner $link) -ieq $target) {
            $shortcut = $link
        }
    }
    # Move the controlled program folder first. Its user data is not stored here.
    Move-Item -LiteralPath $root -Destination $quarantine
    try {
        if ($shortcut) { Remove-Item -LiteralPath $shortcut -Force }
    } catch {
        Move-Item -LiteralPath $quarantine -Destination $root
        throw
    }
    Remove-TransactionDirectory $quarantine $parent
} finally {
    $lock.ReleaseMutex()
    $lock.Dispose()
}
Write-Output "GPT PowerTool programs removed: $root"
Write-Output "User preferences and measurements were kept: $env:LOCALAPPDATA\GPTPowerTool"
