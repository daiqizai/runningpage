$ErrorActionPreference = 'Stop'
$candidates = @(
    $env:HEALTH_SYNC_PYTHON,
    (Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe')
) + @(Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe') -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName })
$runtime = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
if (-not $runtime) {
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike '*\WindowsApps\*') { $runtime = $cmd.Source }
}
if (-not $runtime) {
    throw 'Set HEALTH_SYNC_PYTHON to a Windows Python 3.10+ executable with tzdata.'
}
& $runtime (Join-Path $PSScriptRoot 'sync.py') @args
exit $LASTEXITCODE
