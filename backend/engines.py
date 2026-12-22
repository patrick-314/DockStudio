"""Native application adapters. Each attempt owns an isolated working directory."""

import gzip
import os
import re
import shutil
import subprocess
from pathlib import Path
from threading import Event

import psutil

from . import chimerax, docking, illustrative

LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DockStudio"
DEFAULTS = {
    "vina": "C:/Program Files/vina/vina_1.2.7_win.exe",
    "glide": "E:/shordinger/glide.exe",
    "gpu": str(LOCAL / "tools" / "AutoDock-GPU.exe"),
    "pymol": "D:/anaconda/envs/pymol/Scripts/pymol.exe",
    "lid": "E:/shordinger/utilities/ligand_interaction_diagram.exe",
    "chimerax": chimerax.DEFAULT_EXE,
}
NAMES = dict(
    vina="AutoDock Vina",
    glide="Glide",
    gpu="AutoDock-GPU",
    pymol="PyMOL",
    lid="Schrödinger LID",
    chimerax="ChimeraX（可选）",
)
PROGRAMS = dict(
    vina=r"vina(?:[_\d.\-a-z]*)",
    glide="glide",
    gpu=r"(?:autodock[-_]gpu|adgpu)[\w.-]*",
    pymol="pymol",
    lid="ligand_interaction_diagram",
    chimerax=r"chimerax(?:-console)?",
)
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STRUCTURES = {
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
}


def check_program(key, value):
    path = Path(value)
    if (
        not path.is_absolute()
        or not path.is_file()
        or not re.fullmatch(PROGRAMS[key] + r"\.exe", path.name, re.IGNORECASE)
    ):
        raise ValueError(f"请在设置中选择 {NAMES[key]} 的本机程序")
    return path


def detect(key, value):
    if value and Path(value).is_file():
        return value
    found = shutil.which(Path(DEFAULTS[key]).name)
    if found:
        return found
    for root in [
        Path("C:/Program Files"),
        Path("C:/Program Files (x86)"),
        Path.home() / "anaconda3/envs",
    ]:
        for mask in dict(
            vina=["*vina*/vina*.exe"],
            gpu=["*dock*/*GPU*.exe"],
            glide=["*Schrodinger*/glide.exe"],
            pymol=["*PyMOL*/pymol.exe", "pymol/Scripts/pymol.exe"],
            lid=["*Schrodinger*/utilities/ligand_interaction_diagram.exe"],
            chimerax=["*ChimeraX*/bin/ChimeraX-console.exe"],
        )[key]:
            for candidate in root.glob(mask):
                if re.fullmatch(
                    PROGRAMS[key] + r"\.exe", candidate.name, re.IGNORECASE
                ):
                    return str(candidate)
    return value


def environment(exe):
    env = os.environ.copy()
    if Path(exe).stem.lower() == "pymol":
        prefix = exe.parent.parent
        env["PATH"] = os.pathsep.join(
            [str(prefix / "Library/bin"), str(prefix), env["PATH"]]
        )
    return env


def inspect_program(key, value, directory):
    exe = check_program(key, value)
    args = {
        "vina": ["--version"],
        "gpu": ["--version"],
        "glide": ["-version"],
        "pymol": ["-cq", "-d", "print(cmd.get_version())"],
        "lid": ["-h"],
        "chimerax": ["--version"],
    }[key]
    p = subprocess.run(
        [exe, *args],
        check=False,
        capture_output=True,
        env=environment(exe),
        cwd=directory,
        timeout=65,
        creationflags=HIDDEN,
    )
    output = (p.stdout + p.stderr).decode(errors="replace").strip()
    if p.returncode and not (key == "lid" and "Usage" in output):
        raise RuntimeError(
            output[-320:] or f"启动失败 0x{p.returncode:08X}，请检查运行库"
        )
    if key == "lid":
        return "LID · 帮助可用"
    if key == "glide" and "92137" in output:
        return "9.2.137"
    version = re.search(r"\d+\.\d+(?:\.\d+)?", output)
    return version[0] if version else output[:72] or "程序响应正常"


def execute(exe, args, directory, cancel: Event, on_start):
    log = directory / "run.log"
    with log.open("ab") as stream:
        proc = subprocess.Popen(
            [exe, *args],
            cwd=directory,
            stdout=stream,
            stderr=stream,
            env=environment(exe),
            creationflags=HIDDEN,
        )
        try:
            on_start(proc.pid, psutil.Process(proc.pid).create_time())
        except psutil.NoSuchProcess:
            pass
        while proc.poll() is None:
            if cancel.wait(0.3):
                try:
                    children = psutil.Process(proc.pid).children(recursive=True)
                except psutil.NoSuchProcess:
                    children = []
                for child in reversed(children):
                    try:
                        child.kill()
                    except psutil.NoSuchProcess:
                        pass
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                _, live = psutil.wait_procs(children, timeout=4)
                if live:
                    raise RuntimeError("仍有子进程待核对")
                raise InterruptedError("已停止本机进程")
    if proc.returncode:
        raise RuntimeError(
            f"退出码 0x{proc.returncode:08X} · "
            + log.read_bytes()[-410:].decode(errors="replace")
        )


