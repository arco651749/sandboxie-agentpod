@echo off
setlocal
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 (
    echo [ERROR] Failed to initialize VS 2022 x64 environment
    exit /b 1
)
set SRC=%~dp0..\agentpod\native\agentpod_dxgi.cpp
set OUT=%~dp0..\agentpod\native\agentpod_dxgi.dll
set OBJ=%~dp0..\agentpod\native\agentpod_dxgi.obj
cl /nologo /O2 /EHsc /MD /LD "%SRC%" /Fo"%OBJ%" /Fe"%OUT%" d3d11.lib dxgi.lib windowscodecs.lib ole32.lib oleaut32.lib user32.lib
set RC=%errorlevel%
del /q "%OBJ%" "%~dp0..\agentpod\native\agentpod_dxgi.exp" "%~dp0..\agentpod\native\agentpod_dxgi.lib" 2>nul
if %RC% neq 0 exit /b %RC%
echo [OK] Built %OUT%
