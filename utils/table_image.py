"""
Render a clean table as a PNG image using Pillow.
Returns a BytesIO buffer ready for Telegram sendPhoto.
"""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

# ── Colour palette ────────────────────────────────────────────────
HEADER_BG  = (30, 45, 61)
HEADER_FG  = (255, 255, 255)
ROW_ALT    = (240, 244, 248)
ROW_NORMAL = (255, 255, 255)
GRID       = (180, 190, 200)
TEXT_FG    = (30, 30, 30)
TITLE_FG   = (30, 45, 61)

PAD      = 12
ROW_H    = 32
HEADER_H = 38
TITLE_H  = 44
MARGIN   = 20


def _load_fonts() -> tuple:
    """Try system fonts; fall back to Pillow default."""
    for body, bold in [
        ("arial.ttf", "arialbd.ttf"),
        ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]:
        try:
            return (
                ImageFont.truetype(body, 14),
                ImageFont.truetype(bold, 14),
                ImageFont.truetype(bold, 16),
            )
        except Exception:
            continue
    default = ImageFont.load_default()
    return default, default, default


def create_table_image(
    title: str,
    headers: list[str],
    rows: list[list[str]],
) -> BytesIO:
    """
    Draw a styled table PNG and return a BytesIO buffer.

    Args:
        title:   Text shown above the table header row.
        headers: Column header labels.
        rows:    List of rows; each row is a list of cell strings.

    Returns:
        BytesIO at position 0, ready for upload.
    """
    font_body, font_header, font_title = _load_fonts()

    # ── Column widths: max of header vs all cell content ─────────
    col_widths: list[int] = []
    for i, h in enumerate(headers):
        w = max(len(str(h)) * 9 + PAD * 2, 90)
        for row in rows:
            if i < len(row):
                w = max(w, len(str(row[i])) * 9 + PAD * 2)
        col_widths.append(w)

    total_w = sum(col_widths) + MARGIN * 2
    total_h = TITLE_H + HEADER_H + ROW_H * len(rows) + MARGIN

    img  = Image.new("RGB", (total_w, total_h), "white")
    draw = ImageDraw.Draw(img)

    # ── Title ─────────────────────────────────────────────────────
    draw.text((MARGIN, 10), title, fill=TITLE_FG, font=font_title)

    # ── Header row ────────────────────────────────────────────────
    hdr_y = TITLE_H
    draw.rectangle([MARGIN, hdr_y, total_w - MARGIN, hdr_y + HEADER_H], fill=HEADER_BG)
    x = MARGIN
    for i, h in enumerate(headers):
        draw.text((x + PAD, hdr_y + 10), str(h), fill=HEADER_FG, font=font_header)
        x += col_widths[i]

    # ── Data rows ─────────────────────────────────────────────────
    for r_idx, row in enumerate(rows):
        y = TITLE_H + HEADER_H + r_idx * ROW_H
        fill = ROW_ALT if r_idx % 2 == 0 else ROW_NORMAL
        draw.rectangle([MARGIN, y, total_w - MARGIN, y + ROW_H], fill=fill)
        x = MARGIN
        for i, cell in enumerate(row):
            draw.text((x + PAD, y + 8), str(cell), fill=TEXT_FG, font=font_body)
            x += col_widths[i] if i < len(col_widths) else 90

    # ── Grid lines ────────────────────────────────────────────────
    # Vertical separators between columns
    x = MARGIN
    for w in col_widths[:-1]:
        x += w
        draw.line([(x, hdr_y), (x, total_h - 10)], fill=GRID, width=1)

    # Horizontal row separators
    for r_idx in range(len(rows) + 2):
        y = TITLE_H + HEADER_H + r_idx * ROW_H
        draw.line([(MARGIN, y), (total_w - MARGIN, y)], fill=GRID, width=1)

    # Outer border
    draw.rectangle(
        [MARGIN, TITLE_H, total_w - MARGIN, TITLE_H + HEADER_H + ROW_H * len(rows)],
        outline=GRID, width=1,
    )

    buf = BytesIO()
    img.save(buf, format="PNG", dpi=(150, 150))
    buf.seek(0)
    return buf
