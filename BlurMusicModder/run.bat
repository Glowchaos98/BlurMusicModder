@echo off
REM Blur Music Modder - Run Script
REM Runs the GUI application directly (for development/testing)

echo =============================================
echo Blur Music Modder - Development Runner
echo =============================================

python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found in PATH
    pause
    exit /b 1
)

echo Checking dependencies...
python -c "import numpy; import numba; import customtkinter" 2>nul
if errorlevel 1 (
    echo Installing missing dependencies...
    pip install -r requirements.txt
    if errorlevel 1 (
        echo ERROR: Failed to install dependencies
        pause
        exit /b 1
    )
)

REM Check blur-re-main exists
if not exist "..\blur-re-main" (
    echo ERROR: blur-re-main not found at ..\blur-re-main
    pause
    exit /b 1
)

echo.
echo Starting Blur Music Modder GUI...
echo.

python main.py

pause