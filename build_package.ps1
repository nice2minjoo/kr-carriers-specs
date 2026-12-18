$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$version = if ($env:CARRIER_SPECS_VERSION) { $env:CARRIER_SPECS_VERSION } else { "1.0.0" }
$pythonLauncher = Get-Command py -ErrorAction SilentlyContinue
if (-not $pythonLauncher) {
    throw "Python Launcher is required. Install Python 3.11 x64."
}

$pythonCheck = & py -3.11 -c "import struct,sys; print(sys.version_info[:2]); print(struct.calcsize('P') * 8)"
if ($LASTEXITCODE -ne 0 -or $pythonCheck[-1] -ne "64") {
    throw "Package builds require Python 3.11 x64. Python 3.8 32-bit cannot build the PySide6 app."
}

$tesseractCandidates = @()
if ($env:ProgramFiles) {
    $tesseractCandidates += Join-Path $env:ProgramFiles "Tesseract-OCR"
}
if (${env:ProgramFiles(x86)}) {
    $tesseractCandidates += Join-Path ${env:ProgramFiles(x86)} "Tesseract-OCR"
}
if ($env:LOCALAPPDATA) {
    $tesseractCandidates += Join-Path $env:LOCALAPPDATA "Programs\CarrierSpecsTool\_internal\tesseract"
}
$tesseractRoot = $tesseractCandidates |
    Where-Object { Test-Path -LiteralPath (Join-Path $_ "tesseract.exe") } |
    Select-Object -First 1
if (-not $tesseractRoot) {
    throw "Tesseract was not found. Run setup_ocr.ps1 first."
}

$modelCandidates = @()
if ($env:LOCALAPPDATA) {
    $modelCandidates += Join-Path $env:LOCALAPPDATA "Tesseract-OCR\tessdata_best"
}
if ($env:TESSDATA_PREFIX) {
    $modelCandidates += $env:TESSDATA_PREFIX
}
$modelCandidates += Join-Path $tesseractRoot "tessdata_best"
$modelRoot = $modelCandidates |
    Where-Object {
        (Test-Path -LiteralPath (Join-Path $_ "kor.traineddata")) -and
        (Test-Path -LiteralPath (Join-Path $_ "eng.traineddata"))
    } |
    Select-Object -First 1
if (-not $modelRoot) {
    throw "The tessdata_best kor/eng models were not found. Run setup_ocr.ps1 first."
}

$runtime = Join-Path $root "build\runtime\tesseract"
if (Test-Path -LiteralPath $runtime) {
    Remove-Item -LiteralPath $runtime -Recurse -Force
}
$runtimeData = Join-Path $runtime "tessdata_best"
New-Item -ItemType Directory -Force -Path $runtimeData | Out-Null
Copy-Item -LiteralPath (Join-Path $tesseractRoot "tesseract.exe") -Destination $runtime
Get-ChildItem -LiteralPath $tesseractRoot -Filter "*.dll" -File |
    Copy-Item -Destination $runtime
foreach ($language in @("kor", "eng")) {
    Copy-Item -LiteralPath (Join-Path $modelRoot "$language.traineddata") -Destination $runtimeData
}
$installedData = Join-Path $tesseractRoot "tessdata"
if (-not (Test-Path -LiteralPath $installedData)) {
    $installedData = Join-Path $tesseractRoot "tessdata_best"
}
foreach ($directory in @("configs", "tessconfigs")) {
    $sourceDirectory = Join-Path $installedData $directory
    if (Test-Path -LiteralPath $sourceDirectory) {
        Copy-Item -LiteralPath $sourceDirectory -Destination $runtimeData -Recurse
    }
}

$venv = Join-Path $root ".venv-build"
$venvPython = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    & py -3.11 -m venv $venv
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the build virtual environment."
    }
}
& $venvPython -m pip install -r (Join-Path $root "requirements-build.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Installing build dependencies failed."
}

$dist = Join-Path $root "build\dist"
$work = Join-Path $root "build\pyinstaller-work"
$spec = Join-Path $root "build\spec"
$runtimeArgument = "$runtime;tesseract"
$wordScriptArgument = "$(Join-Path $root 'carrier_specs\word_to_pdf.ps1');carrier_specs"
# Shiboken's signature bootstrap imports this standard-library module dynamically.
& $venvPython -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name "CarrierSpecsTool" `
    --contents-directory "_internal" `
    --distpath $dist `
    --workpath $work `
    --specpath $spec `
    --add-data $runtimeArgument `
    --add-data $wordScriptArgument `
    --hidden-import __future__ `
    (Join-Path $root "app.py")
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller packaging failed."
}

