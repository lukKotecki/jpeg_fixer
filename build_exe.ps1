$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

py -m pip install -r requirements-build.txt
py -m PyInstaller --noconfirm --clean JPEG_Fixer.spec
Copy-Item -Path ".\dist\JPEG_Fixer.exe" -Destination ".\JPEG_Fixer.exe" -Force

Write-Host "Built: $PSScriptRoot\JPEG_Fixer.exe"
