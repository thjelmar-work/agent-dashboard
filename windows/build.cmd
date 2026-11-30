@echo off
rem Build AgentDashboard.exe. Run from anywhere; needs Python 3.12 on the PATH. No administrator rights.
rem Installs PyInstaller, pywebview, pystray and Pillow into your user profile (pip --user), then builds one windowed exe.
setlocal
cd /d "%~dp0\.."

echo Installing build tools for the current user...
python -m pip install --user --quiet --upgrade pyinstaller pywebview pillow pystray || goto :fail

echo Making the icon...
if not exist windows\AgentDashboard.ico python windows\make_icon.py || goto :fail

echo Building AgentDashboard.exe...
python -m PyInstaller --noconfirm --clean --onefile --noconsole ^
  --name AgentDashboard ^
  --icon "%CD%\windows\AgentDashboard.ico" ^
  --distpath windows\dist --workpath windows\build --specpath windows\build ^
  --paths . ^
  --add-data "%CD%\index.html;." ^
  --add-data "%CD%\app.js;." ^
  --add-data "%CD%\windows\AgentDashboard.ico;windows" ^
  --hidden-import server --hidden-import agents --hidden-import history ^
  --hidden-import diagnose --hidden-import register --hidden-import winsched ^
  --hidden-import notify --hidden-import wintray --hidden-import winapp --hidden-import pystray._win32 ^
  "%CD%\windows\launch.py" || goto :fail

echo.
echo Built windows\dist\AgentDashboard.exe
exit /b 0

:fail
echo.
echo Build failed. See the messages above.
exit /b 1
