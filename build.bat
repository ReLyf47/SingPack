@echo off
rem Drag an UltraStar .txt onto this file to add it to the "mypack" pack.
rem For anything beyond default metadata, call letssing.py directly.

setlocal
set HERE=%~dp0
set PACK=%HERE%mypack

if "%~1"=="" (
    echo Drag an UltraStar .txt file onto this script.
    echo.
    echo   letssing.py add ^<song.txt^> --pack ^<dir^> [--gender ...] [--genre ...]
    echo.
    pause
    exit /b 1
)

if not exist "%PACK%\name.txt" (
    python "%HERE%letssing.py" init "%PACK%" || goto :failed
)

python "%HERE%letssing.py" add "%~1" --pack "%PACK%" || goto :failed
python "%HERE%letssing.py" check "%PACK%"
echo.
echo Done. Pack is at %PACK%
pause
exit /b 0

:failed
echo.
echo Build failed. See the message above.
pause
exit /b 1
