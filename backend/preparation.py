"""Local, foreground Schrödinger preparation; files enter the project atomically with the job."""

import math
import re
import shutil
import zipfile
from pathlib import Path
from . import engines, sites, storage as st


def validate(root, data, glide):
    home = engines.check_program("glide", glide).parent
    for key, kind, suffixes in (
        ("protein", "protein", {".pdb", ".mmcif", ".cif"}),
        ("ligand", "compound", {".sdf", ".mol2"}),
    ):
        path = st.source(root, data[key])
        if (
            st.item(root, data[key])["kind"] != kind
            or path.suffix.lower() not in suffixes
        ):
            raise ValueError("请选择 PDB/mmCIF 蛋白和 SDF/MOL2 小分子")
    if data.get("box") is not None:
        data["box"] = sites.validate_box(data["box"])
    if data.get("reuse"):
        prev = st.item(root, data["reuse"])
        if (
            prev.get("engine") != "prepare"
            or prev.get("status") != "已完成"
            or any(prev["data"][k] != data[k] for k in ("protein", "ligand"))
            or not data.get("box")
        ):
            raise ValueError("请重新选择与原始文件匹配的预处理记录和结合盒")
        for key in ("receptor", "compound"):
            st.source(root, prev["prepared"][key])
        return
    tools = ["utilities/prepwizard.exe", "ligprep.exe", "epik.exe"]
    if path.suffix.lower() == ".mol2":
        tools.append("utilities/structconvert.exe")
    for name in tools:
        if not (home / name).is_file():
            raise ValueError("请检查 Glide 安装目录，缺少 " + name)


def verify_mae(path):
    """Check atom data, not just file existence or a process exit code."""
    with path.open(errors="replace") as stream:
        for line in stream:
            if line.strip().startswith("m_atom["):
                break
        cols = ["index"]
        for line in stream:
            if ":::" in line:
                break
            if line.strip() and not line.lstrip().startswith("#"):
                cols.append(line.strip())
        if not {"i_m_atomic_number", "r_m_charge1"}.issubset(cols):
            raise ValueError(path.name + " 缺少原子电荷字段")
        h = charged = 0
        for line in stream:
            if ":::" in line:
                break
            values = re.findall(r'"(?:[^"\\]|\\.)*"|\S+', line)
            if values:
                h += values[cols.index("i_m_atomic_number")] == "1"
                q = float(values[cols.index("r_m_charge1")])
                if not math.isfinite(q):
                    raise ValueError("无效原子电荷")
                charged += abs(q) > 0
        if not h or not charged:
            raise ValueError(
                path.name + " 未检出显式氢或非零部分电荷，请核对输入与日志"
            )
        return {"hydrogens": h, "charged": charged}


def run(root, row, workspace, call, version):
    data = row["data"]
    glide = Path(row["program"])
    home = glide.parent

    def step(text):
        st.update(root, row["id"], message=text)
        with (workspace / "run.log").open("a", encoding="utf8") as log:
            log.write("\n" + text + "\n")

    def source(key):
        return st.source(root, data[key])

    def artifact(kind, label, file):
        return st.record(
            kind,
            row["name"][:70] + " · " + label,
            filename=file,
            job=row["id"],
            batch=row["batch"],
            engine="prepare",
            version=version,
        )

    outputs = []
    if data.get("reuse"):
        prepared = dict(st.item(root, data["reuse"])["prepared"])
        shutil.copyfile(
            st.source(root, prepared["receptor"]), workspace / "protein.mae"
        )
        prepared.pop("grid", None)
    else:
        step("读取晶体首模型，分离候选共晶配体")
        candidates = sites.crystal(source("protein"), workspace / "receptor.pdb")[
            "sites"
        ]
        step("PrepWizard · 加氢、质子化与受限最小化")
        call(
            home / "utilities/prepwizard.exe",
            ["-NOJOBID", "receptor.pdb", "protein.mae", "-noccd"],
        )
        receptor = verify_mae(workspace / "protein.mae")
        if not candidates and not data.get("box"):
            step("SiteMap · 预测结合位点")
            if not (home / "sitemap.exe").is_file():
                raise ValueError("找不到 sitemap.exe，可手动指定结合盒后提交")
            call(
                home / "sitemap.exe",
                [
                    "-NOJOBID",
                    "-j",
                    "pockets",
                    "-prot",
                    "protein.mae",
                    "-maxsites",
                    "5",
                    "-writestructs",
                    "no",
                    "-writevis",
                    "no",
                    "-compress",
                    "no",
                ],
            )
            candidates = sites.sitemap_sites(workspace / "pockets_out.mae")
        step("LigPrep + Epik · 生成质子化状态与部分电荷")
        ligand = engines.copy_input(source("ligand"), workspace, "input")
        inp = ["-isd", ligand.name]
        if ligand.suffix.lower() == ".mol2":
            call(home / "utilities/structconvert.exe", [ligand.name, "input.mae"])
            inp = ["-imae", "input.mae"]
        call(
            home / "ligprep.exe",
            [
                "-NOJOBID",
                *inp,
                "-omae",
                "prepared.mae",
                "-epik",
                "-ph",
                "7.0",
                "-pht",
                "2",
            ],
        )
        molecule = verify_mae(workspace / "prepared.mae")
        outputs = [
            artifact("protein", "已准备蛋白", "protein.mae"),
            artifact("compound", "已准备小分子", "prepared.mae"),
        ]
        prepared = dict(
            sites=candidates,
            receptor=outputs[0]["id"],
            compound=outputs[1]["id"],
            checks={"protein": receptor, "ligand": molecule},
        )
    box = data.get("box") or (
        prepared["sites"][0]["box"] if prepared["sites"] else None
    )
    if box:
        step("Glide · 按当前结合盒生成网格")

        def values(key):
            return ", ".join(str(box[key + "_" + axis]) for axis in "xyz")

        (workspace / "grid.in").write_text(
            f"GRID_CENTER {values('center')}\nGRIDFILE grid.zip\n"
            f"INNERBOX 10, 10, 10\nOUTERBOX {values('size')}\nRECEP_FILE protein.mae\n",
            encoding="ascii",
        )
        call(glide, ["-NOJOBID", "grid.in"])
        with zipfile.ZipFile(workspace / "grid.zip") as z:
            if not z.namelist() or z.testzip():
                raise ValueError("网格压缩包损坏")
        outputs.append(artifact("protein", "Glide 网格", "grid.zip"))
        prepared["grid"] = outputs[-1]["id"]
    prepared["box"] = box
    return outputs, prepared
