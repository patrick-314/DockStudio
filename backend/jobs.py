import math
import re
import shutil
import tempfile
import threading
import time
import traceback
from pathlib import Path

import psutil
from PIL import Image

from . import chimerax, docking, illustrative, preparation
from . import engines as eng
from . import storage as st

WORKING = {}
WAKE = threading.Event()
STOP = threading.Event()


def validate_style(style, engine=""):
    if not re.fullmatch("#[0-9a-fA-F]{6}", style.get("color", "")):
        raise ValueError("无效颜色")
    if not 320 <= int(style["width"]) <= 6000 or not 6 <= int(style["fontSize"]) <= 70:
        raise ValueError("宽度范围 320–6000，字号范围 6–70")
    cleaned = dict(
        width=int(style["width"]),
        fontSize=int(style["fontSize"]),
        color=style["color"],
        bg=style["bg"],
        focus=bool(style["focus"]),
        labels=bool(style["labels"]),
        template=str(style.get("template", "")),
    )
    if engine == "chimerax":
        cleaned.update(chimerax.normalize_style(style))
    elif engine == "pymol" and style.get("illustrative"):
        cleaned.update(illustrative.normalize_style(style))
    return cleaned


def ext(root, identifier, allowed):
    file = st.source(root, identifier)
    if file.suffix.lower() not in allowed:
        raise ValueError("文件格式与工具要求不符 " + file.name)
    return file


def grid_files(field):
    refs = re.findall(r"file=([^\s]+)", field.read_text(errors="ignore"))
    if not refs or any(Path(name).name != name for name in refs):
        raise ValueError("请检查网格描述文件中的引用文件名")
    return sorted(set(refs))


def validate(root, data, programs):
    key = data["engine"]
    if key == "prepare":
        return preparation.validate(root, data, programs["glide"])
    eng.check_program(key, programs[key])
    if key in ("lid", "pymol", "chimerax"):
        data["style"] = validate_style(data["style"], key)
        ext(root, data["result"], eng.STRUCTURES)
        return
    data["params"] = docking.normalize(key, data.get("params", {}))
    if key == "glide":
        ext(root, data["ligand"], {".maegz", ".mae", ".gz", ".sdf", ".mol2"})
        ext(root, data["protein"], {".zip"})
        return
    ext(root, data["ligand"], {".pdbqt"})
    ext(root, data["protein"], {".pdbqt"})
    if key == "vina":
        box = data["box"]
        if set(box) != {
            prefix + "_" + axis for axis in "xyz" for prefix in ("size", "center")
        }:
            raise ValueError("请完整填写 Vina 空间坐标")
        for name, value in box.items():
            if (
                value is None
                or not math.isfinite(float(value))
                or (name.startswith("size") and float(value) <= 0)
            ):
                raise ValueError("请核对 " + name)
            box[name] = float(value)
    if key == "gpu":
        field = ext(root, data["grid"], {".fld"})
        refs = grid_files(field)
        selected = {}
        for identifier in data["maps"]:
            name = ext(root, identifier, {".xyz", ".map"}).name.casefold()
            if name in selected:
                raise ValueError("请为同名网格文件选择一个版本 " + name)
            selected[name] = identifier
        missing = [name for name in refs if name.casefold() not in selected]
        if missing:
            raise ValueError("缺少配套文件 " + ", ".join(missing))
        data["maps"] = [selected[name.casefold()] for name in refs]


def submit(root, requests, request_id):
    if not requests or not request_id:
        raise ValueError("请选择至少一个任务")
    with st.LOCK:
        previous = [r for r in st.items(root, "job") if r["request"] == request_id]
        if previous:
            return previous
        settings = st.config()
        rows = []
        for obj in requests:
            data = dict(obj["data"])
            validate(root, data, settings["programs"])
            engine = data["engine"]
            if engine in docking.SCHEMA:
                field = (
                    st.source(root, data["grid"]).read_text(errors="replace")
                    if engine == "gpu"
                    else ""
                )
                data["site"] = docking.site_info(
                    data, lambda k: st.item(root, k), field
                )
            rows.append(
                st.record(
                    "job",
                    obj["name"],
                    engine=engine,
                    data=data,
                    request=request_id,
                    batch=obj.get("batch") or request_id,
                    attempt=obj.get("attempt", 1),
                    parent=obj.get("parent"),
                    program=settings["programs"][
                        "glide" if engine == "prepare" else engine
                    ],
                    version=settings["checks"].get(engine, {}).get("version", "待核对"),
                    status="排队中",
                    message="",
                )
            )
        st.save(root, *rows)
        WAKE.set()
        return rows


