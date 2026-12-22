"""Read the first crystal model and derive reviewable, axis-aligned site boxes."""

import math
import re
from collections import defaultdict
from itertools import chain

# Keep structural metals, modified residues and known cofactors with the receptor.
SOLVENT = set(
    "HOH DOD WAT SO4 PO4 GOL EDO PEG PGE PG4 P6G MPD DMS ACT ACE TRS MES HEP BME IPA FMT CL NO3".split()
)
RETAIN = set(
    "MSE SEP TPO PTR HEM HEC FAD FMN NAD NAP NDP PLP SAM SAH NAG MAN BMA FUC GAL".split()
)


def cif_tokens(stream):
    multiline = False
    for line in stream:
        if line.startswith(";"):
            if not multiline:
                yield "?"
            multiline = not multiline
        elif not multiline:
            for match in re.finditer(
                r"""(?:^|\s)(?:'(.+?)'(?=\s|$)|"(.+?)"(?=\s|$)|(\S+))""", line
            ):
                a, b, plain = match.groups()
                if plain and plain.startswith("#"):
                    break
                yield a or b or plain


def cif_atoms(stream):
    tokens = cif_tokens(stream)
    for token in tokens:
        if token.lower() != "loop_":
            continue
        header = []
        value = next(tokens, "")
        while value.startswith("_"):
            header.append(value.lower())
            value = next(tokens, "")
        if not header or not header[0].startswith("_atom_site."):
            continue
        fields = [h.partition(".")[2] for h in header]
        model = None
        for first in chain([value], tokens):
            if first.startswith("_") or first.lower() in ("loop_", "stop_"):
                return
            values = [first] + [next(tokens, "") for _ in fields[1:]]
            row = dict(zip(fields, values))

            def get(*keys, default=""):
                return next(
                    (row[k] for k in keys if row.get(k) not in ("?", ".", "", None)),
                    default,
                )

            current = get("pdbx_pdb_model_num", default="1")
            if model is None:
                model = current
            if current != model:
                continue
            rec = get("group_pdb").upper()
            if rec not in ("ATOM", "HETATM"):
                raise ValueError("mmCIF 缺少 _atom_site.group_PDB")
            seq = get("auth_seq_id", "label_seq_id")
            name = get("auth_atom_id", "label_atom_id")
            res = get("auth_comp_id", "label_comp_id")
            ch = get("auth_asym_id", "label_asym_id", default=" ")
            if (
                len(ch) != 1
                or len(seq) > 4
                or len(name) > 4
                or len(res) > 3
                or not (name and seq and res)
            ):
                raise ValueError(
                    "链名、残基编号或原子名无法无损转为 PDB，请先规范化结构"
                )
            elem = get("type_symbol").upper()
            xyz = "".join(f"{float(get('cartn_' + a)):8.3f}" for a in "xyz")
            if len(xyz) != 24:
                raise ValueError("坐标超出 PDB 格式范围")
            atom = " " + name if len(elem) == 1 and len(name) < 4 else name
            yield (
                f"{rec:<6}      {atom:<4}{get('label_alt_id', default=' ')[0]}{res:>3} {ch}{seq:>4}"
                f"{get('pdbx_pdb_ins_code', default=' ')[0]}   {xyz}"
                f"{float(get('occupancy', default='1')):6.2f}{float(get('b_iso_or_equiv', default='0')):6.2f}          {elem:>2}"
            )
        return
    raise ValueError("未找到 mmCIF 原子表")


def box_for(points):
    box = {}
    for axis, values in zip("xyz", zip(*points)):
        low, high = min(values), max(values)
        box["center_" + axis] = round((high + low) / 2, 3)
        box["size_" + axis] = max(20, math.ceil(high - low + 12))
    return validate_box(box)


