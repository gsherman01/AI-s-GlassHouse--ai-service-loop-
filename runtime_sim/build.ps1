# build.ps1 - compile runtime_sim.cpp with MSVC, from a plain PowerShell window.
# vswhere finds Visual Studio; vcvars64.bat puts cl.exe and its include/lib paths on PATH for one cmd call.
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { Write-Error 'No Visual Studio with the C++ tools found.'; exit 1 }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
Push-Location $PSScriptRoot
try {
    cmd /c "`"$vcvars`" >nul 2>&1 && cl /nologo /std:c++17 /EHsc /W4 /permissive- runtime_sim.cpp"
    if ($LASTEXITCODE -eq 0) { Remove-Item runtime_sim.obj -ErrorAction SilentlyContinue }
    exit $LASTEXITCODE
} finally { Pop-Location }
