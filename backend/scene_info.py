"""Structure inspection, selection sanitization, and Mol*->PyMOL camera mapping."""

import math
import re
from pathlib import Path

BUFFER_AND_IONS = {
    "GOL",
    "EDO",
    "SO4",
    "PO4",
    "DMS",
    "DMSO",
    "PEG",
    "ACT",
    "CIT",
    "MPD",
    "TRS",
    "MES",
    "BME",
    "FMT",
    "EPE",
    "PGE",
    "HOH",
    "WAT",
    "DOD",
    "SOL",
    "CA",
    "MG",
    "ZN",
    "MN",
    "FE",
    "CU",
    "NA",
    "K",
    "CL",
    "BR",
}
NUCLEIC_RESN = {
    "A",
    "C",
    "G",
    "U",
    "DA",
    "DC",
    "DG",
    "DT",
    "ADE",
    "CYT",
    "GUA",
    "URA",
    "THY",
}

PROTEIN_STYLES = ("cartoon", "ribbon", "surface", "sticks", "spheres")
LIGAND_STYLES = ("sticks", "ball-and-stick", "spheres", "hidden")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_]{1,5}$")
RANGE_RE = re.compile(
    r"^(?:([A-Za-z0-9])\s*:\s*)?(-?\d+)(?:\s*-\s*(-?\d+))?$"
)


def inspect_structure(path: Path):
    """Extract selectable chains, ligands/ions, and residue ranges from a PDB file."""
    chains = {}
    ligands = {}
    atom_count = 0
    with path.open(errors="ignore") as stream:
        for line in stream:
            rec = line[:6]
            if rec not in ("ATOM  ", "HETATM"):
                continue
            atom_count += 1
            resn = line[17:20].strip().upper()
            chain = line[21:22].strip()
            resi = line[22:26].strip()
            if rec == "ATOM  ":
                key = chain or "_"
                info = chains.setdefault(
                    key,
                    {
                        "id": chain,
                        "label": f"链 {chain}" if chain else "未命名链",
                        "kind": "nucleic" if resn in NUCLEIC_RESN else "protein",
                        "residues": set(),
                        "nums": [],
                        "atoms": 0,
                    },
                )
                info["atoms"] += 1
                res_key = f"{resi}:{resn}"
                if res_key not in info["residues"]:
                    info["residues"].add(res_key)
                    try:
                        info["nums"].append(int(resi))
                    except ValueError:
                        pass
            else:
                if resn in ("HOH", "WAT", "DOD", "SOL"):
                    continue
                lig_key = f"{resn}|{chain}|{resi}"
                info = ligands.setdefault(
                    lig_key,
                    {
                        "key": lig_key,
                        "resn": resn,
                        "chain": chain,
                        "resi": resi,
                        "label": " ".join(p for p in (resn, chain, resi) if p),
                        "atoms": 0,
                        "isBuffer": resn in BUFFER_AND_IONS,
                    },
                )
                info["atoms"] += 1

    chain_list = []
    for info in sorted(chains.values(), key=lambda c: c["id"]):
        nums = sorted(info["nums"])
        chain_list.append(
            {
                "id": info["id"],
                "label": info["label"],
                "kind": info["kind"],
                "residueCount": len(info["residues"]),
                "atoms": info["atoms"],
                "minResi": nums[0] if nums else None,
                "maxResi": nums[-1] if nums else None,
            }
        )
    lig_list = sorted(
        ligands.values(),
        key=lambda x: (x["isBuffer"], x["resn"] != "LIG", x["chain"], x["resi"]),
    )
    return {
        "atomCount": atom_count,
        "chains": chain_list,
        "ligands": lig_list,
    }


def parse_residue_expr(expr: str):
    """Parse safe residue range expressions like 'A:16-60, B:42, 10-20'."""
    text = str(expr or "").strip()
    if not text:
        return []
    if len(text) > 400:
        raise ValueError("残基表达式过长")
    ranges = []
    for part in re.split(r"[,;，；\s]+", text):
        if not part:
            continue
        match = RANGE_RE.fullmatch(part)
        if not match:
            raise ValueError(f"无法识别的残基区间：{part}（示例：A:16-60, B:42）")
        chain = match.group(1) or ""
        start = int(match.group(2))
        end = int(match.group(3)) if match.group(3) is not None else start
        if start > end:
            start, end = end, start
        ranges.append({"chain": chain, "start": start, "end": end})
    if len(ranges) > 64:
        raise ValueError("残基区间最多支持 64 段")
    return ranges


def _vec3(val):
    if not isinstance(val, (list, tuple)) or len(val) != 3:
        return None
    out = []
    for x in val:
        if type(x) not in (int, float) or not math.isfinite(x):
            return None
        out.append(float(x))
    return out


