$ErrorActionPreference = "Stop"
Set-Location "$PSScriptRoot\.."
$compiler = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
if (!(Test-Path "dist/DeskRelay/DeskRelay.exe")) { throw "Missing x64 build" }
if (!(Test-Path $compiler)) {
    choco install innosetup -y --no-progress
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup installation failed" }
}
& $compiler packaging\windows.iss
if ($LASTEXITCODE -ne 0) { throw "Installer compilation failed" }

function Invoke-CheckedProgram($File, $Arguments) {
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "$File exited with $($process.ExitCode)" }
}

$root = "$env:LOCALAPPDATA\Programs\DeskRelay"
if (Test-Path $root) { throw "Use a clean CI runner for installation tests" }
$flags = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
Invoke-CheckedProgram ".\artifacts\DeskRelay-Windows-x64-Setup.exe" $flags
$link = Join-Path ([Environment]::GetFolderPath("Programs")) "DeskRelay.lnk"
if (!(Test-Path $link)) { throw "Missing Start menu entry" }
Invoke-CheckedProgram "$root\DeskRelay.exe" "--smoke-test"
$log = Join-Path $env:LOCALAPPDATA "DeskRelay\logs\deskrelay.log"
if (!(Select-String -Path $log -SimpleMatch "smoke passed frozen=True")) {
    throw "Installed app did not finish the packaged smoke test"
}
Invoke-CheckedProgram "$root\unins000.exe" $flags
if ((Test-Path $link) -or (Test-Path "$root\DeskRelay.exe")) { throw "Uninstall failed" }
