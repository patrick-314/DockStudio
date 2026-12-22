"""ChimeraX 1.11.1 soft-silhouette (d-panel publication style) renderer."""

import re
from pathlib import Path

DEFAULT_EXE = "E:/ChimeraX 1.11.1/bin/ChimeraX-console.exe"
PALETTES = {
    "ice-plum": {
        "name": "冰蓝梅紫",
        "color": "#8cb8e4",
        "secondaryColor": "#c9d8ec",
        "ligandColor": "#75358e",
        "outlineColor": "#2d3748",
        "silhouetteWidth": 1.6,
        "bg": "transparent",
    },
    "mist-lilac": {
        "name": "雾灰淡紫",
        "color": "#a7c2de",
        "secondaryColor": "#d2b3de",
        "ligandColor": "#7d3d99",
        "outlineColor": "#2f3542",
        "silhouetteWidth": 1.5,
        "bg": "transparent",
    },
    "slate-violet": {
        "name": "雾青紫韵",
        "color": "#93b9ca",
        "secondaryColor": "#c2cde0",
        "ligandColor": "#683287",
        "outlineColor": "#263238",
        "silhouetteWidth": 1.7,
        "bg": "transparent",
    },
}

DEFAULT_STYLE = {
    "palette": "ice-plum",
    "color": "#8cb8e4",
    "secondaryColor": "#c9d8ec",
    "ligandColor": "#75358e",
    "outlineColor": "#2d3748",
    "silhouette": True,
    "silhouetteWidth": 1.6,
    "bg": "transparent",
    "width": 2000,
    "fontSize": 16,
    "labels": False,
    "focus": False,
    "template": "冰蓝梅紫",
}

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
WATER_NAMES = {"HOH", "WAT", "DOD", "SOL", "TIP", "TIP3"}


def _hex(value, fallback):
    s = str(value or "")
    return s.lower() if HEX_RE.fullmatch(s) else fallback


def normalize_style(style):
    preset = PALETTES.get(style.get("palette", ""), PALETTES["ice-plum"])
    raw_width = style.get("silhouetteWidth", preset["silhouetteWidth"])
    try:
        sil_width = max(0.5, min(4.0, float(raw_width)))
    except (TypeError, ValueError):
        sil_width = preset["silhouetteWidth"]
    return {
        "palette": style.get("palette", "ice-plum")
        if style.get("palette", "ice-plum") in PALETTES
        else "ice-plum",
        "secondaryColor": _hex(style.get("secondaryColor"), preset["secondaryColor"]),
        "ligandColor": _hex(style.get("ligandColor"), preset["ligandColor"]),
        "outlineColor": _hex(style.get("outlineColor"), preset["outlineColor"]),
        "silhouette": bool(style.get("silhouette", True)),
        "silhouetteWidth": round(sil_width, 2),
    }


def _scan_pdb(scene_path):
    """Detect protein chains and presence of non-water ligand HETATMs."""
    chains = []
    has_ligand = False
    if scene_path.suffix.lower() not in (".pdb", ".ent"):
        return chains, False
    try:
        with scene_path.open(errors="ignore") as stream:
            for line in stream:
                rec = line[:6]
                if rec == "ATOM  " and len(line) >= 22:
                    ch = line[21].strip()
                    if ch and ch not in chains:
                        chains.append(ch)
                elif rec == "HETATM" and len(line) >= 20:
                    resn = line[17:20].strip().upper()
                    if resn and resn not in WATER_NAMES:
                        has_ligand = True
    except OSError:
        pass
    return chains, has_ligand


def build_script(scene_path, opts):
    """Build a ChimeraX .cxc script matching the soft-silhouette d-panel style."""
    extra = normalize_style(opts)
    primary = _hex(opts.get("color"), PALETTES["ice-plum"]["color"])
    secondary = extra["secondaryColor"]
    ligand_color = extra["ligandColor"]
    outline_color = extra["outlineColor"]
    silhouette = extra["silhouette"]
    sil_width = extra["silhouetteWidth"]
    width = int(opts.get("width", 2000))
    height = max(240, round(width * 0.75))
    bg = opts.get("bg", "transparent")
    transparent = bg == "transparent"
    font_height = round(max(0.6, min(2.4, float(opts.get("fontSize", 16)) / 16.0)), 2)

    chains, has_ligand = _scan_pdb(scene_path)
    lines = [
        f"open {scene_path.name}",
        "hide atoms",
        "hide solvent",
        "cartoon",
    ]
    if len(chains) > 1:
        # Alternate ice-blue and soft mist/lilac tints across chains, like d-panel complexes.
        for idx, ch in enumerate(chains):
            if re.fullmatch(r"[A-Za-z0-9]", ch):
                tint = primary if idx % 2 == 0 else secondary
                lines.append(f"color /{ch} & protein {tint} target c")
    else:
        lines.append(f"color protein {primary} target c")

    lines.extend(
        [
            "color nucleic #9f7cb8 target c",
            "show ligand atoms",
            "style ligand stick",
            "size stickRadius 0.22",
            f"color ligand {ligand_color} target a",
            "color ligand & O #c44a62 target a",
            "color ligand & N #3b63a8 target a",
            "color ligand & S #c89d3c target a",
            "color ligand & P #c87a3b target a",
            "color ligand & (F | Cl | Br) #4f8f6f target a",
            "show ions atoms",
            "style ions sphere",
            "size ions atomRadius 0.45",
        ]
    )

    if opts.get("focus") and has_ligand:
        lines.extend(
            [
                "show (protein & ligand :<4.5) atoms",
                "style (protein & ligand :<4.5) stick",
                "size (protein & ligand :<4.5) stickRadius 0.14",
                f"color (protein & ligand :<4.5) & C {primary} target a",
                "color (protein & ligand :<4.5) & O #c44a62 target a",
                "color (protein & ligand :<4.5) & N #3b63a8 target a",
            ]
        )

    if opts.get("labels") and has_ligand:
        label_color = "#e9f2ef" if bg == "black" else "#1f2937"
        lines.append(
            f'label ligand residues text "{{0.name}} {{0.number}}" color {label_color} height {font_height} bgColor none'
        )

    # Signature d-panel look: matte soft lighting + fine dark silhouettes.
    lines.append("lighting soft")
    if silhouette:
        lines.append(
            f"graphics silhouettes true color {outline_color} width {sil_width}"
        )
    else:
        lines.append("graphics silhouettes false")
    lines.append("set bgColor " + ("black" if bg == "black" else "white"))

    if opts.get("focus") and has_ligand:
        lines.append("view ligand :<5.5")
    else:
        lines.append("view")

    supersample = 3 if width <= 3200 else 2
    lines.append(
        f"save figure.png width {width} height {height} supersample {supersample} "
        f"transparentBackground {'true' if transparent else 'false'}"
    )
    lines.append("exit")
    return "\n".join(lines) + "\n"


def render_scene(exe, scene, opts, directory, call):
    """Run ChimeraX with OpenGL context (--nostatus --exit) to save figure.png."""
    target = Path(scene)
    if target.parent != directory:
        local = directory / ("complex" + target.suffix.lower())
        local.write_bytes(target.read_bytes())
        target = local
    script_text = build_script(target, opts)
    script_file = directory / "render.cxc"
    script_file.write_text(script_text, encoding="ascii")
    # Windows ChimeraX requires OpenGL context (not --offscreen) for PNG export.
    call(exe, ["--nostatus", "--exit", script_file.name])
    out = directory / "figure.png"
    if not out.is_file() or not out.stat().st_size:
        raise ValueError("ChimeraX 未生成图片，请查看运行日志")
    return [out]
