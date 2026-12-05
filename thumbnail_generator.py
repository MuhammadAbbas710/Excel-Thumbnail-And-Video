"""2000x1500 Etsy thumbnail rendering and spec-based modifications (Pillow)."""
from __future__ import annotations

import copy

from PIL import Image, ImageDraw, ImageFilter

from ai_service import StudioPlan, ThumbnailChanges, safe_text
from engine import (StudioError, dashboard_sheet, ellipsize, fit_text, font, mix, normalize_hex,
                    readable, similar)

SIZE = (2000, 1500)


def default_spec(analysis: dict, reference: dict, title: str = "", brand: str = "",
                 plan: StudioPlan | None = None) -> dict:
    """Design spec from local analysis, refined by a Gemini plan when one is supplied."""
    pal = dict(analysis["palette"])
    name = analysis["name"].replace("_", " ").replace("-", " ").strip().title()
    sheet = dashboard_sheet(analysis)
    facts = [f["id"] for f in analysis["facts"]]
    spec = {"title": title.strip() or name[:48], "brand": brand.strip()[:40],
            "subtitle": f"Excel workbook with {analysis['facts'][0]['label']}",
            "badge": "EXCEL TEMPLATE", "feature_ids": facts[:4], "layout": reference["layout"],
            "font_family": "modern", "mockup": "laptop", "preview_sheet": sheet["name"],
            "colors": pal, "title_color": None, "color_map": [],
            "title_scale": 1.0, "mockup_scale": 1.0, "minimal": False,
            "show_subtitle": True, "show_features": True, "show_badge": True, "show_brand": True}
    if reference["dark"]:
        pal["background"] = mix(pal["primary"], "#000000", 0.72)
        pal["text"] = "#FFFFFF"
    if plan:
        spec["title"] = title.strip() or safe_text(plan.title, analysis, spec["title"], 60)
        spec["subtitle"] = safe_text(plan.subtitle, analysis, spec["subtitle"], 100)
        spec["badge"] = safe_text(plan.badge, analysis, spec["badge"], 22)
        chosen = [i for i in plan.feature_ids if i in facts]
        spec["feature_ids"] = chosen[:4] or spec["feature_ids"]
        spec.update(layout=plan.layout, font_family=plan.font_family, mockup=plan.mockup)
        for role in ("background", "primary", "accent"):
            pal[role] = normalize_hex(getattr(plan, role)) or pal[role]
        pal["text"] = readable(pal["text"], pal["background"], 7)
    return spec


def apply_changes(spec: dict, ch: ThumbnailChanges, analysis: dict) -> dict:
    """Return a new spec with only the requested changes applied."""
    s = copy.deepcopy(spec)
    data = ch.model_dump(exclude_none=True)
    for key in ("layout", "font_family", "mockup", "minimal", "show_subtitle", "show_features",
                "show_badge", "show_brand"):
        if key in data:
            s[key] = data[key]
    for key, limit in (("title", 80), ("subtitle", 120), ("badge", 24)):
        if key in data:
            s[key] = safe_text(data[key], analysis, s[key], limit)
            s[f"show_{key}"] = True
    if s["minimal"] and "minimal" in data:
        for key in ("show_features", "show_badge"):
            s[key] = data.get(key, False)
    replace_colors(s, data.get("replace_from"), data.get("replace_to"))
    for role, key in (("background", "background"), ("primary", "primary"), ("accent", "accent"),
                      ("text", "text_color")):
        if value := normalize_hex(data.get(key)):
            s["colors"][role] = value
    if value := normalize_hex(data.get("title_color")):
        s["title_color"] = value
    for key in ("title_scale", "mockup_scale"):
        if mult := data.get(f"{key}_multiplier"):
            s[key] = round(min(1.6, max(0.6, s[key] * mult)), 3)
    if "feature_ids" in data:
        known = {f["id"] for f in analysis["facts"]}
        s["feature_ids"] = [i for i in data["feature_ids"] if i in known][:4]
        s["show_features"] = True
    if data.get("preview_sheet") in [x["name"] for x in analysis["sheets"]]:
        s["preview_sheet"] = data["preview_sheet"]
    return s


def replace_colors(spec: dict, source, target) -> None:
    source, target = normalize_hex(source), normalize_hex(target)
    if not (source and target):
        return
    for role, value in spec["colors"].items():
        if similar(value, source):
            spec["colors"][role] = target if role != "background" else mix(target, "#FFFFFF", 0.85)
    if spec.get("title_color") and similar(spec["title_color"], source):
        spec["title_color"] = target
    spec["color_map"].append([source, target])


