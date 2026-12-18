$ErrorActionPreference = "Stop"

$tesseractExe = Join-Path $env:ProgramFiles "Tesseract-OCR\tesseract.exe"
if (-not (Test-Path $tesseractExe)) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget을 찾을 수 없습니다. Tesseract OCR을 수동 설치한 뒤 다시 실행하세요."
    }

    winget install --id UB-Mannheim.TesseractOCR --exact --silent `
        --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) {
        throw "Tesseract OCR 설치에 실패했습니다 (종료 코드: $LASTEXITCODE)."
    }
}

if (-not (Test-Path $tesseractExe)) {
    throw "Tesseract 실행 파일을 찾을 수 없습니다: $tesseractExe"
}

$userTessdata = Join-Path $env:LOCALAPPDATA "Tesseract-OCR\tessdata_best"
New-Item -ItemType Directory -Force -Path $userTessdata | Out-Null

foreach ($language in @("eng", "kor")) {
    $languageData = Join-Path $userTessdata "$language.traineddata"
    $languageDataUrl = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/main/$language.traineddata"
    Invoke-WebRequest -Uri $languageDataUrl -OutFile $languageData
}

[Environment]::SetEnvironmentVariable("TESSDATA_PREFIX", $userTessdata, "User")
$env:TESSDATA_PREFIX = $userTessdata

$languageOutput = (& $tesseractExe --list-langs 2>&1 | Out-String)
if ($LASTEXITCODE -ne 0 -or ($languageOutput -notmatch "(?m)^\s*kor\s*$") -or
    ($languageOutput -notmatch "(?m)^\s*eng\s*$")) {
    throw "Tesseract 언어 데이터 검증에 실패했습니다.`n$languageOutput"
}

Write-Host "Tesseract 설치 및 OCR 언어 데이터 준비 완료."
Write-Host "실행 파일: $tesseractExe"
Write-Host "언어 데이터: $userTessdata (tessdata_best: eng, kor)"
