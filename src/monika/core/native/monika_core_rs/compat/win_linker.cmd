@echo off
setlocal enabledelayedexpansion

rem If MSVC libraries are already available in %LIB%, invoke rust-lld directly.
for %%D in ("%LIB:;=" "%") do (
    if exist "%%~D\msvcrt.lib" (
        rust-lld -flavor link %*
        exit /b !errorlevel!
    )
)

rem Detect newest installed Windows SDK Lib/<ver> directory.
set "SDK_VER="
for /f "delims=" %%V in ('dir /b /ad /on "C:\Program Files (x86)\Windows Kits\10\Lib\10.*" 2^>nul') do (
    if exist "C:\Program Files (x86)\Windows Kits\10\Lib\%%V\um\x64\kernel32.lib" (
        if exist "C:\Program Files (x86)\Windows Kits\10\Lib\%%V\ucrt\x64\ucrt.lib" (
            set "SDK_VER=%%V"
        )
    )
)

if "%SDK_VER%"=="" (
    echo [win_linker] Error: Neither MSVC LIB nor Windows Kits 10 SDK libraries found. 1>&2
    exit /b 1
)

set "UM_DIR=C:\Program Files (x86)\Windows Kits\10\Lib\%SDK_VER%\um\x64"
set "UCRT_DIR=C:\Program Files (x86)\Windows Kits\10\Lib\%SDK_VER%\ucrt\x64"
set "COMPAT_DIR=%~dp0"
set "SHIM_SRC=%COMPAT_DIR%crt_shim.rs"
set "OBJ_DIR=%COMPAT_DIR%..\target\compat_shim"
if not exist "%OBJ_DIR%" mkdir "%OBJ_DIR%"

set "IS_DLL=0"
for %%A in (%*) do (
    if /i "%%~A"=="/DLL" set "IS_DLL=1"
)

for %%F in ("%SHIM_SRC%") do set "SHIM_KEY=%%~zF_%%~tF"
set "SHIM_KEY=%SHIM_KEY: =_%"
set "SHIM_KEY=%SHIM_KEY::=%"
set "SHIM_KEY=%SHIM_KEY:/=%"
set "SHIM_KEY=%SHIM_KEY:-=%"
set "SHIM_KEY=%SHIM_KEY:.=%"
if "%IS_DLL%"=="1" (
    set "CFG_FLAG=dll_entry"
    set "SHIM_PREFIX=crt_dll_"
    set "SHIM_OBJ=%OBJ_DIR%\crt_dll_%SHIM_KEY%.obj"
) else (
    set "CFG_FLAG=exe_entry"
    set "SHIM_PREFIX=crt_exe_"
    set "SHIM_OBJ=%OBJ_DIR%\crt_exe_%SHIM_KEY%.obj"
)

if not exist "%SHIM_OBJ%" (
    del /q "%OBJ_DIR%\%SHIM_PREFIX%*.obj" 2>nul
    rustc --crate-type rlib --emit=obj --edition 2021 -C opt-level=2 -C panic=abort --cfg %CFG_FLAG% "%SHIM_SRC%" -o "%SHIM_OBJ%"
    if errorlevel 1 exit /b !errorlevel!
)

rust-lld -flavor link ^
    "-LIBPATH:%UM_DIR%" ^
    "-LIBPATH:%UCRT_DIR%" ^
    "/NODEFAULTLIB:msvcrt" ^
    "%SHIM_OBJ%" ^
    "ucrt.lib" ^
    "ntdll.lib" ^
    %*
exit /b %errorlevel%
