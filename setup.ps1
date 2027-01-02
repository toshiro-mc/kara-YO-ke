param(
    [switch]$Launch,
    [switch]$NoGui,
    [switch]$Cpu,
    [switch]$Rocm,
    [switch]$Repair
)

$ErrorActionPreference = 'Stop'
if ($Cpu -and $Rocm) { throw 'Choose either -Cpu or -Rocm.' }
Set-Location -LiteralPath $PSScriptRoot
if (![Environment]::Is64BitProcess -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
    throw 'Karaoke requires Windows x64 and 64-bit Windows PowerShell.'
}

# Isolate this process and its children from other Python and uv installations.
Get-ChildItem Env: | Where-Object { $_.Name -match '^(UV_|PYTHON|VIRTUAL_ENV$|CONDA_PREFIX$|IMAGEIO_FFMPEG_EXE$|TCL_LIBRARY$|TK_LIBRARY$|QT_PLUGIN_PATH$|QT_QPA_PLATFORM_PLUGIN_PATH$)' } |
    ForEach-Object { [Environment]::SetEnvironmentVariable($_.Name, $null, 'Process') }
$env:PYTHONUTF8 = '1'
$env:PYTHONNOUSERSITE = '1'
$env:UV_CACHE_DIR = Join-Path $PSScriptRoot '.tools\cache'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PSScriptRoot '.tools\python'
$env:UV_HTTP_TIMEOUT = '180'
$uv = Join-Path $PSScriptRoot '.tools\bin\uv.exe'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

function Get-KaraokeHash([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    $hash = [Security.Cryptography.SHA256]::Create()
    try { [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '') }
    finally { $stream.Dispose(); $hash.Dispose() }
}

# Pin both the official PyPI wheel and the executable inside it.
$uvHash = '6F6A56CA3972FB9CEE588969BB47AE8578C8A19E484EB3CB6BEA3AEACA8F4646'
if (!(Test-Path -LiteralPath $uv) -or (Get-KaraokeHash $uv) -ne $uvHash) {
    Write-Host '[1/3] Downloading uv 0.14.0 ...'
    if (!(Test-Path -LiteralPath "$env:SystemRoot\System32\curl.exe")) {
        throw 'First launch requires Windows with the built-in curl.exe utility.'
    }
    [IO.Directory]::CreateDirectory((Split-Path -Parent $uv)) | Out-Null
    $wheel = Join-Path $PSScriptRoot '.tools\uv.whl.part'
    $url = 'https://files.pythonhosted.org/packages/bf/58/06a44d31faa6c149eb8ff52b5f8788a1a7ab49a99600d648c49c96d0f53d/uv-0.14.0-py3-none-win_amd64.whl'
    & "$env:SystemRoot\System32\curl.exe" -fSL --progress-bar --retry 3 --connect-timeout 30 --speed-time 90 --speed-limit 1000 -o $wheel $url
    if ($LASTEXITCODE -ne 0 -or (Get-KaraokeHash $wheel) -ne 'BF2AA77B0798DDC74520593C4A89F37DECA603761EEC08A792587A934F42ECB3') {
        throw 'Could not download or verify uv. Check the connection and run Karaoke.cmd again.'
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($wheel)
    try {
        $entry = $archive.Entries | Where-Object { $_.Name -eq 'uv.exe' }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $uv, $true)
    } finally { $archive.Dispose() }
    if ((Get-KaraokeHash $uv) -ne $uvHash) { throw 'Checksum mismatch for uv.exe.' }
    Remove-Item -LiteralPath $wheel
}

$cfg = Join-Path $PSScriptRoot '.venv\pyvenv.cfg'
$localPython = $false
if ((Test-Path -LiteralPath $python) -and (Test-Path -LiteralPath '.venv\Scripts\pythonw.exe') -and (Test-Path -LiteralPath $cfg)) {
    $homeLine = [string]([IO.File]::ReadAllLines($cfg)[0])
    $localPython = $homeLine.StartsWith("home = $env:UV_PYTHON_INSTALL_DIR\", [StringComparison]::OrdinalIgnoreCase)
    if ($localPython) {
        & $python -c "import sys; sys.exit(sys.version_info[:3] != (3, 11, 18))"
        $localPython = ($LASTEXITCODE -eq 0)
    }
}
if (!$localPython) {
    Write-Host '[2/3] Installing local Python 3.11.18 ...'
    & $uv venv --no-config --no-project --python 3.11.18 --managed-python --allow-existing .venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not install local Python.' }
}

$options = @()
if ($NoGui) { $options += '--no-gui' }
if ($Cpu) { $options += '--cpu' }
if ($Rocm) { $options += '--rocm' }
if ($Repair) { $options += '--repair' }
& $python -m karaoke.install @options
if ($LASTEXITCODE -ne 0) { exit 1 }
if ($Launch) {
    Start-Process -FilePath '.venv\Scripts\pythonw.exe' -ArgumentList '-m','karaoke','gui' -WorkingDirectory $PSScriptRoot
}