def first_model(text):
    return text.split("ENDMDL")[0].split("END\n")[0]


def pdb_atoms(text, ligand=False):
    lines = []
    for line in first_model(text).splitlines():
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        atom = line[12:16].strip().lstrip("0123456789")
        element = atom[:2].title() if atom.upper() in ("CL", "BR") else atom[:1]
        if ligand:
            line = "HETATM" + line[6:17] + "LIG Z   1" + line[26:]
        lines.append(line[:66].ljust(76) + element.rjust(2))
    return "\n".join(lines) + "\n"


def unpack_dlg(text):
    return "\n".join(
        line[8:] for line in text.splitlines() if line.startswith("DOCKED: ")
    )


def parse_score(key, path):
    if path.suffix.lower() in (".maegz", ".gz", ".mae"):
        with (
            gzip.open(path, "rt", errors="replace")
            if path.suffix != ".mae"
            else path.open(errors="replace")
        ) as f:
            raw = f.read(32000000)
        for block in re.split(r"\bf_m_ct\s*\{", raw)[1:]:
            header, _, body = block.partition(":::")
            fields = [
                s.strip() for s in header.splitlines() if re.match(r"^\s*[ibrs]_", s)
            ]
            values = re.findall(r'"(?:[^"\\]|\\.)*"|\S+', body.split("m_atom[")[0])
            for name in ("r_i_docking_score", "r_i_glide_gscore"):
                if name in fields:
                    try:
                        return float(values[fields.index(name)]), name
                    except (ValueError, IndexError):
                        pass
        return None, ""
    with path.open(errors="ignore") as f:
        text = f.read(2000000)
    patterns = [
        (r"VINA RESULT:\s*([-+.\d]+)", "Vina · kcal/mol"),
        (r"Estimated Free Energy of Binding\s*=\s*([-+.\d]+)", "AutoDock · kcal/mol"),
        (r">\s*<(r_i_docking_score|r_i_glide_gscore)>\s*([-+.\d]+)", "Glide"),
    ]
    for regex, name in patterns:
        match = re.search(regex, text)
        if match:
            return float(match[match.lastindex]), match[1] if name == "Glide" else name
    return None, ""


def copy_input(source, directory, name):
    suffix = (
        ".mae.gz" if source.name.lower().endswith(".mae.gz") else source.suffix.lower()
    )
    return Path(shutil.copyfile(source, directory / (name + suffix)))


def run_engine(data, source, directory, run):
    key = data["engine"]
    ligand = copy_input(source(data["ligand"]), directory, "compound")
    receptor = copy_input(source(data["protein"]), directory, "receptor")
    if key == "vina":
        args = [
            "--receptor",
            receptor.name,
            "--ligand",
            ligand.name,
            "--out",
            "result.pdbqt",
        ]
        for name, val in data["box"].items():
            args.extend(["--" + name, str(val)])
        args.extend(docking.cli_args(key, data.get("params", {})))
        run(args)
        out = directory / "result.pdbqt"
        if not out.exists() or not out.stat().st_size:
            raise ValueError("未找到 Vina 结果，请查看日志")
    elif key == "glide":
        conf = (
            "GRIDFILE "
            + receptor.name
            + "\nLIGANDFILE "
            + ligand.name
            + "\nPOSE_OUTTYPE poseviewer\n"
            + docking.glide_lines(data.get("params", {}))
        )
        (directory / "dock.in").write_text(conf, encoding="ascii")
        run(["-WAIT", "-LOCAL", "-HOST", "localhost:1", "dock.in"])
        out = next(
            (
                p
                for p in sorted(
                    directory.glob("dock*"), key=lambda p: "_pv." not in p.name
                )
                if "_raw" not in p.name
                and p.name.endswith((".maegz", ".mae", ".mae.gz", ".sdf"))
            ),
            None,
        )
        if not out:
            raise ValueError("Glide 未生成输出，检查授权与运行日志")
    else:
        field = source(data["grid"])
        for name in data["maps"]:
            item = source(name)
            shutil.copyfile(item, directory / item.name)
        field_text = field.read_text(errors="replace")
        for ref in re.findall(r"file=([^\s]+)", field_text):
            if Path(ref).name != ref or not (directory / ref).exists():
                raise ValueError("请补齐网格文件 " + ref)
        shutil.copyfile(field, directory / field.name)
        run(
            [
                "--ffile",
                field.name,
                "--lfile",
                ligand.name,
                "--resnam",
                "result",
                *docking.cli_args(key, data.get("params", {})),
            ]
        )
        out = directory / "result.dlg"
        if not out.exists() or "DOCKED: " not in out.read_text(errors="ignore"):
            raise ValueError("未检测到有效的 DLG 结果")
    return out


