$versionCheck = 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'
$installer = Join-Path $PSScriptRoot 'install.py'

foreach ($name in @('py', 'python3', 'python')) {
    $python = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $python) { continue }

    $pythonArgs = @()
    if ($name -eq 'py') { $pythonArgs = @('-3') }
    & $python.Source @pythonArgs -c $versionCheck 2>$null
    if ($? -and $LASTEXITCODE -eq 0) {
        & $python.Source @pythonArgs $installer @args
        exit $LASTEXITCODE
    }
}

[Console]::Error.WriteLine('Error: Python 3.9 or newer is required to install Claude Castor.')
exit 1
