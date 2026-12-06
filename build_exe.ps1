# Builds dist\SpotHunter.exe - one file with Python, the app, and Hamlib's rigctld inside.
# Run from this folder in PowerShell:   powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$HamlibVersion = "4.7.2"
$HamlibName = "hamlib-w64-$HamlibVersion"
$HamlibUrl = "https://github.com/Hamlib/Hamlib/releases/download/$HamlibVersion/$HamlibName.zip"

# 1. Hamlib (download once)
if (-not (Test-Path "vendor\$HamlibName\bin\rigctld.exe")) {
    New-Item -ItemType Directory -Force "vendor\download" | Out-Null
    Write-Host "Downloading Hamlib $HamlibVersion ..."
    Invoke-WebRequest $HamlibUrl -OutFile "vendor\download\$HamlibName.zip"
    Expand-Archive "vendor\download\$HamlibName.zip" -DestinationPath "vendor" -Force
}

# 2. Only the parts of Hamlib SpotHunter needs: rigctld, its DLLs and the licence files
$min = "build\hamlib_min"
if (Test-Path $min) { Remove-Item -Recurse -Force $min }
New-Item -ItemType Directory -Force "$min\bin" | Out-Null
Copy-Item "vendor\$HamlibName\bin\rigctld.exe", "vendor\$HamlibName\bin\*.dll" "$min\bin\"
Copy-Item "vendor\$HamlibName\COPYING.LIB.txt", "vendor\$HamlibName\LICENSE.txt", "vendor\$HamlibName\README.w64-bin.txt" "$min\"

# 3. Python packages
py -3.12 -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller

# 4. Make sure the page loads without script errors before packaging it
py -3.12 tools\check_page.py
if ($LASTEXITCODE -ne 0) { throw "Page check failed - not building." }

# 5. Build
py -3.12 -m PyInstaller --noconfirm --clean --onefile --windowed --name SpotHunter `
    --add-data "spothunter\web;spothunter\web" `
    --add-data "$min;hamlib" `
    run_spothunter.py

Write-Host ""
Write-Host "Done: $PSScriptRoot\dist\SpotHunter.exe"
