import asyncio
import os
import secrets
import shutil
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import psutil
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from starlette.background import BackgroundTask

from . import engines as eng
from . import docking, jobs
from . import storage as st
from .figures import compose

TOKEN = secrets.token_urlsafe(30)
BASE = Path(__file__).resolve().parent.parent
FRONT = BASE / "frontend" / "dist"


@asynccontextmanager
async def lifecycle(app):
    with st.LOCK:
        if not st.config()["projects"]:
            st.create("我的项目", "本地工作区")
    jobs.start()
    yield
    jobs.STOP.set()
    jobs.WAKE.set()


app = FastAPI(lifespan=lifecycle, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def verify(request: Request, call_next):
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    if host.split(":")[0] not in ("127.0.0.1", "localhost") or (
        origin and urlparse(origin).netloc != host
    ):
        return JSONResponse({"detail": "仅限本机访问"}, 403)
    if request.headers.get(
        "sec-fetch-site"
    ) == "cross-site" and request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "请从本地界面访问"}, 403)
    if request.method != "GET" and request.headers.get("x-dock-session") != TOKEN:
        return JSONResponse({"detail": "会话已更新，请刷新页面"}, 403)
    try:
        response = await call_next(request)
    except Exception as e:
        return JSONResponse({"detail": str(e)[:620] or "操作失败"}, 400)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if request.url.path.startswith("/api"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/state")
def state(project: str = ""):
    cfg = st.config()
    projects = list(cfg.pop("projects").values())
    default = next((p for p in reversed(projects) if not p["archived"]), projects[-1])
    selected = next((p for p in projects if p["id"] == project), default)
    root = Path(selected["root"])
    rows = st.items(root) if (root / "project.sqlite").exists() else []
    for r in rows:
        if r.get("path"):
            r["missing"] = not st.local_path(root, r["path"]).is_file()
    paths = {k: eng.detect(k, v) for k, v in cfg["programs"].items()}
    if paths != cfg["programs"]:
        st.configure(programs=paths)
        cfg["programs"] = paths
    installed = {k: Path(p).is_file() for k, p in paths.items()}
    return dict(
        config=cfg,
        projects=projects,
        project=selected,
        rows=[r for r in rows if r["kind"] != "dockPreset"],
        docking=docking.SCHEMA,
        dockPresets=[
            r for r in rows if r["kind"] == "dockPreset" and not r.get("archived")
        ],
        installed=installed,
        token=TOKEN,
        missing=not (root / "project.sqlite").is_file(),
        rev=st.revision,
    )


@app.get("/api/monitor")
def monitor():
    memory = psutil.virtual_memory()
    disk = shutil.disk_usage(st.ROOT)
    data = dict(
        cpu=psutil.cpu_percent(interval=0.15),
        ram=memory.percent,
        mem=round(memory.total / 2**30, 1),
        free=round(disk.free / 2**30, 1),
    )
    try:
        import pynvml as nv

        nv.nvmlInit()
        try:
            handle = nv.nvmlDeviceGetHandleByIndex(0)
            vram = nv.nvmlDeviceGetMemoryInfo(handle)
            data.update(
                gpu=nv.nvmlDeviceGetUtilizationRates(handle).gpu,
                gpuName=nv.nvmlDeviceGetName(handle),
                vram=round(vram.used / 2**30, 1),
                total=round(vram.total / 2**30, 1),
            )
        finally:
            nv.nvmlShutdown()
    except Exception:
        pass
    return data


@app.get("/api/events")
async def events():
    async def stream():
        last = -1
        while True:
            if last != st.revision:
                last = st.revision
                yield f"data: {last}\n\n"
            await asyncio.sleep(0.8)

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/api/browse")
def browse(body: dict):
    import ctypes
    from ctypes import wintypes as w

    class OpenFile(ctypes.Structure):
        _fields_ = [
            ("size", w.DWORD),
            ("owner", w.HWND),
            ("instance", w.HINSTANCE),
            ("filter", w.LPCWSTR),
            ("custom", w.LPWSTR),
            ("custom_size", w.DWORD),
            ("index", w.DWORD),
            ("file", w.LPWSTR),
            ("count", w.DWORD),
            ("filetitle", w.LPWSTR),
            ("length", w.DWORD),
            ("initial", w.LPCWSTR),
            ("title", w.LPCWSTR),
            ("flags", w.DWORD),
            ("offset", w.WORD),
            ("ext", w.WORD),
            ("default", w.LPCWSTR),
            ("data", w.LPARAM),
            ("hook", ctypes.c_void_p),
            ("template", w.LPCWSTR),
            ("reserved", ctypes.c_void_p),
            ("reserved2", w.DWORD),
            ("flags2", w.DWORD),
        ]

    buffer = ctypes.create_unicode_buffer(4096)
    dialog = OpenFile(
        size=ctypes.sizeof(OpenFile),
        file=ctypes.cast(buffer, w.LPWSTR),
        filter="Windows 程序\0*.exe\0\0",
        count=4096,
        title="选择 " + eng.NAMES[body["key"]],
        flags=0x1808,
    )
    ok = ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(dialog))
    return {"path": buffer.value if ok else ""}


