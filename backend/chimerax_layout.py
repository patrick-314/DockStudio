"""Grouped rounded-card publication composer (d-panel style)."""

import re

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import storage as st

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
GROUP_TINTS = {
    "ice": "#e8f3fb",
    "lilac": "#f4eef6",
    "mist": "#eaf4f2",
    "warm": "#f7f3ee",
    "plain": "#f5f7f9",
}


def _font(size, bold=False):
    candidates = (
        ["msyhbd.ttc", "arialbd.ttf", "DejaVuSans-Bold.ttf"]
        if bold
        else ["msyh.ttc", "arial.ttf", "DejaVuSans.ttf"]
    )
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _safe_color(value, fallback="#e8f3fb"):
    s = str(value or "")
    return s if HEX_RE.fullmatch(s) else GROUP_TINTS.get(s, fallback)


def compose_grouped(root, layout, fmt):
    """Render transparent structures inside rounded pastel group cards."""
    raw_groups = layout.get("groups") or []
    if not raw_groups:
        raise ValueError("请至少添加一个分组底框")
    dpi = int(layout.get("dpi", 300))
    mm = float(layout.get("mm", 180))
    margin_mm = int(layout.get("gap", 3))
    pt = int(layout.get("font", 9))
    if not 40 <= mm <= 350 or dpi not in (300, 600) or not 0 <= margin_mm <= 12 or not 5 <= pt <= 30:
        raise ValueError("检查间距、字号及尺寸范围")
    if len(raw_groups) > 8:
        raise ValueError("单行/画布最多支持 8 个分组底框")

    total_slots = sum(len(g.get("items") or []) for g in raw_groups)
    if total_slots < 1 or total_slots > 24:
        raise ValueError("分组中请放入 1–24 张图片")

    width = round(mm * dpi / 25.4)
    gap = max(round(margin_mm * dpi / 25.4), round(width * 0.01))
    outer = round(gap * 1.1)
    pad = max(round(gap * 0.9), round(12 * dpi / 72))
    badge_fs = round(pt * 1.45 * dpi / 72)
    title_fs = round(pt * 1.2 * dpi / 72)
    group_fs = round(pt * 1.05 * dpi / 72)
    sub_fs = round(pt * 0.92 * dpi / 72)
    radius = max(12, round(width * 0.012))

    # Layout groups across 1 row (up to 4 groups) or wrap cleanly into rows.
    per_row = max(1, min(len(raw_groups), int(layout.get("groupCols") or 3)))
    rows = [raw_groups[i : i + per_row] for i in range(0, len(raw_groups), per_row)]

    panel_badge = str(layout.get("panelBadge", "d")).strip()[:4]
    panel_title = str(layout.get("panelTitle", "")).strip()[:120]
    has_header = bool(panel_badge or panel_title)
    header_h = round(badge_fs * 1.75) if has_header else 0

    row_meta = []
    canvas_h = outer + header_h + (round(gap * 0.8) if has_header else 0)
    usable_w = width - outer * 2

    for row in rows:
        # Weight card width proportionally by number of items so single/double panels feel balanced.
        weights = [max(1, len(g.get("items") or [])) for g in row]
        total_w = sum(weights)
        inner_gap = gap
        avail = usable_w - inner_gap * (len(row) - 1)
        card_widths = [int(avail * w / total_w) for w in weights]
        card_widths[-1] += avail - sum(card_widths)

        max_unit_h = 0
        for g, cw in zip(row, card_widths):
            n = max(1, len(g.get("items") or []))
            slot_w = (cw - pad * 2 - round(gap * 0.7) * (n - 1)) // n
            if slot_w < sub_fs * 4:
                raise ValueError("画布过窄或单组图位过多，请增大总宽或减少分组")
            img_h = round(slot_w * 0.78)
            max_unit_h = max(max_unit_h, img_h)

        card_h = pad + round(group_fs * 1.75) + max_unit_h + round(sub_fs * 1.9) + pad
        row_meta.append((row, card_widths, max_unit_h, card_h))
        canvas_h += card_h + gap

    canvas_h = canvas_h - gap + outer
    if width * canvas_h > 65000000:
        raise ValueError("画布过大，请调整尺寸或分辨率")

    ext = {"PDF": "pdf", "TIFF": "tiff", "PNG": "png"}[fmt]
    bg = (255, 255, 255, 0 if layout.get("transparent") and fmt != "PDF" else 255)
    canvas = Image.new("RGBA", (width, canvas_h), bg)
    draw = ImageDraw.Draw(canvas)

    f_badge = _font(badge_fs, bold=True)
    f_title = _font(title_fs, bold=True)
    f_group = _font(group_fs, bold=True)
    f_sub = _font(sub_fs, bold=True)

    y = outer
    if has_header:
        hx = outer
        if panel_badge:
            draw.text((hx, y), panel_badge, fill="#111827", font=f_badge)
            hx += int(draw.textlength(panel_badge, font=f_badge)) + round(badge_fs * 0.65)
        if panel_title:
            ty = y + max(0, (badge_fs - title_fs) // 2 + round(badge_fs * 0.08))
            draw.text((hx, ty), panel_title, fill="#111827", font=f_title)
        y += header_h + round(gap * 0.8)

    warn = []
    skipped = []
    placed = 0
    for row, card_widths, img_h, card_h in row_meta:
        x = outer
        for g, cw in zip(row, card_widths):
            tint = _safe_color(g.get("tint"), GROUP_TINTS["ice"])
            draw.rounded_rectangle(
                [x, y, x + cw, y + card_h],
                radius=radius,
                fill=tint,
            )
            gtitle = str(g.get("title", "")).strip()[:60]
            if gtitle:
                tw = draw.textlength(gtitle, font=f_group)
                draw.text(
                    (x + (cw - tw) / 2, y + pad),
                    gtitle,
                    fill="#14221e",
                    font=f_group,
                )
            items = g.get("items") or []
            n = max(1, len(items))
            slot_gap = round(gap * 0.7)
            slot_w = (cw - pad * 2 - slot_gap * (n - 1)) // n
            sy = y + pad + round(group_fs * 1.75)
            for idx, item in enumerate(items):
                sx = x + pad + idx * (slot_w + slot_gap)
                ref = item.get("id", "")
                label = str(item.get("label", "")).strip()[:48]
                entry = st.item(root, ref) if ref else None
                if entry and entry["kind"] != "figure":
                    raise ValueError("分组图位只能放入图片")
                if not entry or not st.local_path(root, entry["path"]).is_file():
                    if not layout.get("skipMissing"):
                        raise ValueError(f"分组「{gtitle or '未命名'}」存在缺图，请补齐")
                    skipped.append(label or ref or f"#{idx + 1}")
                else:
                    with Image.open(st.source(root, ref)) as src:
                        scale = min(slot_w / src.width, img_h / src.height)
                        if scale > 1.01:
                            warn.append(label or entry["name"])
                        im = ImageOps.contain(
                            src.convert("RGBA"), (slot_w, img_h), Image.Resampling.LANCZOS
                        )
                    canvas.alpha_composite(
                        im,
                        (sx + (slot_w - im.width) // 2, sy + (img_h - im.height) // 2),
                    )
                    placed += 1
                if label:
                    lw = draw.textlength(label, font=f_sub)
                    draw.text(
                        (sx + (slot_w - lw) / 2, sy + img_h + round(sub_fs * 0.55)),
                        label,
                        fill="#1f2937",
                        font=f_sub,
                    )
            x += cw + gap
        y += card_h + gap

    if placed == 0:
        raise ValueError("请至少在分组中放入一张有效图片")

    messages = []
    if skipped:
        messages.append("跳过缺图 " + ", ".join(skipped))
    if warn:
        messages.append("建议提高原图分辨率 " + ", ".join(warn[:4]))

    result = st.record(
        "export",
        layout["name"] + "." + ext,
        layout=layout,
        dimensions=[width, canvas_h],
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
