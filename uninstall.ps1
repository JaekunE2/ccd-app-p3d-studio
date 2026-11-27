# Run by the hub before it deletes the app folder: stop the server. The data folder is left as it is.
. (Join-Path $PSScriptRoot 'lib.ps1')
& (Join-Path $AppRoot 'stop.ps1')
if ($env:P3D_DATA_DIR) { Write-Host "[uninstall] your data stays in $env:P3D_DATA_DIR" }