def cancel(root, key):
    with st.LOCK:
        job = st.item(root, key)
        if job["status"] == "排队中":
            st.update(root, key, status="已取消", finished=time.time())
        elif key in WORKING:
            st.update(root, key, status="取消中")
            WORKING[key].set()
        else:
            raise ValueError("任务状态已更新，请刷新")


def run(root, row, cancellation):
    key = row["id"]
    workspace = st.WORK / key
    workdir = root / "runs" / key
    data = row["data"]
    engine = row["engine"]
    programs = st.config()["programs"]
    program_key = "glide" if engine == "prepare" else engine
    programs[program_key] = row["program"]
    prepared = None
    saved = []
    message = ""
    status = "失败"

    def source(ref):
        return st.source(root, ref)

    def call(exe, args):
        if cancellation.is_set():
            raise InterruptedError()
        eng.execute(
            exe,
            args,
            workspace,
            cancellation,
            lambda pid, t: st.update(root, key, pid=pid, pidtime=t),
        )

    try:
        workspace.mkdir(parents=True)
        validate(root, data, programs)
        version = eng.inspect_program(program_key, row["program"], workspace)
        st.update(root, key, version=version)
        if engine == "prepare":
            saved, prepared = preparation.run(root, row, workspace, call, version)
            output = []
            if not prepared.get("grid"):
                message = "未找到候选位点，请手动设置结合盒后生成网格"
        elif engine in ("pymol", "lid", "chimerax"):
            original = st.item(root, data["result"])
            receptor = source(original["protein"]) if original.get("protein") else None
            output = eng.render(
                data, source(original["id"]), receptor, workspace, programs, call
            )
            for p in output:
                with Image.open(p) as im:
                    im.verify()
        else:

            def run_docking(args):
                with (workspace / "run.log").open("a", encoding="utf8") as log:
                    log.write("DockStudio · " + engine + " " + " ".join(args) + "\n")
                    if engine == "glide":
                        log.write((workspace / "dock.in").read_text(encoding="ascii"))
                call(Path(row["program"]), args)

            result = eng.run_engine(data, source, workspace, run_docking)
            output = [result]
        if cancellation.is_set():
            raise InterruptedError()
        shutil.copytree(workspace, workdir)
        for asset in saved:
            st.attach(root, asset, workdir / asset["filename"])
        for p in output:
            rendering = engine in ("pymol", "lid", "chimerax")
            title = row["name"] + (" · " + p.stem if len(output) > 1 else "")
            info = st.record(
                "figure" if rendering else "result",
                title,
                job=key,
                engine=engine,
                batch=row["batch"],
                protein=data.get("protein"),
                result=data.get("result"),
                ligand=data.get("ligand"),
                filename=p.name,
                version=version,
            )
            if not rendering:
                info["score"], info["metric"] = eng.parse_score(engine, p)
                info.update(
                    params=data["params"],
                    site=data.get("site"),
                    attempt=row.get("attempt", 1),
                )
            saved.append(st.attach(root, info, workdir / p.name))
        status = "已完成"
    except InterruptedError:
        status = "已取消"
        message = "本机进程已停止"
    except Exception as e:
        message = str(e)[:640]
        if workspace.is_dir():
            with (workspace / "run.log").open("a", encoding="utf8") as log:
                traceback.print_exc(file=log)
    finally:
        if not workdir.exists() and workspace.exists():
            shutil.copytree(workspace, workdir)
        log = workdir / "run.log"
        with st.LOCK:
            if cancellation.is_set() and status == "已完成":
                status = "已取消"
            updated = st.item(root, key)
            if status == "已完成" and prepared:
                updated["prepared"] = prepared
            updated.update(
                status=status,
                message=message,
                finished=time.time(),
                log=log.relative_to(root).as_posix() if log.is_file() else "",
            )
            if status == "已完成" and engine in docking.SCHEMA:
                for record in saved:
                    record.update(
                        started=updated.get("started"), finished=updated["finished"]
                    )
            st.save(root, updated, *(saved if status == "已完成" else []))
        shutil.rmtree(workspace, ignore_errors=True)


