@echo off
rem Build dist\SaveHop.exe (one file, no Python needed to run it). Needs Python 3.9+ to build.
setlocal
cd /d "%~dp0\..\.."

python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
  echo PyInstaller is missing. Install it with:  python -m pip install pyinstaller
  exit /b 1
)

python -m PyInstaller --noconfirm --clean --onefile --console --name SaveHop ^
  --icon "%CD%\packaging\windows\savehop.ico" ^
  --add-data "%CD%\savehop\web\index.html;savehop\web" ^
  --distpath dist --workpath build\pyinstaller --specpath build\pyinstaller ^
  --paths . packaging\windows\launcher.py
if errorlevel 1 exit /b 1
echo Built dist\SaveHop.exe