$appDirectory = Join-Path $dist "CarrierSpecsTool"
$appExecutable = Join-Path $appDirectory "CarrierSpecsTool.exe"
if (-not (Test-Path -LiteralPath $appExecutable)) {
    throw "The packaged app executable was not created: $appExecutable"
}
$smokeTest = Start-Process -FilePath $appExecutable -WorkingDirectory $appDirectory -PassThru
$smokeDeadline = (Get-Date).AddSeconds(30)
do {
    Start-Sleep -Milliseconds 250
    $smokeTest.Refresh()
    if ($smokeTest.HasExited) {
        throw "The packaged app exited before its main window opened."
    }
} until ($smokeTest.MainWindowHandle -ne 0 -or (Get-Date) -ge $smokeDeadline)
if ($smokeTest.MainWindowHandle -eq 0) {
    Stop-Process -Id $smokeTest.Id -ErrorAction SilentlyContinue
    throw "The packaged app did not open its main window within 30 seconds."
}
$smokeTest.CloseMainWindow() | Out-Null
if (-not $smokeTest.WaitForExit(5000)) {
    Stop-Process -Id $smokeTest.Id -ErrorAction SilentlyContinue
}
Copy-Item -LiteralPath (Join-Path $root "THIRD_PARTY_NOTICES.txt") -Destination $appDirectory
$licenseDirectory = Join-Path $appDirectory "licenses"
New-Item -ItemType Directory -Force -Path $licenseDirectory | Out-Null
$tesseractLicense = Join-Path $tesseractRoot "doc\LICENSE"
if (-not (Test-Path -LiteralPath $tesseractLicense) -and $env:LOCALAPPDATA) {
    $tesseractLicense = Join-Path $env:LOCALAPPDATA `
        "Programs\CarrierSpecsTool\licenses\Tesseract-LICENSE.txt"
}
if (-not (Test-Path -LiteralPath $tesseractLicense)) {
    throw "The Tesseract license text was not found."
}
Copy-Item -LiteralPath $tesseractLicense `
    -Destination (Join-Path $licenseDirectory "Tesseract-LICENSE.txt")
$tessdataLicense = ""
if ($env:LOCALAPPDATA) {
    $tessdataLicense = Join-Path $env:LOCALAPPDATA `
        "Programs\CarrierSpecsTool\licenses\tessdata_best-LICENSE.txt"
}
if ($tessdataLicense -and (Test-Path -LiteralPath $tessdataLicense)) {
    Copy-Item -LiteralPath $tessdataLicense `
        -Destination (Join-Path $licenseDirectory "tessdata_best-LICENSE.txt")
} else {
    Invoke-WebRequest `
        -Uri "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/main/LICENSE" `
        -OutFile (Join-Path $licenseDirectory "tessdata_best-LICENSE.txt")
}
Invoke-WebRequest `
    -Uri "https://www.gnu.org/licenses/lgpl-3.0.txt" `
    -OutFile (Join-Path $licenseDirectory "LGPL-3.0.txt")
$sitePackages = Join-Path $venv "Lib\site-packages"
$pymupdfLicense = Get-ChildItem -LiteralPath $sitePackages -Directory -Filter "PyMuPDF-*.dist-info" |
    Select-Object -First 1
$pyinstallerLicense = Get-ChildItem -LiteralPath $sitePackages -Directory -Filter "pyinstaller-*.dist-info" |
    Select-Object -First 1
if (-not $pymupdfLicense -or -not $pyinstallerLicense) {
    throw "Required third-party license files were not found in the build environment."
}
Copy-Item -LiteralPath (Join-Path $pymupdfLicense.FullName "COPYING") `
    -Destination (Join-Path $licenseDirectory "PyMuPDF-COPYING.txt")
Copy-Item -LiteralPath (Join-Path $pyinstallerLicense.FullName "COPYING.txt") `
    -Destination (Join-Path $licenseDirectory "PyInstaller-COPYING.txt")

$compilerCandidates = @()
$command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if ($command) {
    $compilerCandidates += $command.Source
}
if (${env:ProgramFiles(x86)}) {
    $compilerCandidates += Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
}
if ($env:ProgramFiles) {
    $compilerCandidates += Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"
}
if ($env:LOCALAPPDATA) {
    $compilerCandidates += Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"
}
$compiler = $compilerCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $compiler) {
    throw "Inno Setup 6 ISCC.exe was not found. Install Inno Setup 6 on the build PC."
}

$installerOutput = Join-Path $root "build\installer"
New-Item -ItemType Directory -Force -Path $installerOutput | Out-Null
& $compiler "/DAppVersion=$version" (Join-Path $root "installer\CarrierSpecsTool.iss")
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup failed to create the installer."
}

Write-Host ""
Write-Host "Installer created:"
Write-Host (Join-Path $installerOutput "CarrierSpecsTool-Setup-x64.exe")