def prepare_scene(structure, receptor, directory, converter, call):
    ext = structure.suffix.lower()
    local = copy_input(structure, directory, "model")
    if ext in (".mae", ".maegz", ".gz"):
        if not converter.is_file():
            raise ValueError("需要在 Glide 目录下找到 utilities/structconvert.exe")
        call(converter, [local.name, "view.pdb"])
        parts = sorted(
            directory.glob("view*.pdb"),
            key=lambda x: (
                int(re.search(r"\d+", x.stem)[0]) if re.search(r"\d+", x.stem) else 0
            ),
        )
        if not parts:
            raise ValueError("无法转换 Maestro 文件")
        if len(parts) == 1:
            return parts[0]
        content = (
            pdb_atoms(parts[0].read_text(errors="ignore"))
            + "TER\n"
            + pdb_atoms(parts[1].read_text(errors="ignore"), True)
        )
    elif ext in (".dlg", ".pdbqt"):
        text = local.read_text(errors="ignore")
        ligand = unpack_dlg(text) if ext == ".dlg" else text
        if receptor and receptor.suffix.lower() in (".pdb", ".pdbqt"):
            content = (
                pdb_atoms(receptor.read_text(errors="ignore"))
                + "TER\n"
                + pdb_atoms(ligand, True)
            )
        else:
            content = pdb_atoms(ligand)
    else:
        return local
    scene = directory / "complex.pdb"
    scene.write_text(content + "END\n", encoding="ascii", errors="replace")
    return scene


def render(data, structure, receptor, directory, programs, call):
    opts = data["style"]
    key = data["engine"]
    exe = check_program(key, programs[key])
    if key == "lid" and structure.suffix.lower() in (".mae", ".maegz", ".gz"):
        scene = copy_input(
            structure,
            directory,
            "model_pv" if "_pv." in structure.name.lower() else "model",
        )
    else:
        scene = prepare_scene(
            structure,
            receptor,
            directory,
            Path(programs["glide"]).parent / "utilities/structconvert.exe",
            call,
        )
    if key == "lid":
        if scene.suffix not in (".pdb", ".mae", ".maegz", ".gz"):
            raise ValueError("LID 需要 PDB 复合物或 Maestro 文件")
        flags = ["-showLegend"] if opts["labels"] else []
        call(exe, ["-i", str(scene), "-o", str(directory / "figure.png"), *flags])
    elif key == "chimerax":
        if scene.suffix.lower() not in (".pdb", ".cif", ".mmcif", ".mol2", ".sdf", ".mol"):
            raise ValueError("ChimeraX 需要可读取的三维结构文件")
        return chimerax.render_scene(exe, scene, opts, directory, call)
    else:
        if opts.get("illustrative"):
            script_text = illustrative.build_pymol_script(scene, opts)
            (directory / "image.pml").write_text(script_text, encoding="ascii")
            call(exe, ["-cq", "image.pml"])
            images = sorted(
                directory.glob("figure*.png"), key=lambda p: (len(p.name), p.name)
            )
            if not images:
                raise ValueError("出图程序未产生图片，请查看日志")
            return images
        width = opts["width"]
        color = opts["color"].replace("#", "0x")
        commands = [
            "load " + scene.name + ", structure",
            "hide everything",
            "show cartoon, polymer",
            "show sticks, organic",
            "show spheres, inorganic",
            "color " + color + ", polymer",
            "color tv_orange, organic and elem C",
            "color red, organic and elem O",
            "color marine, organic and elem N",
            "set sphere_scale, 0.35",
            "set cartoon_fancy_helices, 1",
            "set ray_shadows, 0",
            "set antialias, 2",
            "set label_size, " + str(opts["fontSize"]),
            "bg_color " + ("black" if opts["bg"] == "black" else "white"),
            "set ray_opaque_background, "
            + ("off" if opts["bg"] == "transparent" else "on"),
            "orient",
        ]
        if opts["labels"]:
            commands.append("label first organic, resn")
        if opts["focus"]:
            commands.extend(
                ["show sticks, byres (polymer within 4 of organic)", "zoom organic, 5"]
            )
        commands.extend(
            [
                f"png figure.png, width={width}, height={round(width * 0.75)}, dpi=300, ray=1",
                "quit",
            ]
        )
        (directory / "image.pml").write_text("\n".join(commands), encoding="ascii")
        call(exe, ["-cq", "image.pml"])
    images = sorted(directory.glob("figure*.png"), key=lambda p: (len(p.name), p.name))
    if not images:
        raise ValueError("出图程序未产生图片，请查看日志")
    return images
