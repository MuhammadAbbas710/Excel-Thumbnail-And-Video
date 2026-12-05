"""Workbook analysis, colour extraction, image validation and shared utilities."""
from __future__ import annotations

import colorsys
import datetime as dt
import hashlib
import io
import re
import zipfile
from collections import Counter
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET

from openpyxl import load_workbook
from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.utils import get_column_letter, range_boundaries
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

MAX_XLSX_MB, MAX_IMAGE_MB, MAX_UNZIPPED_MB = 20, 15, 150
MAX_PIXELS = 40_000_000
MAX_SHEETS, SCAN_ROWS, SCAN_COLS = 25, 300, 40
PREVIEW_ROWS, PREVIEW_COLS = 16, 9
DEFAULT_PALETTE = {"background": "#F5F6F8", "primary": "#1F4E79", "accent": "#E8A33D",
                   "text": "#17202A", "card": "#FFFFFF"}


class StudioError(Exception):
    """An error whose message is safe and useful to show to the user."""


def file_hash(*parts: bytes | str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode() if isinstance(p, str) else p)
        h.update(b"\0")
    return h.hexdigest()[:20]


# ---------------------------------------------------------------- colours
def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgb_to_hex(rgb) -> str:
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(round(c)))) for c in rgb[:3])


def normalize_hex(value) -> str | None:
    if not isinstance(value, str):
        return None
    v = value.strip().lstrip("#")
    if len(v) == 8:
        v = v[2:]
    return "#" + v.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", v) else None


def mix(a: str, b: str, t: float) -> str:
    return rgb_to_hex([x + (y - x) * t for x, y in zip(hex_to_rgb(a), hex_to_rgb(b))])


def luminance(h: str) -> float:
    def ch(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(c) for c in hex_to_rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def readable(fg: str, bg: str, minimum: float = 4.0) -> str:
    """Return fg if legible on bg, otherwise a near-black or white."""
    if contrast(fg, bg) >= minimum:
        return fg
    return max(("#111418", "#FFFFFF"), key=lambda c: contrast(c, bg))


def saturation(h: str) -> float:
    return colorsys.rgb_to_hsv(*(c / 255 for c in hex_to_rgb(h)))[1]


def similar(a: str, b: str) -> bool:
    """Same colour family: close hue for colourful colours, close value for greys."""
    ha, sa, va = colorsys.rgb_to_hsv(*(c / 255 for c in hex_to_rgb(a)))
    hb, sb, vb = colorsys.rgb_to_hsv(*(c / 255 for c in hex_to_rgb(b)))
    if sa < 0.15 or sb < 0.15:
        return sa < 0.15 and sb < 0.15 and abs(va - vb) < 0.12
    return min(abs(ha - hb), 1 - abs(ha - hb)) < 0.09


def build_palette(counts: Counter, theme: list[str]) -> dict:
    """Assign design roles from colours actually used in the workbook (theme as fallback)."""
    used = [c for c, _ in counts.most_common()]
    pool = used + [c for c in theme[4:10] if c not in used]
    vivid = [c for c in pool if saturation(c) > 0.25 and 0.01 < luminance(c) < 0.75]
    dark = [c for c in used if luminance(c) < 0.2]
    primary = (vivid or dark or [DEFAULT_PALETTE["primary"]])[0]
    accent = next((c for c in vivid[1:] if not similar(c, primary)),
                  DEFAULT_PALETTE["accent"] if not similar(primary, DEFAULT_PALETTE["accent"]) else "#2E8B84")
    light = next((c for c in used if luminance(c) > 0.75 and c != "#FFFFFF"), None)
    background = light or mix(primary, "#FFFFFF", 0.92)
    return {"background": background, "primary": primary, "accent": accent,
            "text": readable(mix(primary, "#000000", 0.55), background, 7), "card": "#FFFFFF"}


def _theme_colors(wb) -> list[str]:
    xml = getattr(wb, "loaded_theme", None)
    if not xml:
        return []
    try:
        ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        scheme = ET.fromstring(xml).find(".//a:clrScheme", ns)
        found = {}
        for node in scheme:
            child = node[0]
            found[node.tag.split("}")[1]] = normalize_hex(child.get("lastClr") or child.get("val"))
        order = ["lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3", "accent4",
                 "accent5", "accent6", "hlink", "folHlink"]
        return [found.get(k) or "#808080" for k in order]
    except (ET.ParseError, TypeError, IndexError):
        return []


def _resolve_color(color, theme: list[str]) -> str | None:
    if color is None:
        return None
    try:
        if color.type == "rgb":
            return normalize_hex(color.rgb)
        if color.type == "theme" and color.theme < len(theme):
            base = theme[color.theme]
        elif color.type == "indexed" and color.indexed < 64:
            base = normalize_hex(COLOR_INDEX[color.indexed])
        else:
            return None
        tint = color.tint or 0
        if tint:
            h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in hex_to_rgb(base)))
            l = l * (1 + tint) if tint < 0 else l * (1 - tint) + tint
            base = rgb_to_hex([c * 255 for c in colorsys.hls_to_rgb(h, l, s)])
        return base
    except (AttributeError, TypeError, ValueError):
        return None