@app.post("/api/settings")
def settings(body: dict):
    if "storage" in body:
        path = Path(body["storage"])
        if not path.is_absolute() or str(path).startswith("\\\\"):
            raise ValueError("请选择本机绝对路径")
        path.mkdir(exist_ok=True, parents=True)
        st.configure(storage=str(path))
        return {}
    key = body["key"]
    path = body.get("path", "").strip().strip('"') or eng.detect(key, eng.DEFAULTS[key])
    eng.check_program(key, path)
    try:
        with tempfile.TemporaryDirectory(dir=st.WORK) as tmp:
            version = eng.inspect_program(key, path, tmp)
        status = {"version": version, "time": time.time()}
    except Exception as exc:
        status = {"error": str(exc), "time": time.time()}
    with st.LOCK:
        cfg = st.config()
        cfg["programs"][key] = path
        cfg["checks"][key] = status
        st.configure(programs=cfg["programs"], checks=cfg["checks"])
    return status


@app.post("/api/projects")
def projects(body: dict):
    action = body.get("action")
    if action == "create":
        return {"id": st.create(body["name"], body.get("desc", ""))}
    pid = body["id"]
    root = st.project(pid)
    if action == "open":
        os.startfile(root)
    elif action == "clone":
        archive = st.archive(root)
        try:
            with archive.open("rb") as f:
                return {"id": st.restore(f, body["name"], body.get("desc", ""))}
        finally:
            archive.unlink(missing_ok=True)
    else:
        with st.LOCK:
            cfg = st.config()
            p = cfg["projects"][pid]
            if action == "archive":
                p["archived"] = not p["archived"]
            else:
                p.update(name=st.clean_name(body["name"]), desc=body.get("desc", ""))
            st.configure(projects=cfg["projects"])
    return {}


@app.get("/api/{pid}/backup")
def backup(pid: str):
    root = st.project(pid)
    archive = st.archive(root)
    return FileResponse(
        archive,
        filename=root.name + ".zip",
        background=BackgroundTask(archive.unlink, missing_ok=True),
    )


