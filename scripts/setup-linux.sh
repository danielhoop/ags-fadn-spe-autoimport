#!/usr/bin/env bash
set -Eeuo pipefail

refresh_models=0
case "${1:-}" in
  "") ;;
  --refresh-models) refresh_models=1 ;;
  *) echo "Usage: bash scripts/setup-linux.sh [--refresh-models]" >&2; exit 2 ;;
esac

script_directory="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repository_root="$(cd -- "$script_directory/.." && pwd)"
cd "$repository_root"

venv_python="$repository_root/.venv/bin/python"
if [[ ! -x "$venv_python" ]]; then
  if ! command -v python3.13 >/dev/null 2>&1; then
    echo "Python 3.13 is required. Install Python 3.13 and its venv support, then rerun this script." >&2
    exit 1
  fi
  if ! python3.13 -m venv "$repository_root/.venv"; then
    echo "Could not create .venv. Ensure the Python 3.13 venv package is installed." >&2
    exit 1
  fi
fi

python_version="$("$venv_python" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [[ "$python_version" != "3.13" ]]; then
  echo "The existing .venv must use Python 3.13 (found $python_version). Recreate it, then rerun this script." >&2
  exit 1
fi

if ! "$venv_python" -m pip install -r scripts/requirements.txt; then
  echo "Dependency installation failed. Check package-index connectivity and rerun this script." >&2
  exit 1
fi

if ! "$venv_python" -c 'import onnxruntime; print("ONNX Runtime", onnxruntime.__version__)'; then
  echo "ONNX Runtime is missing from .venv after dependency installation." >&2
  exit 1
fi

docling_tools="$repository_root/.venv/bin/docling-tools"
if [[ ! -x "$docling_tools" ]]; then
  echo "docling-tools is missing from .venv. Dependency installation may be incomplete." >&2
  exit 1
fi

model_directory="$repository_root/docling-models"
mkdir -p "$model_directory"
shopt -s nullglob dotglob
existing_models=("$model_directory"/*)
shopt -u nullglob dotglob

if (( refresh_models )) || (( ${#existing_models[@]} == 0 )); then
  if ! "$docling_tools" models download --output-dir "$model_directory" --rapidocr-backend-lang "onnxruntime:de"; then
    echo "Docling model download failed. Check model-repository connectivity and rerun this script." >&2
    exit 1
  fi
else
  echo "Existing Docling model files found; skipping download. Use --refresh-models to download again."
fi

echo "Setup complete. The project virtual environment and local Docling models are ready."
echo 'Convert a PDF with ./.venv/bin/spe-autoimport convert <pdf> --artifacts-path "./docling-models" --output <artifact.json>'
