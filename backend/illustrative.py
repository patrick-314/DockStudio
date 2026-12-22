"""Platform-native illustrative (soft-light + fine outline) renderer via PyMOL.

Produces ChimeraX-style d-panel structures without requiring ChimeraX to be installed.
"""

import re
from pathlib import Path

from . import scene_info

PALETTES = {
    "ice-plum": {
        "name": "冰蓝梅紫",
        "color": "#99bfe6",
        "secondaryColor": "#c9d8ec",
        "ligandColor": "#75358e",
        "outlineColor": "#2d3748",
        "silhouetteWidth": 1.6,
        "bg": "transparent",
    },
    "mist-lilac": {
        "name": "雾灰淡紫",
        "color": "#adc4dc",
        "secondaryColor": "#d7bae0",
        "ligandColor": "#7d3d99",
        "outlineColor": "#2f3542",
        "silhouetteWidth": 1.5,
        "bg": "transparent",
    },
    "slate-violet": {
        "name": "雾青紫韵",
        "color": "#9bbdce",
        "secondaryColor": "#cad2e2",
        "ligandColor": "#683287",
        "outlineColor": "#263238",
        "silhouetteWidth": 1.7,
        "bg": "transparent",
    },
}

BUFFER_RESN = (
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
)

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _hex(value, fallback):
    s = str(value or "")
    return s.lower() if HEX_RE.fullmatch(s) else fallback


def _pml_hex(hex_color):
    return "0x" + hex_color.lstrip("#").lower()


def normalize_style(style):
    palette_id = style.get("palette", "ice-plum")
    if palette_id not in PALETTES:
        palette_id = "ice-plum"
    preset = PALETTES[palette_id]
    try:
        sil_width = max(0.5, min(4.0, float(style.get("silhouetteWidth", preset["silhouetteWidth"]))))
    except (TypeError, ValueError):
        sil_width = preset["silhouetteWidth"]
    cleaned = {
        "illustrative": bool(style.get("illustrative", False)),
        "palette": palette_id,
        "secondaryColor": _hex(style.get("secondaryColor"), preset["secondaryColor"]),
        "ligandColor": _hex(style.get("ligandColor"), preset["ligandColor"]),
        "outlineColor": _hex(style.get("outlineColor"), preset["outlineColor"]),
        "silhouette": bool(style.get("silhouette", True)),
        "silhouetteWidth": round(sil_width, 2),
    }
    if style.get("scene"):
        scene = scene_info.normalize_selection(style["scene"])
        if scene:
            cleaned["scene"] = scene
    return cleaned


def _scan_pdb(scene_path: Path):
    """Detect protein chains, organic ligands, and whether resn LIG is present."""
    chains = []
    has_ligand = False
    has_lig_resn = False
    if scene_path.suffix.lower() not in (".pdb", ".ent"):
        return chains, False, False
    buffer_set = set(BUFFER_RESN) | {"CA", "MG", "ZN", "MN", "FE", "CU", "NA", "K", "CL", "BR"}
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
                    if resn and resn not in buffer_set:
                        has_ligand = True
                        if resn == "LIG":
                            has_lig_resn = True
    except OSError:
        pass
    return chains, has_ligand, has_lig_resn


