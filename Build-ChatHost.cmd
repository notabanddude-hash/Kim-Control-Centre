@echo off
setlocal
cd /d "%~dp0"

set "MSBUILD=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\MSBuild.exe"
if not exist "%MSBUILD%" set "MSBUILD=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\MSBuild.exe"

if not exist "%MSBUILD%" (
    echo.
    echo The .NET Framework MSBuild tools were not found.
    echo Install or enable the .NET Framework 4.8 developer tools, then retry.
    exit /b 1
)

echo Verifying the pinned Microsoft WebView2 package...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0webview2_host\Restore-WebView2Package.ps1"
if errorlevel 1 exit /b 1

"%MSBUILD%" "%~dp0webview2_host\KimChatHost.csproj" /nologo /verbosity:minimal /p:Configuration=Release /p:Platform=x64
if errorlevel 1 exit /b 1

echo.
echo Kim Chat WebView2 host built successfully.
endlocal