def normalize_camera(raw):
    if not isinstance(raw, dict):
        return None
    pos = _vec3(raw.get("position"))
    target = _vec3(raw.get("target"))
    up = _vec3(raw.get("up"))
    if not pos or not target or not up:
        return None
    dist = math.dist(pos, target)
    if dist < 1e-4 or dist > 50000:
        return None
    fov = raw.get("fov")
    clean_fov = None
    if type(fov) in (int, float) and math.isfinite(fov) and 5 <= fov <= 120:
        clean_fov = round(float(fov), 3)
    mode = raw.get("mode", "perspective")
    if mode not in ("perspective", "orthographic"):
        mode = "perspective"
    radius = raw.get("radius")
    clean_radius = None
    if type(radius) in (int, float) and math.isfinite(radius) and 0.5 <= radius <= 50000:
        clean_radius = round(float(radius), 3)
    return {
        "position": [round(x, 4) for x in pos],
        "target": [round(x, 4) for x in target],
        "up": [round(x, 4) for x in up],
        "mode": mode,
        **({"fov": clean_fov} if clean_fov is not None else {}),
        **({"radius": clean_radius} if clean_radius is not None else {}),
    }


def normalize_selection(raw):
    """Sanitize interactive 3D view selection so PyMOL scripts stay injection-free."""
    if not isinstance(raw, dict):
        return {}
    p_style = raw.get("proteinStyle", "cartoon")
    if p_style not in PROTEIN_STYLES:
        raise ValueError("不支持的蛋白呈现样式")
    l_style = raw.get("ligandStyle", "sticks")
    if l_style not in LIGAND_STYLES:
        raise ValueError("不支持的配体呈现样式")
    r_mode = raw.get("residueMode", "remove")
    if r_mode not in ("remove", "keep"):
        raise ValueError("不支持的残基筛选模式")

    remove_chains = []
    for ch in raw.get("removeChains") or []:
        s = str(ch).strip()
        if s and not re.fullmatch(r"[A-Za-z0-9]", s):
            raise ValueError(f"无效链编号：{s}")
        if s and s not in remove_chains:
            remove_chains.append(s)
    if len(remove_chains) > 64:
        raise ValueError("移除链数量超出上限")

    remove_ligs = []
    for item in raw.get("removeLigands") or []:
        parts = str(item).split("|")
        if len(parts) != 3:
            raise ValueError("无效配体标识")
        resn, chain, resi = parts[0].strip().upper(), parts[1].strip(), parts[2].strip()
        if (
            not TOKEN_RE.fullmatch(resn)
            or (chain and not re.fullmatch(r"[A-Za-z0-9]", chain))
            or not re.fullmatch(r"-?\d+[A-Za-z]?", resi)
        ):
            raise ValueError(f"无效配体标识：{item}")
        key = f"{resn}|{chain}|{resi}"
        if key not in remove_ligs:
            remove_ligs.append(key)
    if len(remove_ligs) > 128:
        raise ValueError("移除配体数量超出上限")

    expr = str(raw.get("residueExpr") or "").strip()
    parse_residue_expr(expr)  # Validate syntax strictly.
    camera = normalize_camera(raw.get("camera"))

    result = {
        "proteinStyle": p_style,
        "ligandStyle": l_style,
        "removeChains": remove_chains,
        "removeLigands": remove_ligs,
        "residueMode": r_mode,
        "residueExpr": expr,
    }
    if camera:
        result["camera"] = camera
    return result


def pymol_residue_selector(ranges):
    clauses = []
    for r in ranges:
        span = f"resi {r['start']}-{r['end']}" if r["start"] != r["end"] else f"resi {r['start']}"
        if r["chain"]:
            clauses.append(f"(chain {r['chain']} and {span})")
        else:
            clauses.append(f"({span})")
    return " or ".join(clauses)


def _norm(v):
    length = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if length < 1e-8:
        return None
    return (v[0] / length, v[1] / length, v[2] / length)


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def molstar_camera_to_pymol_view(camera):
    """Convert Mol* (position, target, up) into PyMOL's 18-value set_view tuple.

    Empirically verified against PyMOL 3.1.0 get_view() on Y90/X90 turns:
    PyMOL stores the world->camera rotation in column-major order.
    """
    cam = normalize_camera(camera)
    if not cam:
        return None
    pos, target, up = cam["position"], cam["target"], cam["up"]
    forward = _norm((target[0] - pos[0], target[1] - pos[1], target[2] - pos[2]))
    if not forward:
        return None
    right = _norm(_cross(forward, up))
    if not right:
        fallback = (0.0, 1.0, 0.0) if abs(forward[1]) < 0.9 else (1.0, 0.0, 0.0)
        right = _norm(_cross(forward, fallback))
        if not right:
            return None
    true_up = _norm(_cross(right, forward))
    if not true_up:
        return None
    back = (-forward[0], -forward[1], -forward[2])
    dist = math.dist(pos, target)
    fov = cam.get("fov") or 40.0
    signed_fov = fov if cam.get("mode") == "orthographic" else -fov
    front = max(1.0, dist - 200.0)
    rear = dist + 200.0
    return (
        round(right[0], 6),
        round(true_up[0], 6),
        round(back[0], 6),
        round(right[1], 6),
        round(true_up[1], 6),
        round(back[1], 6),
        round(right[2], 6),
        round(true_up[2], 6),
        round(back[2], 6),
        0.0,
        0.0,
        round(-dist, 4),
        round(target[0], 4),
        round(target[1], 4),
        round(target[2], 4),
        round(front, 4),
        round(rear, 4),
        round(signed_fov, 3),
    )