def mapped(color: str | None, spec: dict) -> str | None:
    """Apply accumulated colour replacements to a workbook cell colour."""
    for source, target in spec.get("color_map", []):
        if color and similar(color, source):
            color = mix(target, "#FFFFFF", 0.8) if _light(color) else target
    return color


def _light(c: str) -> bool:
    return sum(int(c[i:i + 2], 16) for i in (1, 3, 5)) > 600


def render_sheet(sheet: dict, size: tuple[int, int], spec: dict, reveal: float = 1.0,
                 highlight: str = "") -> Image.Image:
    """Draw an illustration of a worksheet from its real preview cells."""
    w, h = size
    colors, family = spec["colors"], spec["font_family"]
    img = Image.new("RGB", size, "#FFFFFF")
    d = ImageDraw.Draw(img)
    bar = int(h * 0.09)
    d.rectangle((0, 0, w, bar), fill=colors["primary"])
    f_bar = font(int(bar * 0.45), True, family)
    d.text((bar * 0.4, bar / 2), ellipsize(d, sheet["name"], f_bar, w * 0.8), font=f_bar,
           fill=readable("#FFFFFF", colors["primary"], 3), anchor="lm")
    top = bar
    kpis = sheet["kpis"][:3]
    if kpis and sheet["role"] == "dashboard":
        kh, gap = int(h * 0.2), int(w * 0.018)
        kw = (w - gap * (len(kpis) + 1)) // len(kpis)
        for i, k in enumerate(kpis):
            x = gap + i * (kw + gap)
            d.rounded_rectangle((x, top + gap, x + kw, top + kh), 14, fill=mix(colors["primary"], "#FFFFFF", 0.9))
            d.rectangle((x, top + gap + 12, x + 7, top + kh - 12), fill=colors["accent"])
            f, lines, _ = fit_text(d, k["label"], kw - 40, int(kh * 0.3), int(kh * 0.17), False, family, 1, 10)
            d.text((x + 24, top + gap + kh * 0.14), lines[0], font=f, fill="#4A535C")
            f, lines, _ = fit_text(d, k["value"] or "ƒx auto", kw - 40, int(kh * 0.45), int(kh * 0.3),
                                   True, family, 1, 12)
            d.text((x + 24, top + gap + kh * 0.42), lines[0], font=f, fill="#17202A")
        top += kh + gap
    rows, widths = sheet["preview"]["rows"], sheet["preview"]["widths"]
    if not rows or not any(c["text"] or c["fill"] for r in rows for c in r):
        d.text((w / 2, (h + top) / 2), "Empty worksheet", font=font(int(h * 0.05), False, family),
               fill="#8A8F98", anchor="mm")
        return img
    gutter, letter_h = int(w * 0.045), int(h * 0.045)
    scale = (w - gutter) / sum(widths)
    xs = [gutter]
    for cw in widths:
        xs.append(xs[-1] + cw * scale)
    row_h = max(int(h * 0.052), min(int((h - top - letter_h) / len(rows)), int(h * 0.085)))
    small = font(max(10, int(letter_h * 0.52)), False, family)
    d.rectangle((0, top, w, top + letter_h), fill="#EEF0F3")
    for i in range(len(widths)):
        d.text(((xs[i] + xs[i + 1]) / 2, top + letter_h / 2), chr(65 + i), font=small, fill="#6B737C", anchor="mm")
        d.line((xs[i], top, xs[i], h), fill="#D9DDE2")
    y = top + letter_h
    visible = max(1, round(len(rows) * reveal))
    size_px = max(11, int(row_h * 0.43))
    for r, row in enumerate(rows):
        if y >= h:
            break
        d.text((gutter / 2, y + row_h / 2), str(r + 1), font=small, fill="#6B737C", anchor="mm")
        for i, cell in enumerate(row if r < visible else []):
            box = (xs[i] + 1, y + 1, xs[i + 1] - 1, y + row_h - 1)
            fill = mapped(cell["fill"], spec)
            if fill:
                d.rectangle(box, fill=fill)
            if highlight and cell["kind"] == highlight:
                tint = colors["accent"]
                d.rectangle(box, fill=mix(tint, "#FFFFFF", 0.72), outline=tint, width=3)
                fill = mix(tint, "#FFFFFF", 0.72)
            if cell["text"]:
                f = font(size_px, cell["bold"], family)
                color = readable(mapped(cell["color"], spec) or "#222A31", fill or "#FFFFFF", 3)
                d.text((box[0] + 9, y + row_h / 2), ellipsize(d, cell["text"], f, box[2] - box[0] - 14),
                       font=f, fill=color, anchor="lm")
        y += row_h
        d.line((0, y, w, y), fill="#D9DDE2")
    return img


