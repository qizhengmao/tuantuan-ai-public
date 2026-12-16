param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot

& $Python "tools\update_pet_assets.py" --check
if ($LASTEXITCODE -ne 0) { throw "Stale web asset versions" }
$buildName = "tuantuan_voice"
& $Python -m PyInstaller --noconfirm --clean --distpath "dist_$buildName" --workpath "build_$buildName" "packaging\workbench.spec"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed"
}

$isccCandidates = @(
    "$projectRoot\output\packaging-cache\iscc\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
)
$iscc = $isccCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $iscc) {
    throw "Inno Setup 6 was not found"
}

$language = "$projectRoot\output\packaging-cache\ChineseSimplified.isl"
if (-not (Test-Path -LiteralPath $language)) {
    New-Item -Path (Split-Path -Parent $language) -ItemType Directory -Force | Out-Null
    Invoke-WebRequest -Uri 'https://raw.githubusercontent.com/jrsoftware/issrc/refs/heads/main/Files/Languages/ChineseSimplified.isl' -OutFile $language
}
if ((Get-FileHash -LiteralPath $language -Algorithm SHA256).Hash -ne 'e0b0b350e2245f3c5e65586dfe43d574f6e7f06f2261149aba284954b3fc9a8d') {
    throw "Unexpected Inno Setup translation checksum"
}
& $iscc "packaging\installer.iss"
if ($LASTEXITCODE -ne 0) {
    throw "Installer build failed"
}

Get-ChildItem -LiteralPath "release" -Filter "*.exe"
