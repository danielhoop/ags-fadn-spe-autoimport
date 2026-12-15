# Project instructions

## Python environment

- Use a Python 3.13 virtual environment. Virtual environments are operating-system-specific; do not use the Windows environment from WSL or vice versa.
- In Windows PowerShell, use `.venv` and invoke `.\.venv\Scripts\python.exe` directly for agent-run commands (for example, `.\.venv\Scripts\python.exe -m pip install -r scripts/requirements.txt`). For an interactive PowerShell session, activate it with `.\.venv\Scripts\Activate.ps1`. If it is missing, create it with `py -3.13 -m venv .venv`.
- In WSL, use a separate `.venv-wsl` and invoke `./.venv-wsl/bin/python` directly for agent-run commands (for example, `./.venv-wsl/bin/python -m pip install -r scripts/requirements.txt`). If it is missing, create it with `python3.13 -m venv .venv-wsl`. For an interactive Bash session, activate it with `source .venv-wsl/bin/activate`.
- In either environment, run from the repository root and install project dependencies with that environment's Python: `-m pip install -r scripts/requirements.txt`.
