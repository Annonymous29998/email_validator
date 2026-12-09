@echo off
python -m pip install -r requirements.txt pyinstaller pillow
python assets\make_icon.py
pyinstaller EmailValidator.spec --noconfirm
echo.
echo Built dist\EmailValidator.exe
pause
