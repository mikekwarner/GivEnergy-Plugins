@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PYINSTALLER="
if exist ".venv\Scripts\pyinstaller.exe" set "PYINSTALLER=.venv\Scripts\pyinstaller.exe"
if "%PYINSTALLER%"=="" if exist "..\GivEnergy Local Control\.venv\Scripts\pyinstaller.exe" set "PYINSTALLER=..\GivEnergy Local Control\.venv\Scripts\pyinstaller.exe"
if "%PYINSTALLER%"=="" set "PYINSTALLER=pyinstaller"

if not exist "dist" mkdir "dist"
if exist "build\tapo_plug_monitoring" rmdir /s /q "build\tapo_plug_monitoring"

set "TAPO_DATA_ARG="
if exist "..\Tapo Plug Monitoring\app" (
  echo Staging Tapo Plug Monitoring sidecar files...
  mkdir "build\tapo_plug_monitoring"
  xcopy /E /I /Y /Q "..\Tapo Plug Monitoring\app" "build\tapo_plug_monitoring\app" >nul
  if exist "..\Tapo Plug Monitoring\static" (
    xcopy /E /I /Y /Q "..\Tapo Plug Monitoring\static" "build\tapo_plug_monitoring\static" >nul
  )
  if exist "..\Tapo Plug Monitoring\requirements.txt" (
    copy /Y "..\Tapo Plug Monitoring\requirements.txt" "build\tapo_plug_monitoring\requirements.txt" >nul
  )
  if exist "..\Tapo Plug Monitoring\run.py" (
    copy /Y "..\Tapo Plug Monitoring\run.py" "build\tapo_plug_monitoring\run.py" >nul
  )
  for /d /r "build\tapo_plug_monitoring" %%D in (__pycache__) do (
    if exist "%%D" rmdir /s /q "%%D"
  )
  set "TAPO_DATA_ARG=--add-data build\tapo_plug_monitoring;tapo_plug_monitoring"
)

set "ICON_ARG="
if exist "installer_icon.ico" (
  set ICON_ARG=--icon "installer_icon.ico" --add-data "installer_icon.ico;."
) else if exist "..\GivEnergy Local Control\givenergy_web\static\icon.ico" (
  set ICON_ARG=--icon "..\GivEnergy Local Control\givenergy_web\static\icon.ico"
)

set "PLUGIN_DATA_ARGS="
for /d %%P in (*) do (
  set "PNAME=%%~nxP"
  if not "!PNAME:~0,1!"=="." if not "!PNAME:~0,1!"=="_" (
    if exist "%%P\plugin.json" (
      echo Bundling plugin: %%P
      set "PLUGIN_DATA_ARGS=!PLUGIN_DATA_ARGS! --add-data "%%P;%%P""
    )
  )
)

echo.
echo Building standalone GivEnergy-Plugins-Installer.exe ...
"%PYINSTALLER%" ^
  --noconfirm ^
  --clean ^
  --windowed ^
  --onefile ^
  --name GivEnergy-Plugins-Installer ^
  %ICON_ARG% ^
  %PLUGIN_DATA_ARGS% ^
  %TAPO_DATA_ARG% ^
  wizard.py

if errorlevel 1 (
  echo.
  echo Installer build failed!
  exit /b 1
)

echo.
echo Build succeeded:
echo   - "%~dp0dist\GivEnergy-Plugins-Installer.exe"
endlocal
