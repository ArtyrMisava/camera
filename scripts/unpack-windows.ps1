# Uses only Windows PowerShell and the local repository archive. No network access.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$archive = Join-Path $root 'portable\camera-runtime-win-x64.zip'
$addon = Join-Path $root 'portable\onvif-addon.zip'
$runtime = Join-Path $root '.camera-runtime'
$temp = Join-Path $root '.camera-runtime.tmp'

try {
    if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
        throw 'The offline runtime archive is missing. Download the complete repository.'
    }
    if (-not (Test-Path -LiteralPath $addon -PathType Leaf)) { throw 'The offline ONVIF archive is missing. Download the complete repository.' }
    if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Recurse -Force }
    New-Item -ItemType Directory -Path $temp | Out-Null
    Expand-Archive -LiteralPath $archive -DestinationPath $temp -Force
    Expand-Archive -LiteralPath $addon -DestinationPath (Join-Path $temp 'node_modules') -Force
    foreach ($file in @('node.exe', 'ffmpeg.exe', 'ffprobe.exe', 'node_modules\express\package.json', 'node_modules\onvif\package.json', 'bundle-version.txt')) {
        if (-not (Test-Path -LiteralPath (Join-Path $temp $file) -PathType Leaf)) {
            throw "The offline runtime is incomplete: $file"
        }
    }
    if ((Get-Content -LiteralPath (Join-Path $temp 'bundle-version.txt') -Raw).Trim() -ne '1') {
        throw 'Unsupported runtime version.'
    }
    Set-Content -LiteralPath (Join-Path $temp 'bundle-version.txt') -Value '2' -Encoding ascii
    if (Test-Path -LiteralPath $runtime) { Remove-Item -LiteralPath $runtime -Recurse -Force }
    Move-Item -LiteralPath $temp -Destination $runtime
    Write-Host 'Offline runtime extracted successfully.'
} catch {
    Write-Host "Could not prepare the offline runtime: $($_.Exception.Message)"
    exit 1
}
