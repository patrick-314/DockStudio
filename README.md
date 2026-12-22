# DockStudio

在 Windows 上管理分子对接项目、来源文件、任务、结果和科研配图。

## 启动

双击 [DockStudio.exe](dist/DockStudio/DockStudio.exe) 即可打开默认浏览器。移动便携版时请复制整个 `dist\DockStudio` 文件夹，保留同级的 `_internal`。

也可以运行 [DockStudio-Setup.exe](dist/DockStudio-Setup.exe)，按提示安装到当前用户的 `%LOCALAPPDATA%\Programs\DockStudio` 并创建开始菜单入口。更新前在托盘中退出旧版。

默认地址为 `http://127.0.0.1:7860/`。端口忙时自动分配，双击程序或使用托盘的“打开工作台”会打开实际地址。关闭浏览器后队列继续运行。

- [使用说明](docs/使用说明.md)
- [实测与验收报告](docs/验收报告.md)

## 环境与源码

Windows 11 x64 上使用 Node.js 24、Python 3.12 和 PowerShell 7 构建。源码入口为 `launcher.py`。前端在 `frontend`，后端在 `backend`，安装程序由 `installer.py` 生成。外部科学软件、运行库、授权和研究数据由使用者单独提供。

从源码首次构建需要安装 uv、Node.js 和 npm。在项目根目录执行以下命令。构建脚本在首次使用时创建虚拟环境、安装依赖，然后生成便携版和安装包。

```powershell
pwsh -NoProfile -File .\build.ps1
```

开发时构建前端后运行 `.\.venv\Scripts\python.exe .\launcher.py`。修改依赖后可用 `uv pip install --python .venv/Scripts/python.exe -r requirements.txt` 和 `npm.cmd --prefix frontend ci` 同步依赖。

## 原始输入预处理

在“新建任务”里选择原始蛋白和小分子，识别共晶配体或使用本机 SiteMap，核对结合盒后将预处理结果带入 Glide。详见[使用说明](docs/使用说明.md)和[增量验收记录](docs/验收报告.md)。新版便携版和安装包均已包含此入口。

下面的解析单元测试无需专业引擎。原生集成测试要求现有本机工具、许可及含 `1STP.pdb` 和 `probe.sdf` 的样例目录。为避免写入已有项目，测试脚本仅接受全新的绝对英文数据路径。若项目目录名为中文，可在项目内的隔离测试目录使用临时英文盘符。请在独立的 PowerShell 会话运行。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest tests.test_sites -v
$env:DOCKSTUDIO_HOME = Join-Path $env:TEMP ("DockStudio-prep-" + [guid]::NewGuid())
.\.venv\Scripts\python.exe -B -X utf8 -u -m tests.check_preparation "$env:LOCALAPPDATA\DockStudio\checks"
```

## 对接参数与结果

在“新建任务”按引擎调整参数，预设保存在当前项目。结果中心可回看提交时的参数、位点来源、得分和耗时。[参数面板](docs/screenshots/docking-params.png) · [运行详情](docs/screenshots/docking-detail.png)

运行 `python -B -m unittest tests.test_docking tests.test_sites -v` 可检查参数与位点处理。下方集成命令末尾追加 `--parameters` 可验证自定义参数，每轮请指定全新、独立的 `DOCKSTUDIO_HOME`，此模式不接受远程端口。

## 平台 d 图与组合排版

从结果中心选中记录，进入科研绘图，选中 PyMOL 并启用“用于平台三维出图”。平台调用本机 PyMOL，使用 Pillow 合成分组图，默认无需安装 ChimeraX。[界面](docs/screenshots/release-d-draw.png) · [排版](docs/screenshots/release-d-layout.png) · [安装版导出](docs/screenshots/release-d-export.png)

## 本机集成验证

`tests/check_workbench.py` 使用本机教学文件，创建独立示例项目、写入程序路径、运行三款引擎与两种绘图工具、保存草稿并导出。复测请指定隔离目录，使用已准备好的样例和本机已有的 Glide 教程。可在最后追加隔离实例的端口号，直接测试运行中的打包版。使用端口号时，目标服务决定数据目录。

```powershell
$env:DOCKSTUDIO_HOME = Join-Path $env:TEMP ("DockStudio-" + [guid]::NewGuid())
.\.venv\Scripts\python.exe -X utf8 -u -m tests.check_workbench "$env:LOCALAPPDATA\DockStudio\checks"
```

运行全量测试前先将 `DOCKSTUDIO_HOME` 设为新的隔离目录。`DOCKSTUDIO_TEST_SAMPLES` 可指向含 `1STP.pdb` 和 `factorXa_complex.pdb` 的样例目录，默认使用项目内的 `build/stage4-checks/samples`。后一个文件取自 Factor Xa 对接结果的 PyMOL 任务目录中的 `complex.pdb` 副本。缺少实测文件、PyMOL 或外部 ChimeraX 时，相应专项测试会跳过，需检查末尾的跳过计数。主工作台回归仅检查三款对接引擎和 PyMOL、LID。

```powershell
$env:DOCKSTUDIO_HOME = Join-Path $env:TEMP ("DockStudio-unit-" + [guid]::NewGuid())
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_*.py" -v
```

依赖版本见 `requirements.txt` 和 `frontend/package-lock.json`。主要组件包括 FastAPI、Uvicorn、SQLite、Pillow、pystray、React、Mol*、RDKit.js、Lucide 和 DM Sans。内置模板缩略图由本地 PyMOL 基于 1STP 示例渲染。
