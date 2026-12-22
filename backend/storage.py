import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path

from .engines import DEFAULTS, LOCAL

ROOT = Path(os.getenv("DOCKSTUDIO_HOME", LOCAL))
ROOT.mkdir(parents=True, exist_ok=True)
WORK = ROOT / "work"
WORK.mkdir(exist_ok=True)
LOCK = threading.RLock()
EVENT = threading.Condition()
revision = 0


def uid():
    return uuid.uuid4().hex[:20]


def notify():
    global revision
    with EVENT:
        revision += 1
        EVENT.notify_all()


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def config():
    with LOCK:
        p = ROOT / "settings.json"
        if not p.exists():
            write_json(
                p,
                dict(
                    programs=DEFAULTS,
                    checks={},
                    projects={},
                    storage=str(ROOT / "projects"),
                ),
            )
        data = json.loads(p.read_text(encoding="utf8"))
        data["programs"] = {**DEFAULTS, **data.get("programs", {})}
        return data


def configure(**changes):
    with LOCK:
        data = config()
        data.update(changes)
        write_json(ROOT / "settings.json", data)
        notify()


def clean_name(value):
    name = (
        re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", str(value)).strip(" .")[:120].strip(" .")
    )
    if not name or re.fullmatch(r"(?i)(CON|NUL|AUX|PRN|COM\d|LPT\d)(?:\..*)?", name):
        raise ValueError("请填写有效名称")
    return name


def project(pid):
    info = config()["projects"].get(pid)
    if not info:
        raise ValueError("项目不存在")
    root = Path(info["root"])
    if not (root / "project.sqlite").exists():
        raise ValueError("项目路径已失效，请从备份恢复")
    return root


@contextmanager
def database(root):
    conn = sqlite3.connect(root / "project.sqlite", timeout=15)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def create(name, desc="", restored=None):
    name = clean_name(name)
    with LOCK:
        cfg = config()
        pid = uid()
        root = Path(cfg["storage"]) / (name[:42] + "-" + pid[:7])
        root.mkdir(parents=True)
        try:
            with database(root) as db:
                db.execute(
                    "CREATE TABLE items(id TEXT PRIMARY KEY, kind TEXT, data TEXT NOT NULL)"
                )
                if restored:
                    restored(root, db)
            cfg["projects"][pid] = dict(
                id=pid,
                name=name,
                desc=desc,
                root=str(root),
                created=time.time(),
                archived=False,
            )
            configure(projects=cfg["projects"])
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise
        return pid


def put(db, item):
    db.execute(
        "INSERT INTO items VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
        (
            item["id"],
            item["kind"],
            json.dumps(item, ensure_ascii=False, allow_nan=False),
        ),
    )


def save(root, *items):
    with database(root) as db:
        for item in items:
            put(db, item)
    notify()


def record(kind, name, **fields):
    return dict(
        id=uid(), kind=kind, name=clean_name(name), created=time.time(), **fields
    )


def items(root, kind=None):
    with database(root) as db:
        rows = (
            db.execute("SELECT data FROM items ORDER BY rowid DESC")
            if not kind
            else db.execute(
                "SELECT data FROM items WHERE kind=? ORDER BY rowid DESC", (kind,)
            )
        )
        return [json.loads(row[0]) for row in rows]


def item(root, key):
    with database(root) as db:
        row = db.execute("SELECT data FROM items WHERE id=?", (key,)).fetchone()
    if not row:
        raise ValueError("记录不存在")
    return json.loads(row[0])


def update(root, key, **fields):
    with LOCK:
        info = item(root, key)
        info.update(fields)
        save(root, info)
        return info


def local_path(root, rel):
    path = (root / rel).resolve()
    if not path.is_relative_to(root.resolve()) or not rel or path == root.resolve():
        raise ValueError("项目文件路径无效")
    return path


def source(root, key):
    entry = item(root, key)
    p = local_path(root, entry.get("path", ""))
    if not p.is_file():
        raise ValueError("缺少文件 " + entry["name"])
    return p


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def attach(root, entry, path):
    entry.update(
        path=path.relative_to(root).as_posix(), size=path.stat().st_size, sha=sha(path)
    )
    return entry


def archive(root):
    folder = ROOT / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / (root.name + "-" + uid()[:6] + ".zip")
    manifest = items(root)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        zpath = Path(tmp) / "archive.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            paths = set()
            for row in manifest:
                for field in ("path", "log"):
                    if row.get(field):
                        paths.add(row[field])
                if row["kind"] == "job" and row["status"] in ACTIVE:
                    row.update(
                        status="待核对", message="备份时任务尚未结束，请核对后再重试"
                    )
                if row["kind"] == "job" and row["status"] in (
                    "已完成",
                    "失败",
                    "已取消",
                ):
                    run = root / "runs" / row["id"]
                    paths.update(
                        p.relative_to(root).as_posix()
                        for p in run.glob("*")
                        if p.is_file() and p.suffix.lower() in ALLOWED
                    )
            for rel in paths:
                path = local_path(root, rel)
                if path.is_file():
                    z.write(path, rel)
            z.writestr("project.json", json.dumps(manifest, ensure_ascii=False))
        zpath.replace(target)
    return target


ACTIVE = ("排队中", "运行中", "取消中")
ALLOWED = {
    ".pdb",
    ".pdbqt",
    ".mol",
    ".mol2",
    ".sdf",
    ".cif",
    ".mmcif",
    ".mae",
    ".maegz",
    ".gz",
    ".dlg",
    ".csv",
    ".smi",
    ".smiles",
    ".xyz",
    ".map",
    ".fld",
    ".zip",
    ".png",
    ".webp",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".pdf",
    ".log",
    ".txt",
    ".xml",
    ".in",
    ".json",
}


def restore(stream, name, desc):
    def populate(root, db):
        with zipfile.ZipFile(stream) as z:
            if sum(e.file_size for e in z.infolist()) > shutil.disk_usage(root).free:
                raise ValueError("可用磁盘空间不足")
            rows = json.loads(z.read("project.json"))
            for entry in z.infolist():
                rel = entry.filename
                if rel == "project.json" or entry.is_dir():
                    continue
                path = local_path(root, rel)
                if (
                    rel.split("/")[0] not in ("assets", "runs", "figures", "exports")
                    or path.suffix.lower() not in ALLOWED
                    or ":" in rel
                ):
                    raise ValueError("备份包含不支持的文件")
                path.parent.mkdir(parents=True, exist_ok=True)
                with z.open(entry) as f, path.open("xb") as out:
                    shutil.copyfileobj(f, out)
            for row in rows:
                if not re.fullmatch("[a-f0-9]{20}", row["id"]):
                    raise ValueError("损坏的备份编号")
                for field in ("path", "log"):
                    if row.get(field):
                        local_path(root, row[field])
                if row.get("path"):
                    path = local_path(root, row["path"])
                    if path.is_file() and row.get("sha") and sha(path) != row["sha"]:
                        raise ValueError("文件摘要不匹配 " + row["name"])
                if row["kind"] == "job" and row["status"] in ACTIVE:
                    row["status"] = "待核对"
                put(db, row)

    return create(name, desc, populate)
