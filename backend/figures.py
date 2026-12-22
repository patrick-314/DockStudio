import math

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import storage as st


def compose(root, layout, fmt):
    if layout.get("styleMode") == "grouped":
        from . import chimerax_layout

        return chimerax_layout.compose_grouped(root, layout, fmt)
    ids = layout["ids"]
    cols = int(layout["cols"])
    dpi = int(layout["dpi"])
    mm = float(layout["mm"])
    margin = int(layout["gap"])
    pt = int(layout["font"])
    if (
        not 1 <= len(ids) <= 24
        or not 1 <= cols <= 4
        or not 40 <= mm <= 350
        or dpi not in (300, 600)
        or not 0 <= margin <= 12
        or not 5 <= pt <= 30
    ):
        raise ValueError("检查图位数量、间距、字号及尺寸")
    rows = math.ceil(len(ids) / cols)
    width = round(mm * dpi / 25.4)
    gap = round(margin * dpi / 25.4)
    fs = round(pt * dpi / 72)
    cell = (width - gap * (cols + 1)) // cols
    if cell < fs * 3:
        raise ValueError("请增大画布或减小间距与字号")
    height = round(cell * 0.75)
    block = height + fs * 2
    full = (block + gap) * rows + gap
    if width * full > 65000000:
        raise ValueError("画布过大，请分组或调整尺寸")
    ext = {"PDF": "pdf", "TIFF": "tiff", "PNG": "png"}[fmt]
    bg = (255, 255, 255, 0 if layout.get("transparent") and fmt != "PDF" else 255)
    canvas = Image.new("RGBA", (width, full), bg)
    painter = ImageDraw.Draw(canvas)
    font = ImageFont.truetype("msyhbd.ttc", fs)
    warn = []
    skipped = []
    for i, ref in enumerate(ids):
        entry = st.item(root, ref) if ref else None
        if entry and entry["kind"] != "figure":
            raise ValueError("请选择图片")
        if not entry or not st.local_path(root, entry["path"]).is_file():
            if not layout.get("skipMissing"):
                raise ValueError("图位 " + chr(i + 65) + " 缺图，请刷新后核对")
            skipped.append(chr(i + 65))
            continue
        x = gap + (i % cols) * (gap + cell)
        y = gap + (i // cols) * (block + gap)
        with Image.open(st.source(root, ref)) as src:
            scale = min(cell / src.width, height / src.height)
            if scale > 1.01:
                warn.append(chr(i + 65))
            im = ImageOps.contain(
                src.convert("RGBA"), (cell, height), Image.Resampling.LANCZOS
            )
        canvas.alpha_composite(
            im, (x + (cell - im.width) // 2, y + fs * 2 + (height - im.height) // 2)
        )
        titles = layout.get("slotTitles", [])
        title = titles[i] if i < len(titles) else layout.get("titles", {}).get(ref, "")
        label = (chr(i + 65) + "   " if layout.get("letters", True) else "") + title
        if painter.textlength(label, font=font) > cell:
            raise ValueError("图位 " + chr(i + 65) + " 标题过长，请缩短")
        painter.text((x, y), label, fill="#182922", font=font)
    if len(skipped) == len(ids):
        raise ValueError("请至少放入一张图片")
    messages = []
    if skipped:
        messages.append("保留空位 " + ", ".join(skipped))
    if warn:
        messages.append("建议提高原图分辨率 " + ", ".join(warn))
    result = st.record(
        "export",
        layout["name"] + "." + ext,
        layout=layout,
        dimensions=[width, full],
        warning=" · ".join(messages),
    )
    folder = root / "exports" / result["id"]
    folder.mkdir(parents=True)
    out = folder / ("figure." + ext)
    if fmt == "PDF":
        canvas = canvas.convert("RGB")
    canvas.save(out, format=fmt, dpi=(dpi, dpi), resolution=dpi)
    st.save(root, st.attach(root, result, out))
    return result