def validate_box(box):
    keys = {k + "_" + a for k in ("center", "size") for a in "xyz"}
    if not isinstance(box, dict) or set(box) != keys:
        raise ValueError("请完整填写结合盒中心和尺寸")
    result = {}
    for k, v in box.items():
        if (
            not isinstance(v, (int, float))
            or isinstance(v, bool)
            or not math.isfinite(v)
        ):
            raise ValueError("坐标必须为有限数字")
        if (k.startswith("size") and not 12 <= v <= 80) or abs(v) > 10000:
            raise ValueError("结合盒尺寸须为 12–80 Å，中心坐标须在 ±10000 Å 内")
        result[k] = round(v, 3)
    return result


def crystal(path, target=None):
    groups = defaultdict(list)
    receptor = []
    trace = []
    seen = set()
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        lines = stream if path.suffix.lower() == ".pdb" else cif_atoms(stream)
        for line in lines:
            if line.startswith("ENDMDL"):
                break
            if not line.startswith(("ATOM  ", "HETATM")):
                continue
            line = line.rstrip().ljust(80)
            res = line[17:20].strip().upper()
            if res in SOLVENT and line.startswith("HETATM"):
                continue
            key = (res, line[21].strip(), line[22:27].strip())
            atom = line[12:16].strip()
            if (key, atom) in seen:
                continue
            seen.add((key, atom))
            xyz = [float(line[i : i + 8]) for i in (30, 38, 46)]
            if not all(math.isfinite(x) for x in xyz):
                raise ValueError("晶体坐标无效")
            line = line[:16] + " " + line[17:]
            if line.startswith("ATOM  ") or res in RETAIN:
                receptor.append(line)
                if atom == "CA":
                    trace.append(xyz)
            else:
                element = line[76:78].strip().upper() or atom.lstrip("0123456789")[:1]
                groups[key].append((line, xyz, element))
    if not trace:
        raise ValueError("首个模型中未识别到蛋白质 Cα 原子")
    candidates = []
    for key, atoms in groups.items():
        heavy = [p for _, p, e in atoms if e not in {"H", "D"}]
        if len(heavy) < 5 or not any(e == "C" for _, _, e in atoms):
            receptor.extend(line for line, _, _ in atoms)
            continue
        candidates.append(
            dict(
                label=" ".join(key),
                source="crystal",
                count=len(heavy),
                box=box_for(heavy),
            )
        )
    if target:
        if len(receptor) > 99999:
            raise ValueError("单模型原子数超过 PDB 上限")
        with target.open("w", encoding="ascii") as out:
            for i, line in enumerate(receptor, 1):
                out.write(f"{line[:6]}{i:5}{line[11:]}")
            out.write("END\n")
    return dict(
        sites=sorted(candidates, key=lambda c: -c["count"]),
        trace=trace[:: max(1, math.ceil(len(trace) / 1500))],
    )


def sitemap_sites(path):
    """Read SiteMap's uncompressed MAE, excluding receptor and visualization blocks."""
    sites = []
    for block in re.split(r"(?m)^\s*f_m_ct\s*\{", path.read_text(errors="replace"))[1:]:
        head, _, body = block.partition(":::")
        keys = head.split()
        if "r_sitemap_SiteScore" not in keys:
            continue
        values, _, table = body.partition("m_atom[")
        fields = re.findall(r'"(?:[^"\\]|\\.)*"|\S+', values)
        score = float(fields[keys.index("r_sitemap_SiteScore")])
        header, _, rows = table.partition(":::")
        cols = re.findall(r"(?m)^\s*([irs]_\w+)\s*$", header)
        idx = [1 + cols.index("r_m_" + a + "_coord") for a in "xyz"]
        points = []
        for line in rows.partition(":::")[0].strip().splitlines():
            cells = re.findall(r'"(?:[^"\\]|\\.)*"|\S+', line)
            points.append([float(cells[i]) for i in idx])
        if (
            not math.isfinite(score)
            or not points
            or len(points) != int(header.split("]")[0])
        ):
            raise ValueError("SiteMap 位点记录不完整")
        sites.append(
            dict(
                source="sitemap",
                label=f"SiteMap {len(sites) + 1}",
                score=score,
                count=len(points),
                box=box_for(points),
            )
        )
    return sorted(sites, key=lambda s: -s["score"])
