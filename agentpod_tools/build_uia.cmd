@echo off
setlocal EnableDelayedExpansion

set "VCVARS="
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if exist "%VSWHERE%" goto :use_vswhere
goto :fallback_bt

:use_vswhere
for /f "usebackq tokens=*" %%i in (`"!VSWHERE!" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do (
    if exist "%%i\VC\Auxiliary\Build\vcvars64.bat" set "VCVARS=%%i\VC\Auxiliary\Build\vcvars64.bat"
)

:fallback_bt
set "BT_VCVARS=%ProgramFiles(x86)%\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if not defined VCVARS if exist "%BT_VCVARS%" set "VCVARS=%BT_VCVARS%"
if not defined VCVARS (
    echo [ERROR] Could not locate vcvars64.bat via vswhere or BuildTools
    exit /b 1
)

call "%VCVARS%" >nul
if errorlevel 1 (
    echo [ERROR] Failed to initialize VS x64 environment
    exit /b 1
)

set "SRC=%~dp0..\agentpod\native\agentpod_uia.cpp"
set "OUT=%~dp0..\agentpod\native\agentpod_uia.dll"
set "OBJ=%~dp0..\agentpod\native\agentpod_uia.obj"
set "PDB=%~dp0..\agentpod\native\agentpod_uia.pdb"

cl /nologo /std:c++17 /W4 /permissive- /O2 /EHsc /MT /Zi /guard:cf /LD "%SRC%" /Fo"%OBJ%" /Fe"%OUT%" /Fd"%PDB%" ole32.lib oleaut32.lib user32.lib uiautomationcore.lib /link /DEBUG /DYNAMICBASE /NXCOMPAT /HIGHENTROPYVA
set "RC=%errorlevel%"
del /q "%OBJ%" "%~dp0..\agentpod\native\agentpod_uia.exp" "%~dp0..\agentpod\native\agentpod_uia.lib" 2>nul
if %RC% neq 0 exit /b %RC%
echo [OK] Built %OUT%