# ---------------------------------------------------------------- privacy
_PII = [(re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
        (re.compile(r"https?://\S+"), "[link]"),
        (re.compile(r"\+?\d[\d\s().-]{7,}\d"), "[number]")]
_PRIVATE_HEADER = re.compile(r"name|customer|client|e-?mail|phone|address|account|iban|ssn|passport|"
                             r"contact|employee|patient|student|card", re.I)


def mask(text: str) -> str:
    for pattern, repl in _PII:
        text = pattern.sub(repl, text)
    return text


def clean_formula(formula: str) -> str:
    """Strip literals and external file paths so formulas carry structure only."""
    formula = re.sub(r'"[^"]*"', '"…"', formula)
    formula = re.sub(r"'?[^'=(,]*\[[^\]]+\][^'!]*'?!", "[external]!", formula)
    return mask(formula)[:140]


def _fmt(value, number_format: str = "General") -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (dt.datetime, dt.date)):
        return value.strftime("%d %b %Y")
    if isinstance(value, (int, float)):
        nf = number_format or ""
        if "%" in nf:
            return f"{value:.0%}"
        symbol = next((s for s in "$€£" if s in nf), "")
        body = f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"
        return symbol + body
    return mask(str(value))[:60]


def _type_name(v) -> str:
    if isinstance(v, bool):
        return "true/false"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, (dt.date, dt.time)):
        return "date/time"
    return "text"


# ---------------------------------------------------------------- analysis
def _formula_text(value) -> str | None:
    if isinstance(value, str) and value.startswith("=") and len(value) > 1:
        return value
    text = getattr(value, "text", None)  # array formulas
    return text if isinstance(text, str) and text.startswith("=") else None


def _header_row(rows) -> int | None:
    best, best_score = None, 1.9
    for idx, row in enumerate(rows[:25]):
        texts = [c for c in row if isinstance(c.value, str) and c.value.strip() and not _formula_text(c.value)]
        if len(texts) < 2:
            continue
        styled = sum(bool(c.font and c.font.b) or bool(c.fill and c.fill.fill_type) for c in texts)
        below = rows[idx + 1] if idx + 1 < len(rows) else []
        score = len(texts) + styled * 1.5 + (1 if any(c.value is not None for c in below) else 0)
        if score > best_score:
            best, best_score = idx, score
    return best


def _validation_options(ws, dv) -> list[str]:
    f = (dv.formula1 or "").strip()
    if f.startswith('"'):
        return [mask(o.strip()) for o in f.strip('"').split(",") if o.strip()][:8]
    try:
        ref = f.lstrip("=")
        sheet = ws
        if "!" in ref:
            name, ref = ref.rsplit("!", 1)
            sheet = ws.parent[name.strip("'")]
        c1, r1, c2, r2 = range_boundaries(ref.replace("$", ""))
        out = [_fmt(sheet.cell(r, c).value) for r in range(r1, min(r2, r1 + 40) + 1)
               for c in range(c1, c2 + 1)]
        return [o for o in out if o and not o.startswith("=")][:8]
    except (KeyError, ValueError, TypeError):
        return []


def _chart_title(chart) -> str:
    try:
        runs = chart.title.tx.rich.p[0].r
        return mask("".join(r.t for r in runs))[:60]
    except (AttributeError, IndexError, TypeError):
        return ""


