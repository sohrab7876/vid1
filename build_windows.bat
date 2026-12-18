@echo off
setlocal
cd /d "%~dp0"

echo ========================================
echo  Batch Video Studio - Build Script
echo ========================================

:: Check Python
py -3.11 --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python 3.11 not found. Install it first.
    pause
    exit /b 1
)

:: Clean previous builds
echo [1/4] Cleaning previous builds...
if exist dist rmdir /s /q dist
if exist build rmdir /s /q build
if exist *.spec del /q *.spec

:: Create venv
echo [2/4] Creating virtual environment...
py -3.11 -m venv .venv
call .venv\Scripts\activate.bat

:: Install dependencies
echo [3/4] Installing dependencies...
python -m pip install --upgrade pip wheel setuptools
pip install -r requirements.txt pyinstaller upx-ucl

:: Build with PyInstaller
echo [4/4] Building executable...
pyinstaller --noconfirm --clean --windowed --name "BatchVideoStudio" ^
    --onedir ^
    --icon "NONE" ^
    --exclude-module tkinter ^
    --exclude-module matplotlib ^
    --exclude-module PIL ^
    --exclude-module PyQt5 ^
    --exclude-module PyQt6 ^
    --exclude-module unittest ^
    --exclude-module curses ^
    --exclude-module sqlite3 ^
    --exclude-module ssl ^
    --exclude-module lzma ^
    --hidden-import PySide6 ^
    --hidden-import PySide6.QtCore ^
    --hidden-import PySide6.QtGui ^
    --hidden-import PySide6.QtWidgets ^
    --hidden-import cv2 ^
    --hidden-import cv2.cuda ^
    --collect-all PySide6 ^
    --collect-all imageio_ffmpeg ^
    --collect-subdir opencv_python ^
    main.py

if errorlevel 1 goto failed

:: Copy bundled FFmpeg
echo.
echo Copying FFmpeg binary...
if not exist "dist\BatchVideoStudio\ffmpeg" mkdir "dist\BatchVideoStudio\ffmpeg"
for /f "delims=" %%i in ('python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"') do (
    copy "%%i" "dist\BatchVideoStudio\ffmpeg\ffmpeg.exe" >nul
)

:: Compress with UPX (if available)
where upx >nul 2>&1
if not errorlevel 1 (
    echo Compressing with UPX...
    upx --best --lzma --compress-exports=0 "dist\BatchVideoStudio\*.pyd" 2>nul
    upx --best --lzma --compress-exports=0 "dist\BatchVideoStudio\*.dll" 2>nul
    upx --best --lzma "dist\BatchVideoStudio\BatchVideoStudio.exe" 2>nul
)

echo.
echo ========================================
echo  Build complete!
echo  Output: dist\BatchVideoStudio\
echo ========================================
echo.
echo Contents:
dir /b "dist\BatchVideoStudio\" | findstr /v /i "PySide6\|opencv\|ffmpeg\|libssl\|libcrypto\|libpng\|libjpeg\|libwebp\|libtiff\|libfreetype\|libharfbuzz\|libbrotli\|libzstd\|liblzma\|libicu"
echo  ... plus Qt libs and support files
echo.
pause
exit /b 0

:failed
echo.
echo Build failed. Review the error above.
pause
exit /b 1
