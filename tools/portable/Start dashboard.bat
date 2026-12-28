@echo off
setlocal
title Solar balloon prediction
if not exist "%~dp0python\python.exe" (
  echo Unpack the whole zip file first. Then start this file from the unpacked folder.
  echo.
  pause
  exit /b 1
)
pushd "%~dp0"
"%~dp0python\python.exe" -m shab serve --open %*
if errorlevel 1 pause
popd
