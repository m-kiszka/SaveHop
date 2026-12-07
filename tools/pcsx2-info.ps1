<#
.SYNOPSIS
    Collects information about a PCSX2 installation and its save folders, for savehop.
.DESCRIPTION
    Read-only: it changes nothing on the machine. The report is written to pcsx2-info.txt
    on the Desktop and printed to the console.
    Run by double-clicking pcsx2-info.cmd (keep both files in the same folder).
#>

$ErrorActionPreference = 'SilentlyContinue'
$report = New-Object System.Collections.Generic.List[string]
function Add-Line([string]$Text = '') { $report.Add($Text) }
function Add-Section([string]$Title) { Add-Line ''; Add-Line "=== $Title ===" }
function Write-Progress-Note([string]$Text) { Write-Host "... $Text" -ForegroundColor DarkGray }

function Format-Entry($Item) {
    if ($Item.PSIsContainer) {
        $files = Get-ChildItem -LiteralPath $Item.FullName -Recurse -File -Force
        $size = ($files | Measure-Object Length -Sum).Sum
        "  [dir]  {0}  ({1} files, {2} bytes, modified {3:yyyy-MM-dd HH:mm})" -f $Item.Name, @($files).Count, [long]$size, $Item.LastWriteTime
    } else {
        "  [file] {0}  ({1} bytes, modified {2:yyyy-MM-dd HH:mm})" -f $Item.Name, $Item.Length, $Item.LastWriteTime
    }
}

function Get-IniSections([string]$Path, [string[]]$Sections) {
    $current = ''
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($line in (Get-Content -LiteralPath $Path -Encoding UTF8)) {
        if ($line -match '^\s*\[(.+)\]\s*$') { $current = $Matches[1]; continue }
        if ($Sections -contains $current -and $line.Trim()) { $lines.Add("  [$current] $($line.Trim())") }
    }
    return $lines
}

function Get-IniValue([string]$Path, [string]$Section, [string]$Key) {
    $current = ''
    foreach ($line in (Get-Content -LiteralPath $Path -Encoding UTF8)) {
        if ($line -match '^\s*\[(.+)\]\s*$') { $current = $Matches[1]; continue }
        if ($current -eq $Section -and $line -match "^\s*$([regex]::Escape($Key))\s*=\s*(.*)$") { return $Matches[1].Trim().Trim('"') }
    }
    return $null
}

$fixedDrives = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object { "$($_.DeviceID)\" }
$skipPattern = '\\(Windows|\$Recycle\.Bin|System Volume Information|ProgramData\\Microsoft)\\'

# ------------------------------------------------------------------ system
Add-Line "pcsx2-info report for savehop"
Add-Section 'System'
Add-Line "Date: $(Get-Date -Format s)"
Add-Line "OS: $((Get-CimInstance Win32_OperatingSystem).Caption) $([Environment]::OSVersion.Version)"
Add-Line "PowerShell: $($PSVersionTable.PSVersion)"
$documents = [Environment]::GetFolderPath('MyDocuments')
Add-Line "Documents folder: $documents"
Add-Line "USERPROFILE: $env:USERPROFILE"
Add-Line "LOCALAPPDATA: $env:LOCALAPPDATA"
Add-Line "APPDATA: $env:APPDATA"
Add-Line "Fixed drives: $($fixedDrives -join ', ')"
foreach ($name in 'python', 'py', 'python3') {
    $cmd = Get-Command $name -CommandType Application | Select-Object -First 1
    if ($cmd) {
        $version = (& $cmd.Source --version 2>&1 | Out-String).Trim()
        Add-Line "Python '$name': $version  ($($cmd.Source))"
    } else {
        Add-Line "Python '$name': not found"
    }
}

# ------------------------------------------------------------------ installations
Write-Progress-Note 'Looking for PCSX2 installations'
Add-Section 'PCSX2 installations'
$exeDirs = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)

