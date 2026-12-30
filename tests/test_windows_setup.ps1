$ErrorActionPreference = 'Stop'

# Parse the whole launcher, but run just the selector. No downloads or local
# Python installation are needed, even when running this test on a Mac.
$setup = Join-Path (Split-Path -Parent $PSScriptRoot) 'setup.ps1'
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($setup, [ref]$null, [ref]$errors)
if ($errors) { throw ($errors -join "`n") }
$selector = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-KaraokeDevice'
}, $true)
. ([scriptblock]::Create($selector.Extent.Text))

function Get-CimInstance($ClassName, $Property, $OperationTimeoutSec, $ErrorAction) {
    if ($ClassName -ne 'Win32_VideoController' -or $offline) { throw 'CIM unavailable' }
    foreach ($name in $cards) { [pscustomobject]@{Name = $name} }
}

function Assert-Device($Expected, $Actual) {
    if ($Expected -ne $Actual) { throw "Expected $Expected, got $Actual for $cards" }
}

$originalRoot = $env:SystemRoot
$originalPrograms = $env:ProgramFiles
$temp = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString())
[IO.Directory]::CreateDirectory($temp) | Out-Null
try {
    $env:SystemRoot = Join-Path $temp 'Windows'
    $env:ProgramFiles = Join-Path $temp 'Program Files'
    $choice = Join-Path $temp 'windows-device'
    $offline = $false
    foreach ($model in 'RX 9070 XT', 'RX 9070', 'RX 9060 XT', 'RX 7900 XTX', 'RX 7700',
                        'AI PRO R9700', 'PRO W7900', 'PRO W7900 Dual Slot') {
        $cards = @('Microsoft Basic Display Adapter', "AMD Radeon $model")
        Assert-Device rocm (Get-KaraokeDevice 22000 $choice)
    }
    foreach ($model in 'RX 9070 GRE', 'RX 9070 XT Laptop', 'RX 7900 XT', 'RX 7700 XT', 'Graphics') {
        $cards = @("AMD Radeon $model")
        Assert-Device auto (Get-KaraokeDevice 26100 $choice)
    }
    $cards = @(' AMD Radeon(TM)  RX 9070 XT ')
    Assert-Device rocm (Get-KaraokeDevice 26100 $choice)
    Assert-Device auto (Get-KaraokeDevice 19045 $choice)
    Assert-Device cpu (Get-KaraokeDevice 26100 $choice -Cpu)
    [IO.File]::WriteAllText($choice, 'cpu')
    Assert-Device cpu (Get-KaraokeDevice 26100 $choice)
    Assert-Device rocm (Get-KaraokeDevice 26100 $choice -Repair)
    Assert-Device rocm (Get-KaraokeDevice 26100 $choice -Rocm)
    $offline = $true
    Assert-Device auto (Get-KaraokeDevice 26100 $choice -Repair)
    Assert-Device rocm (Get-KaraokeDevice 26100 $choice -Rocm)
    $offline = $false
    [IO.File]::WriteAllText($choice, 'rocm')
    $smi = "$env:SystemRoot\System32\nvidia-smi.exe"
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($smi)) | Out-Null
    [IO.File]::WriteAllText($smi, '')
    Assert-Device auto (Get-KaraokeDevice 26100 $choice -Repair)
    Assert-Device rocm (Get-KaraokeDevice 26100 $choice)
    Assert-Device cpu (Get-KaraokeDevice 26100 $choice -Cpu)
    Assert-Device auto (Get-KaraokeDevice 19045 $choice)
    $rejected = $false
    try { Get-KaraokeDevice 26100 $choice -Rocm -Cpu } catch { $rejected = $true }
    if (!$rejected) { throw 'Conflicting device options were accepted' }
    Write-Host 'Windows device selection tests passed.'
} finally {
    $env:SystemRoot = $originalRoot
    $env:ProgramFiles = $originalPrograms
    [IO.Directory]::Delete($temp, $true)
}
