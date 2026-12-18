@echo off
setlocal
cd /d "%~dp0"
if exist ".venv-build\Scripts\python.exe" (
    ".venv-build\Scripts\python.exe" app.py
) else (
    py -3.11 app.py
)
if errorlevel 1 (
    echo.
    echo 실행에 실패했습니다. Python 3.11 x64와 README.md의 개발 의존성을 확인하세요.
    pause
)
