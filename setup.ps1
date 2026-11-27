# Installs the Python dependencies into .venv inside the app folder (or checks P3D_PYTHON when it is set).
. (Join-Path $PSScriptRoot 'lib.ps1')

if (-not $env:P3D_DATA_DIR) { throw 'Set the data folder (P3D_DATA_DIR) in the app settings first.' }
New-Item -ItemType Directory -Force -Path $env:P3D_DATA_DIR | Out-Null

$reqs = @((Join-Path $AppRoot 'requirements.txt'))
if ($env:P3D_EDITOR_DEPS -ne '0') { $reqs += (Join-Path $AppRoot 'requirements-editor.txt') }

if ($env:P3D_PYTHON) {
  $py = Get-AppPython
  & $py -c "import fastapi, uvicorn, numpy, scipy, cv2, laspy, plyfile"
  if ($LASTEXITCODE -ne 0) { throw "P3D_PYTHON lacks the requirements: install them with: $py -m pip install -r requirements.txt" }
  Write-Host "[setup] using $py"
  exit 0
}

$py = Get-AppPython
if (-not (Test-Path -LiteralPath $py -PathType Leaf)) {
  # a Python 3.10-3.12 base (Open3D has no wheels for newer versions yet)
  $base = $null
  foreach ($cand in @('python', 'py -3.12', 'py -3.11', 'py -3.10')) {
    $parts = $cand.Split(' ')
    $exe = Get-Command $parts[0] -ErrorAction SilentlyContinue
    if (-not $exe) { continue }
    $args2 = @($parts | Select-Object -Skip 1)
    $ver = & $exe.Source @args2 -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($LASTEXITCODE -eq 0 -and $ver -match '^3\.(1[0-2])$') { $base = @($exe.Source) + $args2; break }
  }
  if (-not $base) { throw 'Python 3.10-3.12 is required (Open3D). Install one, or set P3D_PYTHON to an environment that has the requirements.' }
  Write-Host "[setup] creating .venv with $($base -join ' ')"
  $baseArgs = @($base | Select-Object -Skip 1)
  & $base[0] @baseArgs -m venv $Venv
  if ($LASTEXITCODE -ne 0) { throw 'Could not create .venv.' }
}
foreach ($r in $reqs) {
  Write-Host "[setup] pip install -r $(Split-Path $r -Leaf)"
  & $py -m pip install --disable-pip-version-check -r $r
  if ($LASTEXITCODE -ne 0) { throw "pip install failed: $r" }
}
& $py -c "import fastapi, uvicorn, numpy, scipy, cv2, laspy, plyfile; print('[setup] imports ok')"
if ($LASTEXITCODE -ne 0) { throw 'Dependency check failed.' }