$uninstallKeys = @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
Get-ItemProperty $uninstallKeys | Where-Object { $_.DisplayName -match 'PCSX2' } | ForEach-Object {
    Add-Line "Registry: $($_.DisplayName) $($_.DisplayVersion) -> $($_.InstallLocation)"
    if ($_.InstallLocation) { [void]$exeDirs.Add($_.InstallLocation.TrimEnd('\')) }
}

foreach ($dir in "$env:ProgramFiles\PCSX2", "${env:ProgramFiles(x86)}\PCSX2", "$env:LOCALAPPDATA\Programs\PCSX2") {
    if (Test-Path -LiteralPath $dir) { [void]$exeDirs.Add($dir) }
}

$shell = New-Object -ComObject WScript.Shell
$shortcutRoots = @(
    [Environment]::GetFolderPath('StartMenu'), [Environment]::GetFolderPath('CommonStartMenu'),
    [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('CommonDesktopDirectory')
) | Where-Object { $_ }
Get-ChildItem -LiteralPath $shortcutRoots -Recurse -Filter '*.lnk' | Where-Object { $_.Name -match 'pcsx2' } | ForEach-Object {
    $target = $shell.CreateShortcut($_.FullName).TargetPath
    Add-Line "Shortcut: $($_.FullName) -> $target"
    if ($target) { [void]$exeDirs.Add((Split-Path -Parent $target)) }
}

Get-Process | Where-Object { $_.Name -match 'pcsx2' } | ForEach-Object {
    Add-Line "Running now: $($_.Path)"
    if ($_.Path) { [void]$exeDirs.Add((Split-Path -Parent $_.Path)) }
}

Write-Progress-Note 'Searching drives for pcsx2*.exe (can take a minute)'
foreach ($drive in $fixedDrives) {
    Get-ChildItem -LiteralPath $drive -Recurse -Depth 4 -File -Filter 'pcsx2*.exe' -Force |
        Where-Object { $_.FullName -notmatch $skipPattern } |
        ForEach-Object { [void]$exeDirs.Add($_.DirectoryName) }
}

if ($exeDirs.Count -eq 0) { Add-Line 'No PCSX2 executable found.' }
foreach ($dir in $exeDirs) {
    Add-Line ''
    Add-Line "Folder: $dir"
    Get-ChildItem -LiteralPath $dir -File -Filter 'pcsx2*.exe' | ForEach-Object {
        Add-Line "  exe: $($_.Name)  version $($_.VersionInfo.ProductVersion) / $($_.VersionInfo.FileVersion)"
    }
    foreach ($marker in 'portable.ini', 'portable.txt', 'inis', 'memcards', 'sstates') {
        if (Test-Path -LiteralPath (Join-Path $dir $marker)) { Add-Line "  has: $marker" }
    }
}

# ------------------------------------------------------------------ settings files
Write-Progress-Note 'Searching for PCSX2 settings files'
Add-Section 'PCSX2 settings files'
$iniFiles = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
$searchRoots = @($env:USERPROFILE, $documents) + @($exeDirs)
foreach ($root in ($searchRoots | Where-Object { $_ } | Select-Object -Unique)) {
    Get-ChildItem -LiteralPath $root -Recurse -Depth 6 -File -Filter 'PCSX2*.ini' -Force |
        ForEach-Object { [void]$iniFiles.Add($_.FullName) }
}
foreach ($drive in $fixedDrives) {
    Get-ChildItem -LiteralPath $drive -Recurse -Depth 5 -File -Filter 'PCSX2*.ini' -Force |
        Where-Object { $_.FullName -notmatch $skipPattern } |
        ForEach-Object { [void]$iniFiles.Add($_.FullName) }
}

$dataDirs = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
if ($iniFiles.Count -eq 0) { Add-Line 'No PCSX2*.ini found.' }
foreach ($ini in $iniFiles) {
    $item = Get-Item -LiteralPath $ini
    Add-Line ''
    Add-Line ("File: {0}  (modified {1:yyyy-MM-dd HH:mm})" -f $ini, $item.LastWriteTime)
    foreach ($line in (Get-IniSections $ini @('Folders', 'MemoryCards', 'Filenames'))) { Add-Line $line }
    if ($item.Directory.Name -like 'inis*') { [void]$dataDirs.Add($item.Directory.Parent.FullName) }
}

# ------------------------------------------------------------------ save folders
Add-Section 'Save folders'
foreach ($dir in "$documents\PCSX2", "$env:USERPROFILE\Documents\PCSX2") {
    if (Test-Path -LiteralPath $dir) { [void]$dataDirs.Add($dir) }
}
if ($dataDirs.Count -eq 0) { Add-Line 'No PCSX2 data folder found.' }
foreach ($dataDir in $dataDirs) {
    Add-Line ''
    Add-Line "Data folder: $dataDir"
    $ini = Join-Path $dataDir 'inis\PCSX2.ini'
    if (-not (Test-Path -LiteralPath $ini)) { $ini = Join-Path $dataDir 'inis\PCSX2_ui.ini' }
    foreach ($kind in @(@('MemoryCards', 'memcards'), @('SaveStates', 'sstates'), @('Savestates', 'sstates'))) {
        $configured = $null
        if (Test-Path -LiteralPath $ini) { $configured = Get-IniValue $ini 'Folders' $kind[0] }
        if (-not $configured) { $configured = $kind[1] }
        $path = if ([IO.Path]::IsPathRooted($configured)) { $configured } else { Join-Path $dataDir $configured }
        if ($kind[0] -eq 'Savestates' -and $path -eq (Join-Path $dataDir 'sstates')) { continue }
        Add-Line "  $($kind[0]): $path  (exists: $(Test-Path -LiteralPath $path))"
        if (Test-Path -LiteralPath $path) {
            $entries = @(Get-ChildItem -LiteralPath $path -Force | Sort-Object Name)
            foreach ($entry in ($entries | Select-Object -First 40)) { Add-Line ("  " + (Format-Entry $entry)) }
            if ($entries.Count -gt 40) { Add-Line "    ... and $($entries.Count - 40) more" }
        }
    }
}

# ------------------------------------------------------------------ memory cards anywhere
Write-Progress-Note 'Searching drives for memory cards (*.ps2)'
Add-Section 'Memory card files found on disk (*.ps2, max 40)'
$cards = foreach ($drive in $fixedDrives) {
    Get-ChildItem -LiteralPath $drive -Recurse -Depth 6 -Filter '*.ps2' -Force |
        Where-Object { $_.FullName -notmatch $skipPattern }
}
$cards = @($cards | Select-Object -First 40)
if ($cards.Count -eq 0) { Add-Line 'None found.' }
foreach ($card in $cards) {
    $size = if ($card.PSIsContainer) { 'folder card' } else { "$($card.Length) bytes" }
    Add-Line ("  {0}  ({1}, modified {2:yyyy-MM-dd HH:mm})" -f $card.FullName, $size, $card.LastWriteTime)
}

# ------------------------------------------------------------------ output
$desktop = [Environment]::GetFolderPath('Desktop')
$outFile = Join-Path $desktop 'pcsx2-info.txt'
$report | Set-Content -LiteralPath $outFile -Encoding UTF8
$report | ForEach-Object { Write-Host $_ }
Write-Host ''
Write-Host "Report saved to: $outFile" -ForegroundColor Green