def _purpose(name: str, headers: list[str], formulas: int, charts: int, inputs: int) -> tuple[str, str]:
    n = name.lower()
    rules = [("instructions", r"instruction|read ?me|guide|how|start here|help", "Explains how to use the workbook"),
             ("dashboard", r"dashboard|summary|overview|report", "Summarises key results"),
             ("settings", r"setting|list|config|setup|lookup|categor|drop", "Holds setup values and lists"),
             ("tracker", r"track|log|transaction|entr|data|register|inventory|expense|income|order|sales",
              "Records entries")]
    for role, pattern, text in rules:
        if re.search(pattern, n):
            break
    else:
        if charts:
            role, text = "dashboard", "Summarises key results"
        elif inputs:
            role, text = "tracker", "Records entries"
        elif formulas:
            role, text = "calculator", "Calculates results"
        else:
            role, text = "reference", "Reference information"
    if headers:
        text += " (" + ", ".join(headers[:4]) + ")"
    return role, text


def _analyze_sheet(ws, values_ws, theme, fills: Counter, fonts: Counter) -> dict:
    max_row, max_col = min(ws.max_row or 1, SCAN_ROWS), min(ws.max_column or 1, SCAN_COLS)
    rows = list(ws.iter_rows(min_row=1, max_row=max_row, max_col=max_col))
    h_idx = _header_row(rows)
    if h_idx is not None:  # a "header" row sitting on only a row or two of formulas is a KPI block
        cols = [c.column for c in rows[h_idx] if isinstance(c.value, str)]
        body = [r for r in rows[h_idx + 1:] if any(r[i - 1].value is not None for i in cols)]
        if 0 < len(body) <= 2 and all(_formula_text(r[i - 1].value) for r in body for i in cols
                                      if r[i - 1].value is not None):
            h_idx = None
    headers, header_cols = [], {}
    if h_idx is not None:
        for c in rows[h_idx]:
            if isinstance(c.value, str) and c.value.strip() and not _formula_text(c.value):
                header_cols[c.column] = mask(c.value.strip())[:40]
        headers = list(header_cols.values())

    validations = []
    validated = []
    for dv in ws.data_validations.dataValidation:
        ranges = str(dv.sqref).split()
        bounds = [range_boundaries(r) for r in ranges]
        validated += bounds
        col = bounds[0][0] if bounds else None
        validations.append({"range": ", ".join(ranges)[:60], "type": dv.type or "any",
                            "header": header_cols.get(col, ""),
                            "options": _validation_options(ws, dv) if dv.type == "list" else []})

    formulas, functions, formula_cols, input_cols = [], Counter(), Counter(), Counter()
    formula_count, input_cells, kpis, samples = 0, [], [], {}
    kinds = {}
    for r_i, row in enumerate(rows):
        for c in row:
            if c.value is not None or (c.fill and c.fill.fill_type == "solid"):
                if c.fill and c.fill.fill_type == "solid":
                    col = _resolve_color(c.fill.fgColor, theme)
                    if col and col not in ("#000000", "#FFFFFF"):
                        fills[col] += 1
                if c.value is not None and c.font:
                    col = _resolve_color(c.font.color, theme)
                    if col and col not in ("#000000", "#FFFFFF"):
                        fonts[col] += 1
            f = _formula_text(c.value)
            in_table = h_idx is not None and r_i > h_idx and c.column in header_cols
            if f:
                formula_count += 1
                kinds[c.coordinate] = "formula"
                found = re.findall(r"([A-Z][A-Z0-9.]+)\(", f.upper())
                functions.update(x.replace("_XLFN.", "") for x in found)
                header = header_cols.get(c.column, "") if in_table else ""
                if header:
                    formula_cols[header] += 1
                if len(formulas) < 12:
                    formulas.append({"cell": c.coordinate, "formula": clean_formula(f), "header": header})
                continue
            is_validated = any(a <= c.column <= x and b <= c.row <= y for a, b, x, y in validated)
            unlocked = c.protection is not None and c.protection.locked is False
            is_input = unlocked or is_validated or (in_table and c.data_type != "f")
            if is_input:
                kinds[c.coordinate] = "input"
                input_cells.append(c.coordinate)
                if in_table:
                    input_cols[header_cols[c.column]] += 1
            if in_table and c.value is not None:
                h = header_cols[c.column]
                if h not in samples:
                    samples[h] = _type_name(c.value)

    # KPI = a formula cell with a short text label directly above or to the left
    for f_row in rows:
        for c in f_row:
            in_table = h_idx is not None and c.row > h_idx + 1 and c.column in header_cols
            if len(kpis) >= 6 or in_table or not _formula_text(c.value):
                continue
            for dr, dc in ((-1, 0), (0, -1)):
                if c.row + dr < 1 or c.column + dc < 1:
                    continue
                label = ws.cell(c.row + dr, c.column + dc).value
                if isinstance(label, str) and 2 < len(label.strip()) <= 32 and not label.startswith("=") \
                        and label.strip() not in headers and mask(label) == label:
                    cached = values_ws[c.coordinate].value if values_ws is not None else None
                    kpis.append({"label": mask(label.strip()), "cell": c.coordinate,
                                 "value": _fmt(cached, c.number_format)})
                    break

    charts = [{"type": type(ch).__name__.replace("Chart", ""), "title": _chart_title(ch)}
              for ch in getattr(ws, "_charts", [])]
    for column in formula_cols:  # blank rows under a calculated column are not inputs
        input_cols.pop(column, None)
        for index, title in header_cols.items():
            if title != column:
                continue
            for coordinate, kind in list(kinds.items()):
                if kind == "input" and re.fullmatch(get_column_letter(index) + r"\d+", coordinate) \
                        and ws[coordinate].value is None:
                    del kinds[coordinate]
                    input_cells.remove(coordinate)
    role, purpose = _purpose(ws.title, headers or [k["label"] for k in kpis], formula_count, len(charts), len(input_cells))
    if role in ("instructions", "reference"):
        input_cells, input_cols = [], Counter()

    # local-only preview grid for rendering (never sent to the AI service)
    first = max(0, (h_idx or 0) - 3)
    used_cols = [c.column for row in rows[first:first + PREVIEW_ROWS] for c in row
                 if c.value is not None or (c.fill and c.fill.fill_type == "solid")]
    n_cols = min(max(used_cols, default=4), PREVIEW_COLS)
    grid, widths = [], []
    for i in range(1, n_cols + 1):
        dim = ws.column_dimensions.get(get_column_letter(i))
        widths.append(min(max((dim.width if dim and dim.width else 12), 6), 34))
    for row in rows[first:first + PREVIEW_ROWS]:
        out = []
        for c in list(row)[:n_cols]:
            f = _formula_text(c.value)
            value = c.value
            if f:
                value = values_ws[c.coordinate].value if values_ws is not None else None
            text = _fmt(value, c.number_format)
            head = header_cols.get(c.column, "")
            if text and head and h_idx is not None and c.row > h_idx + 1 and _PRIVATE_HEADER.search(head) \
                    and isinstance(value, str):
                text = "••••••"
            if f and not text:
                text = "ƒx auto"
            out.append({"text": text, "bold": bool(c.font and c.font.b),
                        "fill": _resolve_color(c.fill.fgColor, theme)
                        if c.fill and c.fill.fill_type == "solid" else None,
                        "color": _resolve_color(c.font.color, theme) if c.font else None,
                        "kind": kinds.get(c.coordinate, "")})
        grid.append(out)

    return {"name": ws.title, "role": role, "purpose": purpose, "hidden": ws.sheet_state != "visible",
            "headers": headers[:20], "sample_types": samples,
            "formula_count": formula_count, "formulas": formulas,
            "functions": [f for f, _ in functions.most_common(8)],
            "formula_columns": list(formula_cols)[:8], "input_columns": list(input_cols)[:10],
            "input_count": len(input_cells), "input_examples": input_cells[:8],
            "validations": validations[:10],
            "conditional_formats": [{"range": str(cf.sqref)[:60], "types": sorted({r.type for r in cf.rules})}
                                    for cf in ws.conditional_formatting][:10],
            "merged": [str(m) for m in list(ws.merged_cells.ranges)[:15]],
            "merged_count": len(ws.merged_cells.ranges),
            "charts": charts, "kpis": kpis, "preview": {"rows": grid, "widths": widths},
            "truncated": (ws.max_row or 0) > SCAN_ROWS or (ws.max_column or 0) > SCAN_COLS}


