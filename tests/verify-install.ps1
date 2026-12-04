[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$source = Split-Path -Parent $PSScriptRoot
$tempParent = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).Path.TrimEnd('\')
$test = Join-Path $tempParent ('gptpt-' + [guid]::NewGuid().ToString('N').Substring(0,12))
[void] [IO.Directory]::CreateDirectory($test)
$root = Join-Path $test 'Programs\GPTPowerTool'
$otherRoot = Join-Path $test 'Foreign\GPTPowerTool'
$uninstallLocalAppData = Join-Path $test 'Local'
$state = Join-Path $uninstallLocalAppData 'GPTPowerTool'
[void] [IO.Directory]::CreateDirectory($state)
$sentinel = Join-Path $state 'settings.json'
[IO.File]::WriteAllText($sentinel, '{"retain":true}')
$savedAppData = $env:APPDATA
$env:APPDATA = Join-Path $test 'Roaming'
$shortcut = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\GPT PowerTool (Standalone).lnk'
$windowsPowerShell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'

function Assert-Test([bool]$Ok,[string]$Reason) {
    if (!$Ok) { throw $Reason }
}

function Run-Installer([string]$Name,[string]$Path,[bool]$Success=$true) {
    $trace = Join-Path $test 'command.log'
    $nativePreference = $ErrorActionPreference
    try {
        $ErrorActionPreference='Continue'
        & $windowsPowerShell -NoProfile -NonInteractive -File (Join-Path $source $Name) -InstallRoot $Path > $trace 2>&1
        $code=$LASTEXITCODE
    } finally { $ErrorActionPreference=$nativePreference }
    $result=Get-Content -LiteralPath $trace -Raw
    if (($code -eq 0) -ne $Success) { throw "$Name returned $code (expected success=$Success): $result" }
    return $result
}

try {
    $v=(Get-Content -LiteralPath (Join-Path $source 'VERSION') -Raw).Trim()
    Run-Installer 'install.ps1' $root
    Assert-Test ((Get-Content -LiteralPath (Join-Path $root 'VERSION') -Raw).Trim() -ceq $v) 'Installed VERSION differs.'
    Assert-Test (Test-Path -LiteralPath $shortcut) 'Standalone Start menu shortcut missing.'
    $shell=New-Object -ComObject WScript.Shell
    Assert-Test ($shell.CreateShortcut($shortcut).TargetPath -ieq (Join-Path $root 'GPT PowerTool.cmd')) 'Shortcut target differs.'
    $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if ((Test-Path -LiteralPath (Join-Path $source 'bin\PowerToolTiming.exe')) -or (Test-Path -LiteralPath $compiler)) {
        Assert-Test (Test-Path -LiteralPath (Join-Path $root 'bin\PowerToolTiming.exe')) 'The timing helper was not installed.'
    }
    Assert-Test (Test-Path -LiteralPath (Join-Path $root 'docs\INSTALL_AGENT.md')) 'Installed README agent-guide link is broken.'
    Run-Installer 'install.ps1' $root
    Assert-Test ([IO.File]::ReadAllText($sentinel) -eq '{"retain":true}') 'Reinstall changed independent data.'
    $binaryVersion = & (Join-Path $root 'GPT PowerTool.cmd') --version
    Assert-Test ($LASTEXITCODE -eq 0 -and ($binaryVersion -join ' ') -eq "GPT PowerTool $v") 'Installed launcher version differs.'

    $previousReadme = Join-Path $root 'README.md'
    [IO.File]::WriteAllText($previousReadme, 'Previously installed program.')
    $previousAppData = $env:APPDATA
    $blockedAppData = Join-Path $test 'blocked-roaming'
    [IO.File]::WriteAllText($blockedAppData, 'Cannot create a shortcut below a file.')
    try {
        $env:APPDATA = $blockedAppData
        $rollback = Run-Installer 'install.ps1' $root $false
        Assert-Test ($rollback -match 'CreateDirectory') 'The rollback test did not reach shortcut-directory creation.'
        Assert-Test ([IO.File]::ReadAllText($previousReadme) -eq 'Previously installed program.') 'Failed shortcut setup lost the previous installation.'
    } finally { $env:APPDATA = $previousAppData }

    $mutex = [Threading.Mutex]::new($false,'Local\GPTPowerTool.Standalone')
    $locked = $mutex.WaitOne(0)
    try {
        Assert-Test $locked 'Could not acquire the standalone mutex for the lock test.'
        $held=Run-Installer 'install.ps1' $root $false
        Assert-Test ($held -match 'is running') 'Installer did not decline while GPT PowerTool was active.'
    } finally {
        if ($locked) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }

    $unexpected=Join-Path $root 'user-owned-note.txt'
    [IO.File]::WriteAllText($unexpected,'do not remove this')
    $retained=Run-Installer 'uninstall.ps1' $root $false
    Assert-Test ($retained -match 'Extra file') 'Unknown content was not protected.'
    Assert-Test (Test-Path -LiteralPath $unexpected) 'Unknown content was removed.'
    Remove-Item -LiteralPath $unexpected

    $originalLocalAppData = $env:LOCALAPPDATA
    try {
        $env:LOCALAPPDATA = $uninstallLocalAppData
        Run-Installer 'uninstall.ps1' $root
    } finally { $env:LOCALAPPDATA = $originalLocalAppData }
    Assert-Test (!(Test-Path -LiteralPath $root)) 'Uninstall left the installed directory.'
    Assert-Test (!(Test-Path -LiteralPath $shortcut)) 'Uninstall left its shortcut.'
    Assert-Test ([IO.File]::ReadAllText($sentinel) -eq '{"retain":true}') 'Uninstall changed independent data.'

    [void] [IO.Directory]::CreateDirectory($otherRoot)
    $foreign=Join-Path $otherRoot 'keep.txt'
    [IO.File]::WriteAllText($foreign,'not an installation')
    $refused=Run-Installer 'install.ps1' $otherRoot $false
    Assert-Test ($refused -match 'Not a managed') 'Unknown program directory was not protected.'
    Assert-Test ([IO.File]::ReadAllText($foreign) -eq 'not an installation') 'Unknown program directory was changed.'
    Write-Output 'Installation, Start menu target, reinstall, rollback, running lock, unrecognized directory protection, and uninstall passed.'
} finally {
    $env:APPDATA=$savedAppData
    $resolved=(Resolve-Path -LiteralPath $test).Path
    if ((Split-Path -LiteralPath $resolved) -ine $tempParent -or
        [IO.Path]::GetFileName($resolved) -notmatch '^gptpt-[a-f0-9]{12}$') { throw 'Unexpected installer test cleanup path.' }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
