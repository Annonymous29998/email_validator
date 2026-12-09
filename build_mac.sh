#!/bin/zsh
set -euo pipefail
python3 -m pip install -r requirements.txt pyinstaller pillow
python3 assets/make_icon.py
pyinstaller EmailValidator.spec --noconfirm
echo "Built dist/Email Validator.app"
