# Launch from any working directory, without modifying the caller's PATH.
$runtime = if ($env:PYTHON_BIN) { $env:PYTHON_BIN } else { Join-Path $env:LOCALAPPDATA 'huashu-win-use\venv\Scripts\python.exe' }
if (!(Test-Path -LiteralPath $runtime -PathType Leaf)) { throw 'Run build.cmd first or set PYTHON_BIN to a Python executable.' }
$guard = Join-Path $env:LOCALAPPDATA 'huashu-win-use\deploy.lock'
[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($guard))
try {
    $lease = [IO.File]::Open($guard, 'OpenOrCreate', 'ReadWrite', 'ReadWrite')
} catch {
    throw 'Skill update in progress. Re-observe the target after it finishes.'
}
try {
    & $runtime (Join-Path $PSScriptRoot 'scripts\win.py') @args
    $result = $LASTEXITCODE
} finally {
    $lease.Dispose()
}
exit $result
