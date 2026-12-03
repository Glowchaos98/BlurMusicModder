@echo off
REM Blur Music Modder - Build Script
REM Builds the Windows executable using PyInstaller

echo =============================================
echo Blur Music Modder - Build Script
echo =============================================

REM Check if Python is available
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found in PATH
    echo Please install Python 3.10+ from python.org
    pause
    exit /b 1
)

echo Python found: 
python --version

REM Install dependencies
echo.
echo Installing/updating dependencies...
pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install dependencies
    pause
    exit /b 1
)

REM Run build script
echo.
echo Starting build...
python build_exe.py

if errorlevel 1 (
    echo.
    echo BUILD FAILED
    pause
    exit /b 1
)

echo.
echo =============================================
echo BUILD SUCCESSFUL!
echo =============================================
echo.
echo Executable location: dist\BlurMusicModder\BlurMusicModder.exe
echo.
echo To distribute, copy the entire "BlurMusicModder" folder from dist\
echo.
pause