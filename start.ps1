param([ValidateRange(1, 65535)][int]$Port = 8766, [switch]$Stop)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$pythonCandidates = @(
    (Join-Path $projectRoot '.venv/Scripts/python.exe'),
    (Join-Path $env:USERPROFILE 'anaconda3/python.exe')
)
$pythonPath = $pythonCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $pythonPath) {
    $pythonPath = (Get-Command python -ErrorAction Stop).Source
}
$dataPath = Join-Path $projectRoot 'data'
if ($env:COURSE_DATA_DIR) { $dataPath = $env:COURSE_DATA_DIR }
$dataPath = [System.IO.Path]::GetFullPath($dataPath)
if ($Stop) {
    & $pythonPath (Join-Path $projectRoot 'tools/restart_local_app.py') --port $Port --stop-only
    if ($LASTEXITCODE -ne 0) { throw 'Stop failed. Please check the message above.' }
    return
}
$runningApp = $null
try {
    $runningApp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
} catch {
    # A non-HTTP service can also occupy this port; check the listener below.
}
if ($runningApp -and $runningApp.app -eq 'zhiye-course-library' -and
    $runningApp.project_directory -eq $projectRoot -and $runningApp.data_directory -eq $dataPath) {
    Write-Output "Already running: http://127.0.0.1:$Port"
    return
}
$probe = New-Object System.Net.Sockets.TcpClient
try {
    $probe.Connect('127.0.0.1', $Port)
    throw "Port $Port is occupied by another service or library. Do not start a second copy."
} catch [System.Net.Sockets.SocketException] {
    # No listener; the library lock also protects against copies on other ports.
} finally {
    $probe.Dispose()
}
Write-Output "Open http://127.0.0.1:$Port/ in your browser. Keep this window open; Ctrl+C stops the service."
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath run.py --port $Port
    if ($LASTEXITCODE -ne 0) { throw 'Service did not start or stopped unexpectedly. Check the message above.' }
} finally {
    Pop-Location
}
