[CmdletBinding()]
param(
    [string]$Python = 'python',
    [string]$Iscc,
    [switch]$PortableOnly
)

$ErrorActionPreference = 'Stop'

if (-not $PortableOnly) {
    if (-not $Iscc) {
        $compiler = Get-Command ISCC.exe -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($compiler) {
            $Iscc = $compiler.Path
        } else {
            $Iscc = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'
        }
    }
    $Iscc = (Get-Command $Iscc -CommandType Application).Path
}

$workDir = Split-Path -Parent $PSScriptRoot
$buildId = '{0}-{1}' -f (Get-Date -Format 'yyyyMMdd-HHmmss-fff'), $PID
$buildRoot = Join-Path $workDir "tmp\builds\$buildId"
$distDir = Join-Path $buildRoot 'dist'
$buildDir = Join-Path $buildRoot 'pybuild'
$portableDir = Join-Path $distDir 'OnseiCraft'
$spec = Join-Path $PSScriptRoot 'OnseiCraft.spec'

Write-Host "Build directory: $buildRoot"
& $Python -m PyInstaller --noconfirm --distpath $distDir --workpath $buildDir $spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}

$requiredFiles = @(
    'OnseiCraft.exe',
    '_internal\studio\assets\onseicraft-wave.ico',
    '_internal\studio\assets\onseicraft-wave.svg',
    'work\pipeline\pipeline.py',
    'work\pipeline\pipeline.json',
    'work\scripts\asr.py',
    'work\presets\glossary.json'
)
foreach ($relativePath in $requiredFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $portableDir $relativePath) -PathType Leaf)) {
        throw "Portable build is missing $relativePath."
    }
}
Write-Host "Portable build: $portableDir"

if (-not $PortableOnly) {
    $installerDir = Join-Path $buildRoot 'installer'
    $installerScript = Join-Path $PSScriptRoot 'installer.iss'
    & $Iscc "/DBuildDir=$portableDir" "/O$installerDir" $installerScript
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup failed with exit code $LASTEXITCODE."
    }
    $installer = Get-ChildItem -LiteralPath $installerDir -Filter 'OnseiCraft-*-Setup.exe' -File |
        Select-Object -First 1
    if (-not $installer) {
        throw "Installer was not created in $installerDir."
    }
    Write-Host "Installer: $($installer.FullName)"
}
