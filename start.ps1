# Starts the studio server hidden (logs in the app folder) and waits until it answers.
# -Sample first writes a small synthetic scene into the data folder (no real capture needed).
param([switch]$Sample)
. (Join-Path $PSScriptRoot 'lib.ps1')

if (-not $env:P3D_DATA_DIR) { throw 'Set the data folder (P3D_DATA_DIR) in the app settings.' }
$py = Get-AppPython
if (-not (Test-Path -LiteralPath $py -PathType Leaf)) {
  Write-Host '[start] dependencies missing: running setup.ps1'
  & (Join-Path $AppRoot 'setup.ps1')
}
if ($Sample) {
  & $py (Join-Path $AppRoot 'tools\make_sample.py')
  if ($LASTEXITCODE -ne 0) { throw 'Sample scene failed.' }
}

$port = Get-AppPort
$url = "http://127.0.0.1:$port/"
if (Get-OurServer) { Write-Host "[start] already running: $url"; exit 0 }
if (Test-PortOpen $port) { throw "Port $port is used by another program. Choose another port in the app settings." }

New-Item -ItemType Directory -Force -Path (Join-Path $AppRoot 'run'), (Join-Path $AppRoot 'logs') | Out-Null
$env:PYTHONUTF8 = '1'
# launched through ShellExecute (no -Redirect* / -NoNewWindow): the server must not inherit this script's output
# handles, or whoever started this script would wait on them until the server exits. cmd writes the log instead.
$log = Join-Path $AppRoot 'logs\server.log'
$cmdLine = '/c ""' + $py + '" -u "' + $ServerPy + '" >> "' + $log + '" 2>&1"'
$p = Start-Process -FilePath $env:ComSpec -ArgumentList $cmdLine -WorkingDirectory (Join-Path $AppRoot 'src') -WindowStyle Hidden -PassThru
Set-Content -LiteralPath $PidFile -Value $p.Id -Encoding ascii

for ($i = 0; $i -lt 120; $i++) {
  Start-Sleep -Milliseconds 500
  if ($p.HasExited) { Get-Content $log -Tail 20; throw "server exited (code $($p.ExitCode))" }
  try {
    $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 -Uri ($url + 'api/steps')
    if ($r.StatusCode -eq 200) { Write-Host "[start] P3D Studio is running: $url (pid $($p.Id))"; exit 0 }
  } catch {}
}
throw "server did not answer on $url within 60 s (logs\server.log)"
