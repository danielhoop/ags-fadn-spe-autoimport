@echo off
setlocal
pushd "%~dp0.." || (echo Setup failed: cannot access the project directory. 1>&2 & exit /b 1)
if not "%~2"=="" goto usage
set "MODEL_OPTION="
if /i "%~1"=="--refresh-models" set "MODEL_OPTION=--refresh"
if not "%~1"=="" if not defined MODEL_OPTION goto usage

set "VENV_PYTHON=%CD%\.venv\Scripts\python.exe"
if exist "%VENV_PYTHON%" goto check_python
where py >nul 2>&1 || (echo Setup failed: install Python 3.13 and the Windows py launcher. 1>&2 & goto fail)
py -3.13 -m venv .venv || (echo Setup failed: could not create a Python 3.13 virtual environment. 1>&2 & goto fail)

:check_python
"%VENV_PYTHON%" -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) else 1)" || (echo Setup failed: .venv must use Python 3.13. Recreate it and rerun setup. 1>&2 & goto fail)
if not exist .tmp mkdir .tmp || goto fail
set "TEMP=%CD%\.tmp"
set "TMP=%TEMP%"
"%VENV_PYTHON%" -m pip install -r scripts/requirements.txt || (echo Setup failed: dependency installation failed. Check package-index access and rerun. 1>&2 & goto fail)
"%VENV_PYTHON%" -c "import onnxruntime; print('ONNX Runtime ' + onnxruntime.__version__)" || (echo Setup failed: ONNX Runtime could not load. Check the x64 Visual C++ Redistributable and rerun. 1>&2 & goto fail)
if not exist ".venv\Scripts\docling-tools.exe" (echo Setup failed: docling-tools.exe is missing. Rerun dependency installation. 1>&2 & goto fail)
"%VENV_PYTHON%" "%CD%\src\spe_autoimport\model_setup.py" --model-directory "%CD%\docling-models" --docling-tools "%CD%\.venv\Scripts\docling-tools.exe" %MODEL_OPTION% || (echo Setup failed: check model-repository access and rerun. 1>&2 & goto fail)
echo Setup complete. The project virtual environment and local Docling models are ready.
popd
exit /b 0

:usage
echo Usage: scripts\setup-windows.cmd [--refresh-models] 1>&2
:fail
popd
exit /b 1