def build_pymol_script(scene_path: Path, opts):
    """Generate a PyMOL .pml script reproducing soft-light fine-outline d-panel art."""
    extra = normalize_style(opts)
    primary = _hex(opts.get("color"), PALETTES["ice-plum"]["color"])
    secondary = extra["secondaryColor"]
    ligand = extra["ligandColor"]
    outline = extra["outlineColor"]
    silhouette = extra["silhouette"]
    # Map user-facing outline width (0.5..4.0) to clean PyMOL ray_trace_gain (0.02..0.11).
    gain = round(0.015 + extra["silhouetteWidth"] * 0.02, 3)
    width = int(opts.get("width", 1800))
    height = max(240, round(width * 0.75))
    bg = opts.get("bg", "transparent")
    font_size = int(opts.get("fontSize", 16))
    chains, has_ligand, has_lig_resn = _scan_pdb(scene_path)
    scene = scene_info.normalize_selection(opts.get("scene")) if opts.get("scene") else {}
    protein_style = scene.get("proteinStyle", "cartoon")
    ligand_style = scene.get("ligandStyle", "sticks")
    ion_resn = "CA+MG+ZN+MN+FE+CU+NA+K+CL+BR"
    lig_sel = (
        "organic and resn LIG"
        if has_lig_resn
        else f"organic and not resn {ion_resn}"
    )

    buffer_expr = "+".join(BUFFER_RESN)
    lines = [
        f"load {scene_path.name}, complex",
        "remove solvent",
        f"remove resn {buffer_expr}",
    ]
    for ch in scene.get("removeChains") or []:
        # Only drop polymer atoms so same-chain ligands stay visible, matching Mol* preview.
        lines.append(f"remove (polymer and chain {ch})")
    for key in scene.get("removeLigands") or []:
        resn, ch, resi = key.split("|")
        parts = [f"resn {resn}", f"resi {resi}"]
        if ch:
            parts.append(f"chain {ch}")
        lines.append("remove (" + " and ".join(parts) + ")")
    res_ranges = scene_info.parse_residue_expr(scene.get("residueExpr", ""))
    if res_ranges:
        sel = scene_info.pymol_residue_selector(res_ranges)
        if scene.get("residueMode") == "keep":
            lines.append(f"remove (polymer and not ({sel}))")
        else:
            lines.append(f"remove (polymer and ({sel}))")

    lines.extend(
        [
            "hide everything",
            f"select target_lig, {lig_sel}",
            "show spheres, inorganic",
        ]
    )
    if protein_style == "ribbon":
        lines.extend(
            [
                "show ribbon, polymer.protein",
                "show ribbon, polymer.nucleic",
                "set ribbon_radius, 0.35",
            ]
        )
    elif protein_style == "surface":
        lines.extend(
            [
                "show surface, polymer.protein",
                "show cartoon, polymer.nucleic",
                "set transparency, 0.12",
            ]
        )
    elif protein_style == "sticks":
        lines.extend(
            [
                "show sticks, polymer.protein",
                "show cartoon, polymer.nucleic",
            ]
        )
    elif protein_style == "spheres":
        lines.extend(
            [
                "show spheres, polymer.protein",
                "show cartoon, polymer.nucleic",
            ]
        )
    else:
        lines.extend(
            [
                "show cartoon, polymer.protein",
                "show cartoon, polymer.nucleic",
            ]
        )

    if ligand_style == "spheres":
        lines.extend(["show spheres, target_lig", "set sphere_scale, 0.65, target_lig"])
    elif ligand_style == "ball-and-stick":
        lines.extend(
            [
                "show sticks, target_lig",
                "show spheres, target_lig",
                "set sphere_scale, 0.28, target_lig",
            ]
        )
    elif ligand_style == "hidden":
        lines.append("hide everything, target_lig")
    else:
        lines.append("show sticks, target_lig")
    if len(chains) > 1:
        for idx, ch in enumerate(chains):
            if re.fullmatch(r"[A-Za-z0-9]", ch):
                tint = primary if idx % 2 == 0 else secondary
                lines.append(f"color {_pml_hex(tint)}, polymer.protein and chain {ch}")
    else:
        lines.append(f"color {_pml_hex(primary)}, polymer.protein")

    lines.extend(
        [
            "color 0x9f7cb8, polymer.nucleic",
            f"color {_pml_hex(ligand)}, target_lig and elem C",
            "color 0xc44a62, target_lig and elem O",
            "color 0x3b63a8, target_lig and elem N",
            "color 0xc89d3c, target_lig and elem S",
            "color 0xc87a3b, target_lig and elem P",
            "color 0x4f8f6f, target_lig and elem F+Cl+Br",
            "set sphere_scale, 0.35",
            "set stick_radius, 0.22",
            "set cartoon_fancy_helices, 1",
            "set cartoon_smooth_loops, 1",
            "set cartoon_flat_sheets, 1",
            "set cartoon_tube_radius, 0.35",
            "set cartoon_ring_mode, 3",
            # Matte, even soft lighting with crisp charcoal outline (no glossy glare).
            "set ambient, 0.72",
            "set direct, 0.32",
            "set specular, 0",
            "set spec_reflect, 0",
            "set shininess, 0",
            "set reflect, 0.25",
            "set light_count, 2",
            "set ray_shadows, 0",
            "set depth_cue, 0",
            "set antialias, 2",
            f"set ray_trace_mode, {1 if silhouette else 0}",
            f"set ray_trace_gain, {gain}",
            f"set ray_trace_color, {_pml_hex(outline)}",
            "set ray_trace_disco_factor, 1.0",
            "bg_color " + ("black" if bg == "black" else "white"),
            "set ray_opaque_background, " + ("off" if bg == "transparent" else "on"),
            f"set label_size, {font_size}",
            "set label_color, " + ("0xe9f2ef" if bg == "black" else "0x1f2937"),
            "set label_bg_color, -1",
            "orient polymer.protein",
        ]
    )

    if opts.get("focus") and has_ligand and ligand_style != "hidden":
        # Show nearby binding pocket residues while keeping docked ligand clean and centered.
        lines.extend(
            [
                "select pocket_res, byres (polymer.protein within 4.5 of target_lig)",
                "show sticks, pocket_res",
                "set stick_radius, 0.14, pocket_res",
                f"color {_pml_hex(primary)}, pocket_res and elem C",
                "color 0xc44a62, pocket_res and elem O",
                "color 0x3b63a8, pocket_res and elem N",
                "zoom target_lig, 8",
            ]
        )
    if opts.get("labels") and has_ligand and ligand_style != "hidden":
        lines.append('label first target_lig, "%s %s" % (resn, resi)')

    # Exact interactive camera from Mol* overrides auto-orient when supplied.
    pymol_view = scene_info.molstar_camera_to_pymol_view(scene.get("camera"))
    if pymol_view:
        view_csv = ", ".join(str(v) for v in pymol_view)
        cam_meta = scene_info.normalize_camera(scene.get("camera")) or {}
        is_ortho = cam_meta.get("mode") == "orthographic"
        fov = cam_meta.get("fov") or 40.0
        lines.append(f"set_view ({view_csv})")
        lines.append(f"set orthoscopic, {'on' if is_ortho else 'off'}")
        lines.append(f"set field_of_view, {fov}")

    lines.extend(
        [
            f"png figure.png, width={width}, height={height}, dpi=300, ray=1",
            "quit",
        ]
    )
    return "\n".join(lines) + "\n"