def analyze_workbook(data: bytes, filename: str) -> dict:
    """Read-only analysis of an .xlsx given as bytes. The original file is never written."""
    if not filename.lower().endswith(".xlsx"):
        raise StudioError("Please upload an .xlsx workbook.")
    if len(data) > MAX_XLSX_MB * 1024 * 1024:
        raise StudioError(f"The workbook is larger than {MAX_XLSX_MB} MB.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED_MB * 1024 * 1024:
                raise StudioError("The workbook expands to an unsafe size.")
        wb = load_workbook(io.BytesIO(data), data_only=False)
        values = load_workbook(io.BytesIO(data), data_only=True)
    except StudioError:
        raise
    except Exception as exc:
        raise StudioError("This file is not a readable .xlsx workbook (it may be corrupt or "
                          f"password-protected). Details: {type(exc).__name__}") from exc
    theme = _theme_colors(wb)
    fills, fonts = Counter(), Counter()
    sheets = []
    for ws in wb.worksheets[:MAX_SHEETS]:
        value_ws = values[ws.title] if ws.title in values.sheetnames else None
        sheets.append(_analyze_sheet(ws, value_ws, theme, fills, fonts))
    if not sheets:
        raise StudioError("The workbook has no worksheets.")
    counts = fills + Counter({k: max(1, v // 4) for k, v in fonts.items()})
    visible = [s for s in sheets if not s["hidden"]] or sheets
    notes = []
    if not fills:
        notes.append("No cell fill colours found; the palette comes from the theme or defaults.")
    if not any(s["formula_count"] for s in sheets):
        notes.append("No formulas found; formula features will not be mentioned.")
    if len(wb.worksheets) > MAX_SHEETS:
        notes.append(f"Only the first {MAX_SHEETS} worksheets were analysed.")
    if any(s["truncated"] for s in sheets):
        notes.append(f"Large sheets were scanned up to {SCAN_ROWS} rows x {SCAN_COLS} columns.")
    result = {"name": Path(filename).stem, "sheets": visible, "palette": build_palette(counts, theme),
              "colors_used": [c for c, _ in counts.most_common(10)], "theme_colors": theme[:10],
              "notes": notes}
    result["facts"] = feature_facts(result)
    return result


def dashboard_sheet(analysis: dict) -> dict:
    sheets = analysis["sheets"]
    for test in (lambda s: s["role"] == "dashboard", lambda s: s["charts"],
                 lambda s: s["role"] in ("tracker", "calculator")):
        found = next((s for s in sheets if test(s)), None)
        if found:
            return found
    return sheets[0]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def feature_facts(a: dict) -> list[dict]:
    """Marketing-safe feature statements, each derived from something found in the file."""
    s = a["sheets"]
    facts = [("sheets", _plural(len(s), "organised worksheet"))]
    dash = next((x for x in s if x["role"] == "dashboard"), None)
    if dash:
        facts.append(("dashboard", f"{dash['name']} sheet"[:34]))
    formulas = sum(x["formula_count"] for x in s)
    if formulas:
        facts.append(("formulas", "Built-in formulas"))
    lists = sum(v["type"] == "list" for x in s for v in x["validations"])
    if lists:
        facts.append(("dropdowns", "Dropdown selections"))
    charts = sum(len(x["charts"]) for x in s)
    if charts:
        facts.append(("charts", _plural(charts, "built-in chart")))
    if any(x["conditional_formats"] for x in s):
        facts.append(("conditional", "Conditional formatting"))
    if any(x["kpis"] for x in s):
        facts.append(("kpis", "Calculated summary figures"))
    for x in s:
        if x["role"] in ("tracker", "calculator"):
            facts.append((f"sheet:{x['name']}", f"{x['name']} sheet"[:34]))
    return [{"id": i, "label": label} for i, label in facts]


def ai_payload(a: dict) -> dict:
    """Structural metadata only: no cell values, only types, headers and list options."""
    keys = ("name", "role", "headers", "sample_types", "formula_count", "functions", "formula_columns",
            "input_columns", "input_count", "conditional_formats", "charts", "merged_count")
    sheets = []
    for s in a["sheets"]:
        item = {k: s[k] for k in keys}
        item["formula_examples"] = [f["formula"] for f in s["formulas"][:4]]
        item["dropdowns"] = [{"column": v["header"], "range": v["range"],
                              "options": [] if _PRIVATE_HEADER.search(v["header"]) else v["options"][:5]}
                             for v in s["validations"] if v["type"] == "list"]
        item["kpi_labels"] = [k["label"] for k in s["kpis"]]
        sheets.append(item)
    return {"workbook": mask(a["name"]), "palette": a["palette"], "sheets": sheets,
            "verified_features": a["facts"]}


# ---------------------------------------------------------------- images
def load_image(data: bytes, max_side: int = 2400) -> Image.Image:
    if not data:
        raise StudioError("The image file is empty.")
    if len(data) > MAX_IMAGE_MB * 1024 * 1024:
        raise StudioError(f"The image is larger than {MAX_IMAGE_MB} MB.")
    try:
        img = Image.open(io.BytesIO(data))
        if img.format not in ("PNG", "JPEG", "WEBP", "MPO"):
            raise StudioError("Use a PNG, JPG or WEBP image.")
        if img.width * img.height > MAX_PIXELS:
            raise StudioError("The image has too many pixels (limit 40 megapixels).")
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            flat = Image.new("RGB", img.size, "white")
            flat.paste(img, mask=img.getchannel("A"))
            img = flat
        img = img.convert("RGB")
    except StudioError:
        raise
    except Exception as exc:
        raise StudioError("This image could not be read. Please upload a valid PNG, JPG or WEBP.") from exc
    img.thumbnail((max_side, max_side), Image.LANCZOS)
    return img


def png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def reference_analysis(img: Image.Image) -> dict:
    """Local (non-AI) reading of a reference image: palette, brightness and rough layout."""
    small = img.copy()
    small.thumbnail((200, 200))
    q = small.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()
    ranked = sorted(q.getcolors(), reverse=True)
    colors = [rgb_to_hex(pal[i * 3:i * 3 + 3]) for _, i in ranked]
    background = colors[0]
    vivid = [c for c in colors[1:] if saturation(c) > 0.3] or colors[1:] or [DEFAULT_PALETTE["primary"]]
    edges = small.convert("L").filter(ImageFilter.FIND_EDGES)
    w, h = edges.size

    def busy(box):
        return ImageStat.Stat(edges.crop(box)).mean[0]
    left, right = busy((2, 2, w // 2, h - 2)), busy((w // 2, 2, w - 2, h - 2))
    if abs(left - right) < 0.18 * max(left, right, 1):
        layout = "stacked"
    else:
        layout = "split_left" if left < right else "split_right"  # side that holds the headline
    return {"colors": colors, "background": background, "primary": vivid[0],
            "accent": next((c for c in vivid[1:] if not similar(c, vivid[0])), vivid[-1]),
            "dark": luminance(background) < 0.25, "layout": layout}


# ---------------------------------------------------------------- text
_FONT_FILES = {
    "modern": (["Poppins-Bold.ttf", "Inter-Bold.otf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "arialbd.ttf"],
               ["Poppins-Regular.ttf", "Inter-Regular.otf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "arial.ttf"]),
    "sans": (["DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf"],
             ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "arial.ttf", "Arial.ttf"]),
    "serif": (["DejaVuSerif-Bold.ttf", "LiberationSerif-Bold.ttf", "georgiab.ttf", "Georgia Bold.ttf"],
              ["DejaVuSerif.ttf", "LiberationSerif-Regular.ttf", "georgia.ttf", "Georgia.ttf"]),
}


@lru_cache(maxsize=1)
def _font_index() -> dict:
    index = {}
    for root in ("/usr/share/fonts", "/usr/local/share/fonts", "C:/Windows/Fonts",
                 "/System/Library/Fonts", "/Library/Fonts"):
        if Path(root).is_dir():
            for p in Path(root).rglob("*"):
                if p.suffix.lower() in (".ttf", ".otf"):
                    index.setdefault(p.name.lower(), str(p))
    return index


@lru_cache(maxsize=256)
def font(size: int, bold: bool = False, family: str = "modern"):
    names = _FONT_FILES.get(family, _FONT_FILES["modern"])[0 if bold else 1]
    for name in names:
        path = _font_index().get(name.lower())
        if path:
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def wrap(draw: ImageDraw.ImageDraw, text: str, fnt, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=fnt) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    return lines + ([line] if line else [])


def ellipsize(draw, text: str, fnt, width: float) -> str:
    if draw.textlength(text, font=fnt) <= width:
        return text
    while text and draw.textlength(text + "…", font=fnt) > width:
        text = text[:-1]
    return text + "…" if text else ""


def fit_text(draw, text: str, box_w: int, box_h: int, size: int, bold=False, family="modern",
             max_lines: int = 3, min_size: int = 18):
    """Largest font (<= size) at which text fits the box; truncates only at min_size."""
    while True:
        f = font(size, bold, family)
        lines = wrap(draw, text, f, box_w)
        lh = int(size * 1.2)
        if len(lines) <= max_lines and lh * len(lines) <= box_h \
                and all(draw.textlength(x, font=f) <= box_w for x in lines):
            return f, lines, lh
        if size <= min_size:
            keep = max(1, min(max_lines, box_h // lh))
            if len(lines) > keep:
                lines = lines[:keep - 1] + [" ".join(lines[keep - 1:])]
            return f, [ellipsize(draw, x, f, box_w) for x in lines], lh
        size = max(min_size, int(size * 0.93))
