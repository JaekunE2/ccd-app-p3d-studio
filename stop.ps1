# Stops the server this app started (checked by pid file and command line; never another program).
. (Join-Path $PSScriptRoot 'lib.ps1')
$p = Get-OurServer
if ($p) {
  & taskkill.exe /PID $p.ProcessId /T /F | Out-Null
  Write-Host "[stop] stopped pid $($p.ProcessId)"
} else {
  Write-Host '[stop] not running'
}
if (Test-Path -LiteralPath $PidFile) { Remove-Item -LiteralPath $PidFile -Force }
