"""
Render a portfolio value line chart as a PNG image using Pillow.
Returns a BytesIO buffer ready for Telegram sendPhoto.

No matplotlib dependency — pure Pillow.
"""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

# ── Colour palette ─────────────────────────────────────────────
BG         = (14, 20, 30)       # very dark navy background
PANEL      = (20, 30, 44)       # plot area background (slightly lighter)
GRID       = (32, 48, 68)       # subtle grid lines
AXIS_FG    = (95, 120, 150)     # axis labels
TITLE_FG   = (210, 225, 240)    # title text
VALUE_FG   = (235, 245, 255)    # large current-value text

UP_LINE    = (46, 204, 113)     # green — portfolio is up
DOWN_LINE  = (231, 76, 60)      # red   — portfolio is down
UP_FILL    = (23, 75, 52)       # dark green area under line
DOWN_FILL  = (85, 32, 32)       # dark red   area under line
UP_TEXT    = (46, 204, 113)     # green badge text
DOWN_TEXT  = (231, 76, 60)      # red   badge text

DOT_OUTER  = (255, 255, 255)    # dot ring colour
DOT_INNER  = None               # filled with line colour

# ── Canvas constants ───────────────────────────────────────────
W, H         = 760, 370
ML, MR, MT, MB = 85, 28, 68, 52   # margins (left, right, top, bottom)
PW           = W - ML - MR         # plot width
PH           = H - MT - MB         # plot height


def _load_fonts() -> tuple:
    """Return (font_title, font_header, font_small). Falls back to Pillow default."""
    combos = [
        ("arialbd.ttf",  18, "arialbd.ttf",  14, "arial.ttf",  11),
        ("DejaVuSans-Bold.ttf", 18, "DejaVuSans-Bold.ttf", 14, "DejaVuSans.ttf", 11),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 18,
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 14,
         "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 11),
    ]
    for t_path, t_sz, h_path, h_sz, s_path, s_sz in combos:
        try:
            return (
                ImageFont.truetype(t_path, t_sz),
                ImageFont.truetype(h_path, h_sz),
                ImageFont.truetype(s_path, s_sz),
            )
        except Exception:
            continue
    d = ImageFont.load_default()
    return d, d, d


def _text_w(draw: ImageDraw.ImageDraw, text: str, font) -> int:
    """Return pixel width of text."""
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0]


def create_portfolio_chart(
    labels: list[str],
    values: list[float],
    title: str = "Portfolio Value",
    note: str = "",
) -> BytesIO:
    """
    Draw a line chart of portfolio value over time.

    Args:
        labels: X-axis labels, one per data point (e.g. ["Mar 17", "Mar 18", "Now"]).
        values: Portfolio USD values matching labels.
        title:  Text shown in the top-left header area.
        note:   Small subtitle text shown at the bottom of the chart (optional).

    Returns:
        BytesIO at position 0, ready for upload.
    """
    if not values:
        raise ValueError("create_portfolio_chart: values list is empty")

    font_title, font_header, font_small = _load_fonts()

    # ── Scale ──────────────────────────────────────────────────
    v_min = min(values)
    v_max = max(values)
    v_range = v_max - v_min
    if v_range < 0.01:          # all-flat guard
        v_range = max(v_max * 0.02, 0.01)
    v_min -= v_range * 0.10
    v_max += v_range * 0.10

    # ── Trend direction ────────────────────────────────────────
    up = values[-1] >= values[0]
    line_color = UP_LINE if up else DOWN_LINE
    fill_color = UP_FILL if up else DOWN_FILL
    badge_color = UP_TEXT if up else DOWN_TEXT

    # ── Canvas ────────────────────────────────────────────────
    img  = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    # Plot panel background
    draw.rectangle([ML - 5, MT - 5, W - MR + 5, H - MB + 5], fill=PANEL)

    # ── Grid (horizontal lines) ────────────────────────────────
    n_grids = 4
    for i in range(n_grids + 1):
        gy = MT + round(i * PH / n_grids)
        draw.line([(ML, gy), (W - MR, gy)], fill=GRID, width=1)

        v_at  = v_max - (v_max - v_min) * i / n_grids
        label = f"${v_at:,.2f}" if v_at < 10_000 else f"${v_at:,.0f}"
        tw    = _text_w(draw, label, font_small)
        draw.text((ML - 8 - tw, gy - 6), label, fill=AXIS_FG, font=font_small)

    # ── Map data points to pixel coordinates ───────────────────
    n = len(values)
    def to_px(i: int, v: float) -> tuple[int, int]:
        if n == 1:
            x = ML + PW // 2
        else:
            x = ML + round(PW * i / (n - 1))
        y = MT + round(PH * (v_max - v) / (v_max - v_min))
        y = max(MT, min(y, MT + PH))   # clamp inside plot area
        return x, y

    pts = [to_px(i, v) for i, v in enumerate(values)]

    # ── Area fill (polygon under the line) ────────────────────
    poly = list(pts) + [(pts[-1][0], H - MB), (pts[0][0], H - MB)]
    draw.polygon(poly, fill=fill_color)

    # ── Vertical dashed lines at each data point ───────────────
    for x, _ in pts:
        for y in range(MT, H - MB, 6):
            draw.line([(x, y), (x, y + 2)], fill=GRID, width=1)

    # ── Line ──────────────────────────────────────────────────
    for i in range(len(pts) - 1):
        draw.line([pts[i], pts[i + 1]], fill=line_color, width=3)

    # ── Dots ──────────────────────────────────────────────────
    for x, y in pts:
        r = 5
        draw.ellipse([x - r, y - r, x + r, y + r], fill=line_color)
        draw.ellipse([x - 2, y - 2, x + 2, y + 2], fill=DOT_OUTER)

    # ── X-axis labels ─────────────────────────────────────────
    for lbl, (x, _) in zip(labels, pts):
        tw = _text_w(draw, lbl, font_small)
        draw.text((x - tw // 2, H - MB + 8), lbl, fill=AXIS_FG, font=font_small)

    # ── Value labels above each dot ───────────────────────────
    # Only show for the first and last point to keep it clean
    for idx in (0, len(pts) - 1):
        x, y = pts[idx]
        lbl  = f"${values[idx]:,.2f}"
        tw   = _text_w(draw, lbl, font_small)
        draw.text((x - tw // 2, y - 18), lbl, fill=VALUE_FG, font=font_small)

    # ── Title (top-left) ──────────────────────────────────────
    draw.text((ML, 10), title, fill=TITLE_FG, font=font_title)

    # ── Current value (below title) ───────────────────────────
    cur_lbl = f"${values[-1]:,.2f}"
    draw.text((ML, 32), cur_lbl, fill=VALUE_FG, font=font_header)

    # ── Change badge (top-right) ──────────────────────────────
    if len(values) >= 2:
        change_usd = values[-1] - values[0]
        change_pct = change_usd / values[0] * 100 if values[0] else 0
        sign       = "+" if change_usd >= 0 else ""
        badge_txt  = f"{sign}{change_pct:.1f}%  {sign}${change_usd:+.2f}"
        tw         = _text_w(draw, badge_txt, font_header)
        draw.text((W - MR - tw, 10), badge_txt, fill=badge_color, font=font_header)

    # ── Bottom note ───────────────────────────────────────────
    if note:
        tn = _text_w(draw, note, font_small)
        draw.text(((W - tn) // 2, H - 14), note, fill=AXIS_FG, font=font_small)

    buf = BytesIO()
    img.save(buf, format="PNG", dpi=(150, 150))
    buf.seek(0)
    return buf
