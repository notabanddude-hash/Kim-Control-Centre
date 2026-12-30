$ErrorActionPreference = "Stop"

$version = "1.0.4443.33"
$packageName = "Microsoft.Web.WebView2"
$packageRoot = Join-Path $PSScriptRoot ".packages"
$packageFile = Join-Path $packageRoot "$packageName.$version.nupkg"
$packageDirectory = Join-Path $packageRoot "$packageName.$version"
$packageUrl = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg"
$expectedHash = "iNDOkbiSHNefKVZGSZcs6gMuyCIAd874TL/OIjkQV0Bh40VZDe08eBF/DNA1DAWnvnQqpVyHbj2LGdP4NKpwOQ=="

New-Item -ItemType Directory -Force -Path $packageRoot | Out-Null

if (-not (Test-Path $packageFile)) {
    Invoke-WebRequest -Uri $packageUrl -OutFile $packageFile -UseBasicParsing
}

$expectedHex = [BitConverter]::ToString(
    [Convert]::FromBase64String($expectedHash)
).Replace("-", "")
$actualHash = (Get-FileHash -Path $packageFile -Algorithm SHA512).Hash

if ($actualHash -ne $expectedHex) {
    throw "The WebView2 package SHA-512 hash did not match NuGet's published hash."
}

if (-not (Test-Path (Join-Path $packageDirectory "lib\net462\Microsoft.Web.WebView2.WinForms.dll"))) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory($packageFile, $packageDirectory)
}

Write-Output "WebView2 package $version is verified and ready."
