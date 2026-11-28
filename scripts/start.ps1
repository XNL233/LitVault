param([switch]$NoBrowser, [switch]$Hidden)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    if ($Hidden) {
        Start-Transcript -LiteralPath 'launcher.log' -Append | Out-Null
    }
    $python = '.\.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) {
        $pyReady = $false
        if (Get-Command py -ErrorAction SilentlyContinue) {
            try {
                & py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>$null
                $pyReady = $LASTEXITCODE -eq 0
            } catch { $pyReady = $false }
        }
        if ($pyReady) {
            $launcher = 'py'
            $pythonArgs = @('-3')
        }
        else {
            $launcher = 'python'
            $pythonArgs = @()
        }
        & $launcher @pythonArgs -c "import sys; sys.exit(sys.version_info < (3, 11))"
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 or newer is required.' }
        Write-Host 'Creating the virtual environment...'
        & $launcher @pythonArgs -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment.' }
    }

    $requirementsHash = & $python -c "from hashlib import sha256; from pathlib import Path; print(sha256(Path('requirements.txt').read_bytes()).hexdigest())"
    if ($LASTEXITCODE -ne 0) { throw 'Could not read requirements.txt with the virtual environment Python.' }
    $stamp = '.\.venv\.litvault-requirements'
    if (!(Test-Path -LiteralPath $stamp) -or (Get-Content -LiteralPath $stamp -Raw).Trim() -ne $requirementsHash) {
        Write-Host 'Checking installed dependencies...'
        & $python -m pip install --no-input -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the pip output above.' }
        Set-Content -LiteralPath $stamp -Value $requirementsHash -Encoding ascii
    }

    if ($NoBrowser) {
        & $python -m app.main
    }
    else {
        $env:LITVAULT_DESKTOP_LAUNCHER = '1'
        & $python -m app.main --open-browser
        while ($LASTEXITCODE -eq 75) {
            & $python -m app.main --desktop-relaunch
        }
    }
    exit $LASTEXITCODE
}
catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
finally {
    if ($Hidden) {
        Stop-Transcript -ErrorAction SilentlyContinue | Out-Null
    }
    Pop-Location
}
