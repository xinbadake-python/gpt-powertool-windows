@echo off
setlocal
cd /d "%~dp0"
if not exist "bin\" mkdir bin
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /optimize+ /target:exe /reference:System.Web.Extensions.dll /out:bin\PowerToolTiming.exe powertool\timing-bridge.cs
exit /b %errorlevel%
