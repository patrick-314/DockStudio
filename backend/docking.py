"""Docking control definitions are shared by the HTTP UI, validation and adapters."""

import math
import re


def number(label, default, low, high, help_text, integer=True):
    return dict(
        label=label, default=default, min=low, max=high, integer=integer, help=help_text
    )


def choice(label, default, options, help_text):
    return dict(label=label, default=default, options=options, help=help_text)


SCHEMA = {
    "vina": {
        "exhaustiveness": number(
            "搜索强度", 8, 1, 1024, "全局搜索的投入程度，数值越大通常耗时越长。"
        ),
        "num_modes": number(
            "输出构象上限", 9, 1, 100, "最多保留的对接构象数，实际数量可能更少。"
        ),
        "energy_range": number(
            "能量窗口 · kcal/mol",
            3,
            0,
            100,
            "仅输出与最佳构象能量差在窗口内的构象。",
            False,
        ),
        "min_rmsd": number(
            "最小 RMSD · Å", 1, 0, 100, "控制输出构象间的最小结构差异。", False
        ),
        "cpu": number("CPU 线程数", 0, 0, 256, "0 由 Vina 自动选择可用线程数。"),
        "seed": number(
            "随机种子",
            0,
            -2147483647,
            2147483647,
            "0 为自动生成，固定非零值可用于复核。",
        ),
    },
    "glide": {
        "precision": choice(
            "对接精度",
            "SP",
            {"SP": "SP · 标准", "HTVS": "HTVS · 高通量", "XP": "XP · 高精度"},
            "模式会影响采样过程与评分，取决于本机授权。",
        ),
        "poses_per_lig": number(
            "每个配体的构象上限", 1, 1, 100, "每个输入配体最多写入的姿势数。"
        ),
        "lig_vscale": number(
            "范德华半径缩放",
            0.8,
            0.01,
            2,
            "对低部分电荷配体原子应用的半径系数。",
            False,
        ),
        "lig_ccut": number(
            "部分电荷阈值", 0.15, 0, 2, "用于判断配体原子是否应用半径缩放。", False
        ),
        "epik_penalties": choice(
            "Epik 状态罚分",
            "YES",
            {"YES": "计入", "NO": "不计入"},
            "存在 Epik 状态信息时，决定是否计入对接评分。",
        ),
    },
    "gpu": {
        "nrun": number("独立运行次数", 20, 1, 1000, "每个配体执行的遗传算法运行次数。"),
        "ngen": number(
            "最大迭代代数",
            42000,
            1,
            99999,
            "每次运行的代数上限，收敛或评估预算可能提前终止运行。",
        ),
        "psize": number("种群大小", 150, 2, 2048, "每一代的候选个体数。"),
        "mrat": number(
            "变异率 · %", 2, 0, 100, "遗传算法中个体发生变异的概率。", False
        ),
        "rmstol": number(
            "聚类 RMSD · Å", 2, 0.01, 100, "输出构象聚类使用的距离容差。", False
        ),
        "autostop": choice(
            "自动停止",
            "1",
            {"1": "开启", "0": "关闭"},
            "开启后，引擎可在检测到收敛时提前停止。",
        ),
    },
}


def normalize(engine, raw):
    if engine not in SCHEMA or not isinstance(raw, dict):
        raise ValueError("无效引擎或参数格式")
    specs = SCHEMA[engine]
    if raw.keys() - specs.keys():
        raise ValueError("含不支持的对接参数，请检查引擎和预设")
    result = {}
    for key, spec in specs.items():
        value = raw.get(key, spec["default"])
        if "options" in spec:
            if not isinstance(value, str) or value not in spec["options"]:
                raise ValueError(spec["label"] + " 选项无效")
        else:
            if (
                type(value) not in (int, float)
                or not spec["min"] <= value <= spec["max"]
                or (spec["integer"] and int(value) != value)
            ):
                raise ValueError(
                    f"{spec['label']} 需在 {spec['min']}–{spec['max']} 范围内"
                    + ("，且为整数" if spec["integer"] else "")
                )
            if spec["integer"]:
                value = int(value)
        result[key] = value
    return result


def cli_args(engine, raw):
    return [
        arg
        for key, val in normalize(engine, raw).items()
        for arg in ("--" + key, str(val))
    ]


def glide_lines(raw):
    return "".join(f"{k.upper()} {v}\n" for k, v in normalize("glide", raw).items())


def grid_box(text):
    """Read AutoGrid header geometry. Missing or invalid metadata is never guessed."""
    values = {}
    for field, count in (("CENTER", 3), ("NELEMENTS", 3), ("SPACING", 1)):
        match = re.search(r"(?im)^#\s*" + field + r"[ \t]+([^\r\n]+)", text)
        if not match:
            continue
        try:
            items = [float(x) for x in match[1].split()]
        except ValueError:
            continue
        if len(items) == count and all(math.isfinite(x) for x in items):
            values[field] = items
    result = {f"center_{a}": n for a, n in zip("xyz", values.get("CENTER", []))}
    if "NELEMENTS" in values and "SPACING" in values:
        sizes = [n * values["SPACING"][0] for n in values["NELEMENTS"]]
        if all(math.isfinite(x) and x > 0 for x in sizes):
            result.update({f"size_{a}": round(n, 6) for a, n in zip("xyz", sizes)})
    return result


def site_info(data, lookup, field_text=""):
    if data["engine"] == "vina":
        return dict(label="手动结合盒", box=data["box"])
    if data["engine"] == "gpu":
        return dict(
            label="AutoGrid",
            file=lookup(data["grid"])["filename"],
            box=grid_box(field_text),
        )
    grid = lookup(data["protein"])
    site = dict(label="外部网格", file=grid["filename"])
    if grid.get("job"):
        parent = lookup(grid["job"])
        prepared = parent.get("prepared") or {}
        if prepared.get("grid") == data["protein"] and prepared.get("box"):
            box = prepared["box"]
            site.update(label="手动调整", box=box, preparation=parent["id"])
            match = next(
                (s for s in prepared.get("sites", []) if s["box"] == box), None
            )
            if match:
                site["label"] = match["label"]
                if match.get("score") is not None:
                    site["siteScore"] = match["score"]
    return site