def unfinished():
    for project in st.config()["projects"].values():
        root = Path(project["root"])
        if (root / "project.sqlite").exists():
            for row in st.items(root, "job"):
                if row["status"] in st.ACTIVE:
                    yield root, row


def recover():
    for root, row in unfinished():
        if row["status"] == "排队中":
            continue
        active = False
        if row.get("pid"):
            try:
                active = psutil.Process(row["pid"]).create_time() == row.get("pidtime")
            except psutil.NoSuchProcess:
                pass
        source = st.WORK / row["id"]
        dst = root / "runs" / row["id"]
        if source.is_dir() and not active and not dst.exists():
            shutil.copytree(source, dst)
        reason = (
            "原进程仍在运行，请核对后重试"
            if active
            else "上次意外退出，请检查已保留的输出文件"
        )
        st.update(root, row["id"], status="待核对", message=reason)


def loop(rendering):
    while not STOP.is_set():
        try:
            with st.LOCK:
                choices = [
                    (root, row)
                    for root, row in unfinished()
                    if row["status"] == "排队中"
                    and (row["engine"] in ("lid", "pymol", "chimerax")) == rendering
                ]
                if choices:
                    root, row = min(choices, key=lambda it: it[1]["created"])
                    key = row["id"]
                    event = WORKING[key] = threading.Event()
                    st.update(root, key, status="运行中", started=time.time())
            if not choices:
                WAKE.wait(3)
                WAKE.clear()
                continue
            try:
                run(root, row, event)
            except Exception as e:
                st.update(root, key, status="待核对", message="文件保存异常 " + str(e))
            finally:
                with st.LOCK:
                    WORKING.pop(key, None)
        except Exception:
            traceback.print_exc()
            time.sleep(2)


def start():
    recover()
    STOP.clear()
    for rendering in (True, False):
        threading.Thread(target=loop, args=(rendering,), daemon=True).start()


def prepare_view(root, identifier):
    entry = st.item(root, identifier)
    file = st.source(root, identifier)
    if file.suffix.lower() not in (".pdbqt", ".dlg", ".mae", ".maegz", ".gz"):
        return file
    cache = root / "preview" / (identifier + ".pdb")
    if cache.is_file():
        return cache
    receptor = st.source(root, entry["protein"]) if entry.get("protein") else None
    converter = (
        Path(st.config()["programs"]["glide"]).parent / "utilities/structconvert.exe"
    )
    with tempfile.TemporaryDirectory(dir=st.WORK) as folder:
        directory = Path(folder)
        scene = eng.prepare_scene(
            file,
            receptor,
            directory,
            converter,
            lambda exe, args: eng.execute(
                exe, args, directory, threading.Event(), lambda *_: None
            ),
        )
        cache.parent.mkdir(exist_ok=True)
        temp = cache.with_suffix("." + st.uid())
        shutil.copyfile(scene, temp)
        temp.replace(cache)
    return cache


def compound_preview(root, identifier):
    """Read the first molecule in a format that the local RDKit viewer accepts."""
    raw = st.source(root, identifier)
    if raw.suffix.lower() in (".smi", ".smiles", ".mol", ".sdf"):
        return raw
    cache = root / "preview" / (identifier + ".sdf")
    if cache.is_file():
        return cache
    converter = (
        Path(st.config()["programs"]["glide"]).parent / "utilities/structconvert.exe"
    )
    if not converter.exists():
        raise ValueError("未找到本机格式转换程序")
    with tempfile.TemporaryDirectory(dir=st.WORK) as tmp:
        directory = Path(tmp)
        if raw.suffix.lower() == ".pdbqt":
            raw = prepare_view(root, identifier)
        original = eng.copy_input(raw, directory, "compound")
        eng.execute(
            converter,
            [original.name, "compound.sdf"],
            directory,
            threading.Event(),
            lambda *_: None,
        )
        first = next(iter(sorted(directory.glob("compound*.sdf"))), None)
        if not first:
            raise ValueError("文件无法生成二维缩略图")
        cache.parent.mkdir(exist_ok=True)
        temp = cache.with_suffix("." + st.uid())
        shutil.copyfile(first, temp)
        temp.replace(cache)
    return cache
