$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
function Assert-BuildResult {
    if ($LASTEXITCODE -ne 0) {throw "构建失败 ($LASTEXITCODE)"}
}
$pythonPath = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $pythonPath)) {
    uv venv --python 3.12 .venv
    Assert-BuildResult
    uv pip install --python $pythonPath -r requirements.txt
    Assert-BuildResult
}
if (-not (Test-Path -LiteralPath 'frontend\node_modules')) {
    npm.cmd --prefix frontend ci --no-fund --no-audit
    Assert-BuildResult
}
npm.cmd --prefix frontend run build
Assert-BuildResult
& $pythonPath -m PyInstaller --noconfirm --log-level WARN --onedir --windowed --name DockStudio --specpath . --icon resources/dock.ico --add-data "resources/dock.ico:resources" --add-data "frontend/dist:frontend/dist" --hidden-import pystray._win32 --hidden-import uvicorn.loops.asyncio --hidden-import uvicorn.protocols.http.h11_impl --hidden-import uvicorn.lifespan.on launcher.py
Assert-BuildResult
& $pythonPath -c "import shutil; shutil.make_archive('build/application','zip','dist/DockStudio')"
Assert-BuildResult
& $pythonPath -m PyInstaller --noconfirm --log-level WARN --onefile --windowed --name DockStudio-Setup --icon resources/dock.ico --add-data "build/application.zip:." installer.py
Assert-BuildResult
