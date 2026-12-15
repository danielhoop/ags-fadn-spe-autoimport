[CmdletBinding()]
param(
    [switch]$RefreshModels
)

$ErrorActionPreference = "Stop"
$RepositoryRoot = Split-Path -Parent $PSScriptRoot
$ExitCode = 0

Push-Location -LiteralPath $RepositoryRoot
try {
    $VenvPython = Join-Path $RepositoryRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
            throw "Python 3.13 and the Windows py launcher are required. Install Python 3.13, then run this setup script again."
        }

        & py -3.13 -m venv .venv
        if ($LASTEXITCODE -ne 0) {
            throw "Could not create .venv with Python 3.13."
        }
    }

    $PythonVersion = (& $VenvPython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')") -join ""
    if ($LASTEXITCODE -ne 0 -or $PythonVersion.Trim() -ne "3.13") {
        throw "The existing .venv must use Python 3.13. Recreate it with 'py -3.13 -m venv .venv', then rerun this script."
    }

    & $VenvPython -m pip install -r scripts/requirements.txt
    if ($LASTEXITCODE -ne 0) {
        throw "Dependency installation failed. Check package-index connectivity and rerun this script."
    }

    & $VenvPython -c "import onnxruntime; print('ONNX Runtime ' + onnxruntime.__version__)"
    if ($LASTEXITCODE -ne 0) {
        throw "ONNX Runtime is missing from .venv after dependency installation."
    }

    $DoclingTools = Join-Path $RepositoryRoot ".venv\Scripts\docling-tools.exe"
    if (-not (Test-Path -LiteralPath $DoclingTools -PathType Leaf)) {
        throw "docling-tools.exe is missing from .venv. Dependency installation may be incomplete."
    }

    $ModelDirectory = Join-Path $RepositoryRoot "docling-models"
    $ExistingModels = @()
    if (Test-Path -LiteralPath $ModelDirectory -PathType Container) {
        $ExistingModels = @(Get-ChildItem -LiteralPath $ModelDirectory -Force)
    }

    if ($RefreshModels -or $ExistingModels.Count -eq 0) {
        New-Item -ItemType Directory -Path $ModelDirectory -Force | Out-Null
        & $DoclingTools models download --output-dir $ModelDirectory --rapidocr-backend-lang "onnxruntime:de"
        if ($LASTEXITCODE -ne 0) {
            throw "Docling model download failed. Check model-repository connectivity and rerun this script."
        }
    }
    else {
        Write-Host "Existing Docling model files found; skipping download. Use -RefreshModels to download again."
    }

    Write-Host "Setup complete. The project virtual environment and local Docling models are ready."
    Write-Host 'Convert a PDF with .\.venv\Scripts\spe-autoimport.exe convert <pdf> --artifacts-path ".\docling-models" --output <artifact.json>'
}
catch {
    [Console]::Error.WriteLine("Setup failed: {0}", $_.Exception.Message)
    $ExitCode = 1
}
finally {
    Pop-Location
}

exit $ExitCode