def shadowed(canvas: Image.Image, img: Image.Image, xy, radius: int = 24, blur: int = 28) -> None:
    """Paste img with rounded corners and a soft drop shadow."""
    x, y = int(xy[0]), int(xy[1])
    w, h = img.size
    pad = blur * 3
    shadow = Image.new("L", (w + pad * 2, h + pad * 2), 0)
    ImageDraw.Draw(shadow).rounded_rectangle((pad, pad, pad + w, pad + h), radius, fill=80)
    shadow = shadow.filter(ImageFilter.GaussianBlur(blur))
    canvas.paste((10, 14, 20), (x - pad, y - pad + blur), shadow)
    corners = Image.new("L", img.size, 0)
    ImageDraw.Draw(corners).rounded_rectangle((0, 0, w - 1, h - 1), radius, fill=255)
    canvas.paste(img, (x, y), corners)


def draw_mockup(canvas, sheet, box, spec) -> None:
    """Laptop or application-window mockup fitted inside box, containing the sheet illustration."""
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    laptop = spec["mockup"] == "laptop"
    ratio = 1.52 if laptop else 1.45
    w = int(min(bw, bh * ratio))
    h = int(w / ratio)
    x, y = int(x0 + (bw - w) / 2), int(y0 + (bh - h) / 2)
    if laptop:
        base_h = int(h * 0.075)
        lid_w, lid_h = int(w * 0.86), h - base_h
        lx, bezel = x + (w - lid_w) // 2, int(w * 0.018)
        shadowed(canvas, Image.new("RGB", (lid_w, lid_h), "#1B1E23"), (lx, y), 30)
        screen = render_sheet(sheet, (1200, int(1200 * (lid_h - 2 * bezel) / (lid_w - 2 * bezel))), spec)
        canvas.paste(screen.resize((lid_w - 2 * bezel, lid_h - 2 * bezel), Image.LANCZOS), (lx + bezel, y + bezel))
        base = Image.new("RGB", (w, base_h), "#C9CDD3")
        bd = ImageDraw.Draw(base)
        bd.rectangle((0, base_h * 0.6, w, base_h), fill="#9AA0A8")
        bd.rounded_rectangle((w * 0.42, -12, w * 0.58, base_h * 0.32), 12, fill="#A9AFB7")
        shadowed(canvas, base, (x, y + lid_h), base_h // 2, 18)
    else:
        top = int(h * 0.07)
        win = Image.new("RGB", (w, h), "#E4E7EB")
        wd = ImageDraw.Draw(win)
        for i, c in enumerate(("#EC6A5E", "#F4BF4F", "#61C554")):
            r = top * 0.18
            cx = top * (0.6 + i * 0.6)
            wd.ellipse((cx - r, top / 2 - r, cx + r, top / 2 + r), fill=c)
        screen = render_sheet(sheet, (1200, int(1200 * (h - top) / w)), spec)
        win.paste(screen.resize((w, h - top), Image.LANCZOS), (0, top))
        shadowed(canvas, win, (x, y), 28)


def _text_block(d, text, x, y, w, h, size, color, bold, family, align, max_lines) -> int:
    f, lines, lh = fit_text(d, text, w, h, size, bold, family, max_lines, 24)
    for line in lines:
        d.text((x + w / 2 if align == "center" else x, y), line, font=f, fill=color,
               anchor="ma" if align == "center" else "la")
        y += lh
    return y


def render(spec: dict, analysis: dict, test_mode: bool = False) -> Image.Image:
    try:
        return _render(spec, analysis, test_mode)
    except (OSError, ValueError, KeyError) as exc:
        raise StudioError(f"Thumbnail rendering failed: {exc}") from exc


def _render(spec, analysis, test_mode):
    c, family = spec["colors"], spec["font_family"]
    sheet = next((s for s in analysis["sheets"] if s["name"] == spec["preview_sheet"]),
                 dashboard_sheet(analysis))
    W, H = SIZE
    bg = c["background"]
    img = Image.new("RGB", SIZE, bg)
    deco = Image.new("L", SIZE, 0)
    dd = ImageDraw.Draw(deco)
    stacked = spec["layout"] == "stacked"
    right_text = spec["layout"] == "split_right"
    if not spec["minimal"]:
        cx = 150 if right_text else W - 120
        dd.ellipse((cx - 760, -520, cx + 760, 1000), fill=34)
        dd.ellipse((W - cx - 430, H - 330, W - cx + 430, H + 530), fill=26)
        img.paste(Image.new("RGB", SIZE, c["primary"]), mask=deco)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, W, 18), fill=c["primary"])
    text = readable(c["text"], bg, 4.5)
    title_color = readable(spec["title_color"] or text, bg, 2.5)
    align = "center" if stacked else "left"
    if stacked:
        tx, tw = 150, 1700
    else:
        mockup_w = int(min(1300, 1060 * spec["mockup_scale"]))
        tw = min(740, W - 110 - mockup_w - 70)  # a larger mockup narrows the text column
        tx = W - 110 - tw if right_text else 110
    y = 90 if stacked else 150

    if spec["show_badge"] and spec["badge"]:
        f = font(34, True, family)
        label = ellipsize(d, spec["badge"].upper(), f, tw - 80)
        bw = d.textlength(label, font=f) + 70
        bx = tx + (tw - bw) / 2 if stacked else tx
        d.rounded_rectangle((bx, y, bx + bw, y + 70), 35, fill=c["accent"])
        d.text((bx + bw / 2, y + 35), label, font=f, fill=readable("#FFFFFF", c["accent"], 3), anchor="mm")
        y += 105
    scale = spec["title_scale"]
    y = _text_block(d, spec["title"], tx, y, tw, int((250 if stacked else 480) * min(scale, 1.25)),
                    int((108 if stacked else 124) * scale), title_color, True, family, align,
                    2 if stacked else 4)
    bar_x = tx + tw / 2 - 80 if stacked else tx
    d.rounded_rectangle((bar_x, y + 18, bar_x + 160, y + 30), 6, fill=c["accent"])
    y += 62
    if spec["show_subtitle"] and spec["subtitle"]:
        y = _text_block(d, spec["subtitle"], tx, y, tw, 130 if stacked else 200, 46, mix(text, bg, 0.12),
                        False, family, align, 2 if stacked else 3) + 30

    labels = {f["id"]: f["label"] for f in analysis["facts"]}
    features = [labels[i] for i in spec["feature_ids"] if i in labels] if spec["show_features"] else []
    if stacked:
        bottom = 1330 if features else 1420
        grow = spec["mockup_scale"]
        mw, mh = min(1900, 1350 * grow), (bottom - y - 10)
        draw_mockup(img, sheet, (int((W - mw) / 2), int(y + 10), int((W + mw) / 2), int(y + 10 + mh * min(1, grow))), spec)
        d = ImageDraw.Draw(img)
        if features:
            gap, fw = 24, (1800 - 24 * (len(features) - 1)) // len(features)
            for i, label in enumerate(features):
                x = 100 + i * (fw + gap)
                d.rounded_rectangle((x, 1350, x + fw, 1440), 24, fill=c["card"])
                f, lines, _ = fit_text(d, label, fw - 40, 60, 34, True, family, 1, 18)
                d.text((x + fw / 2, 1395), lines[0], font=f, fill=readable(c["primary"], c["card"]), anchor="mm")
    else:
        step = min(112, int((1370 - y) / max(len(features), 1)))
        for label in features:
            if step < 66:
                break
            h = step - 18
            d.rounded_rectangle((tx, y, tx + tw, y + h), 22, fill=c["card"])
            d.ellipse((tx + 22, y + h / 2 - 22, tx + 66, y + h / 2 + 22), fill=c["primary"])
            tick = readable("#FFFFFF", c["primary"], 3)
            d.line([(tx + 33, y + h / 2), (tx + 41, y + h / 2 + 9), (tx + 56, y + h / 2 - 10)],
                   fill=tick, width=6, joint="curve")
            f, lines, _ = fit_text(d, label, tw - 120, h, 38, True, family, 1, 20)
            d.text((tx + 92, y + h / 2), lines[0], font=f, fill=readable("#20262D", c["card"]), anchor="lm")
            y += step
        grow = spec["mockup_scale"]
        mw = mockup_w
        mh = int(mw / 1.45)
        center = mw // 2 + 30 if right_text else W - mw // 2 - 30
        draw_mockup(img, sheet, (center - mw // 2, 750 - mh // 2, center + mw // 2, 750 + mh // 2), spec)
        d = ImageDraw.Draw(img)

    if spec["show_brand"] and spec["brand"]:
        f = font(34, True, family)
        label = ellipsize(d, spec["brand"], f, 700)
        if stacked:
            d.text((60, 48), label, font=f, fill=text)
        else:
            d.text((tx, H - 90), label, font=f, fill=text)
    if test_mode:
        f = font(26, True, family)
        label = "LOCAL TEST MODE · not AI-generated"
        tw_ = d.textlength(label, font=f)
        d.rounded_rectangle((W - tw_ - 70, H - 55, W - 20, H - 12), 12, fill="#111418")
        d.text((W - 45, H - 33), label, font=f, fill="#FFD866", anchor="rm")
    return img