@app.post("/api/{pid}/upload")
def upload(
    pid: str,
    kind: str = Form(),
    engine: str = Form(""),
    protein: str = Form(""),
    replace: str = Form(""),
    files: list[UploadFile] = File(),
):
    if kind == "restore":
        return {
            "project": st.restore(
                files[0].file, Path(files[0].filename).stem, "从备份恢复"
            )
        }
    root = st.project(pid)
    if kind not in ("compound", "protein", "result", "figure") and not replace:
        raise ValueError("未知类型")
    previous = st.items(root, kind)
    known = {
        (row.get("sha"), row.get("filename")): row
        for row in previous
        if row.get("path") and st.local_path(root, row["path"]).exists()
    }
    report = []
    imported = []
    for f in files:
        name = st.clean_name(Path(f.filename).name)
        ext = Path(name).suffix.lower()
        try:
            if ext not in st.ALLOWED or (
                ext in (".json", ".in", ".pdf") and not replace
            ):
                raise ValueError("暂不支持此格式")
            if kind == "figure" and ext not in (
                ".png",
                ".jpg",
                ".jpeg",
                ".webp",
                ".tiff",
                ".tif",
            ):
                raise ValueError("需要图片")
            entry = st.record(
                kind, name, filename=name, external=True, engine=engine, protein=protein
            )
            with tempfile.TemporaryDirectory(dir=st.WORK) as folder:
                tmp = Path(folder) / name
                with tmp.open("wb") as target:
                    shutil.copyfileobj(f.file, target)
                if not tmp.stat().st_size:
                    raise ValueError("空文件")
                digest = st.sha(tmp)
                if replace:
                    old = st.item(root, replace)
                    if old.get("sha") != digest or old["kind"] != kind:
                        raise ValueError("文件与原记录不匹配，请选择原始版本")
                    path = st.local_path(root, old["path"])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(tmp, path)
                    st.notify()
                    report.append([name, "已恢复"])
                    continue
                if (digest, name) in known:
                    imported.append(known[(digest, name)]["id"])
                    report.append([name, "重复，已跳过"])
                    continue
                if kind == "result":
                    try:
                        entry["score"], entry["metric"] = eng.parse_score(engine, tmp)
                    except (OSError, ValueError):
                        entry["metric"] = ""
                if kind == "figure":
                    with Image.open(tmp) as im:
                        im.verify()
                path = root / "assets" / kind / entry["id"] / name
                path.parent.mkdir(parents=True)
                shutil.copyfile(tmp, path)
                st.save(root, st.attach(root, entry, path))
                known[(digest, name)] = entry
                imported.append(entry["id"])
                report.append([name, "已导入"])
        except Exception as e:
            report.append([name, str(e)])
    return {"report": report, "ids": imported}


@app.get("/api/{pid}/sites/{key}")
def crystal_sites(pid: str, key: str):
    from .sites import crystal

    root = st.project(pid)
    path = jobs.ext(root, key, {".pdb", ".cif", ".mmcif"})
    return crystal(path)


@app.get("/api/{pid}/grid/{key}")
def grid(pid: str, key: str):
    field = jobs.ext(st.project(pid), key, {".fld"})
    return jobs.grid_files(field)


@app.get("/api/{pid}/structure/{key}")
def structure_info(pid: str, key: str):
    from . import scene_info

    root = st.project(pid)
    path = jobs.prepare_view(root, key)
    return scene_info.inspect_structure(path)


@app.get("/api/{pid}/file/{key}")
def file(
    pid: str,
    key: str,
    preview: bool = False,
    thumb: bool = False,
    diagram: bool = False,
):
    root = st.project(pid)
    if diagram:
        return FileResponse(jobs.compound_preview(root, key))
    path = jobs.prepare_view(root, key) if preview else st.source(root, key)
    if thumb:
        cache = root / "preview" / (key + ".png")
        if not cache.exists():
            cache.parent.mkdir(exist_ok=True)
            with Image.open(path) as im:
                im.thumbnail((720, 540))
                temp = cache.with_suffix("." + st.uid())
                im.convert("RGBA").save(temp, "PNG")
                temp.replace(cache)
        return FileResponse(cache)
    row = st.item(root, key)
    return FileResponse(
        path, filename=None if preview else row.get("filename", row["name"])
    )


