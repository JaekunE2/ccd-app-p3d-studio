# Shared helpers for setup.ps1 / start.ps1 / stop.ps1 (dot-sourced). Everything stays inside the app folder,
# except the data folder the user chose at install time (P3D_DATA_DIR).
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$AppRoot = $PSScriptRoot
$Venv = Join-Path $AppRoot '.venv'
$PidFile = Join-Path $AppRoot 'run\server.pid'
$ServerPy = Join-Path $AppRoot 'src\server.py'

function Get-AppPython {
  if ($env:P3D_PYTHON) {
    if (-not (Test-Path -LiteralPath $env:P3D_PYTHON -PathType Leaf)) { throw "P3D_PYTHON not found: $env:P3D_PYTHON" }
    return $env:P3D_PYTHON
  }
  return (Join-Path $Venv 'Scripts\python.exe')
}

function Get-AppPort {
  $p = 5180
  if ($env:P3D_PORT) { $p = [int]$env:P3D_PORT }
  return $p
}

function Test-PortOpen([int]$Port) {
  $c = New-Object System.Net.Sockets.TcpClient
  try { $c.Connect('127.0.0.1', $Port); return $true } catch { return $false } finally { $c.Dispose() }
}

# the server this app started (pid file + command line check), or $null
function Get-OurServer {
  if (-not (Test-Path -LiteralPath $PidFile)) { return $null }
  $procId = [int](Get-Content -LiteralPath $PidFile -Raw).Trim()
  $p = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
  if ($p -and $p.CommandLine -and $p.CommandLine.Contains($ServerPy)) { return $p }
  return $null
}