@app.get("/api/{pid}/log/{key}")
def log(pid: str, key: str):
    root = st.project(pid)
    row = st.item(root, key)
    if row["kind"] != "job":
        raise ValueError("请选择任务")
    base = root / "runs" / key
    if row["status"] in st.ACTIVE:
        base = st.WORK / key
    parts = []
    for file in base.glob("*.log"):
        with file.open("rb") as stream:
            stream.seek(max(0, file.stat().st_size - 32000))
            parts.append(file.name + "\n" + stream.read().decode(errors="replace"))
    return {"log": "\n".join(parts)}


@app.post("/api/{pid}/batch")
def batch(pid: str, body: dict):
    root = st.project(pid)
    rows = jobs.submit(root, body["tasks"], body["id"])
    return {"count": len(rows)}


@app.post("/api/{pid}/action")
def action(pid: str, body: dict):
    root = st.project(pid)
    op = body["op"]
    if op == "saveDockPreset":
        engine = body["engine"]
        params = docking.normalize(engine, body["params"])
        name = st.clean_name(body["name"])
        if len(name) > 48:
            raise ValueError("预设名称最多 48 个字符")
        with st.LOCK:
            presets = st.items(root, "dockPreset")
            existing = next(
                (
                    p
                    for p in presets
                    if p["engine"] == engine
                    and p["name"].casefold() == name.casefold()
                    and not p.get("archived")
                ),
                None,
            )
            if existing:
                if existing["id"] != body.get("replace"):
                    raise ValueError("已有同名预设，请更名或选中该预设后更新")
                return st.update(
                    root, existing["id"], params=params, modified=time.time()
                )
            entry = st.record("dockPreset", name, engine=engine, params=params)
            st.save(root, entry)
            return entry
    if op in ("template", "layout"):
        entry = st.record(op, body["name"], value=body["value"])
        st.save(root, entry)
        return entry
    if op == "tag":
        with st.LOCK:
            values = [st.item(root, k) for k in body["ids"]]
            for value in values:
                value["tags"] = body["tags"]
            st.save(root, *values)
        return {}
    if op == "export":
        return compose(root, body["layout"], body["format"])
    key = body["key"]
    entry = st.item(root, key)
    if op == "edit":
        fields = {
            k: v
            for k, v in body.items()
            if k in ("name", "notes", "tags", "star", "archived", "camera", "protein")
        }
        if "name" in fields:
            fields["name"] = st.clean_name(fields["name"])
        if "protein" in fields:
            (root / "preview" / (key + ".pdb")).unlink(missing_ok=True)
        return st.update(root, key, **fields)
    if op == "retry" and entry["kind"] == "job":
        if entry["status"] in st.ACTIVE:
            raise ValueError("当前任务尚未结束")
        if (
            entry["status"] == "待核对"
            and entry.get("pid")
            and psutil.pid_exists(entry["pid"])
        ):
            if psutil.Process(entry["pid"]).create_time() == entry.get("pidtime"):
                raise ValueError("原进程仍在运行")
        return jobs.submit(
            root,
            [
                dict(
                    name=entry["name"],
                    data=entry["data"],
                    parent=key,
                    attempt=entry["attempt"] + 1,
                    batch=entry["batch"],
                )
            ],
            body["request"],
        )
    if op == "cancel":
        jobs.cancel(root, key)
    if op == "folder":
        folder = (
            root / "runs" / key
            if entry["kind"] == "job"
            else st.source(root, key).parent
        )
        if not folder.exists():
            folder = st.WORK / key
        os.startfile(folder)
    return {}


@app.post("/api/{pid}/download")
def download(pid: str, body: dict):
    root = st.project(pid)
    path = st.WORK / (st.uid() + ".zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for i, key in enumerate(body["ids"]):
            f = st.source(root, key)
            z.write(
                f,
                str(i + 1)
                + "_"
                + st.clean_name(st.item(root, key)["name"])
                + "/"
                + f.name,
            )
    return FileResponse(
        path,
        filename="DockStudio.zip",
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


if FRONT.is_dir():
    app.mount("/", StaticFiles(directory=FRONT, html=True), name="web")
