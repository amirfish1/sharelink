"""Link-preview cards (1200x630 PNG) for WhatsApp, iMessage, Slack, etc.

Rendered at publish time by the CLI with Pillow when it is installed; the
server stays stdlib-only and just serves the PNG like any shared image.
"""
from __future__ import annotations

from pathlib import Path

W, H = 1200, 630
BG, FG, MUTED, ACCENT = (246, 243, 239), (43, 38, 34), (122, 113, 106), (198, 120, 74)
_FONT_DIRS = ("/usr/share/fonts/truetype/noto", "/usr/share/fonts/truetype/dejavu",
              "/usr/share/fonts/dejavu-sans-fonts", "/usr/share/fonts/dejavu",
              "/System/Library/Fonts/Supplemental", "/Library/Fonts")
_BOLD = ("NotoSans-Bold.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf")
_REGULAR = ("NotoSans-Regular.ttf", "DejaVuSans.ttf", "Arial.ttf")


def _font(names, size):
    from PIL import ImageFont

    for d in _FONT_DIRS:
        for n in names:
            p = Path(d) / n
            if p.exists():
                return ImageFont.truetype(str(p), size)
    return ImageFont.load_default(size)


def _wrap(draw, text, font, width, max_lines):
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=font) <= width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        cur = w
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    consumed = " ".join(lines)
    if len(consumed) < len(" ".join(words)) and lines:
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


def render_card(out: Path, *, title: str, subtitle: str, kind: str = "", host: str = "") -> Path:
    """Write a preview card PNG. Raises ImportError when Pillow is missing."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 18, H], fill=ACCENT)
    x, maxw = 90, W - 180
    size = 76
    while True:
        f_title = _font(_BOLD, size)
        lines = _wrap(d, title, f_title, maxw, 3)
        if size <= 54 or (len(lines) <= 2):
            break
        size -= 6
    line_h = int(size * 1.18)
    f_kind, f_sub, f_host = _font(_BOLD, 28), _font(_REGULAR, 34), _font(_REGULAR, 30)
    block = (44 if kind else 0) + len(lines) * line_h + 30 + 40
    y = max(80, (H - 70 - block) // 2)
    if kind:
        d.text((x, y), kind.upper(), font=f_kind, fill=ACCENT)
        y += 44
    for ln in lines:
        d.text((x, y), ln, font=f_title, fill=FG)
        y += line_h
    y += 30
    d.text((x, y), subtitle, font=f_sub, fill=MUTED)
    d.line([x, H - 92, W - 90, H - 92], fill=(228, 221, 213), width=2)
    d.text((x, H - 72), host, font=f_host, fill=MUTED)
    out = Path(out)
    img.save(out, "PNG", optimize=True)
    return out


def kind_label(content_type: str, html_bytes: bytes | None = None) -> str:
    if content_type.startswith("text/html"):
        if html_bytes and (b"<audio" in html_bytes or b"data:audio" in html_bytes):
            return "Audio page"
        return "Page"
    if content_type == "application/pdf":
        return "PDF"
    if content_type.startswith("image/"):
        return "Image"
    if content_type.startswith("audio/"):
        return "Audio"
    if content_type.startswith("video/"):
        return "Video"
    return "File"


def private_defaults(slug: str) -> tuple[str, str, str]:
    """Select only fixed copy from words already visible in the link."""
    words = set(slug.split("-"))
    if words & {"film", "video"} and not words & {"walkthrough", "tour"}:
        return "Video preview", "Open the page to watch.", "play"
    if words & {"walkthrough", "demo", "tour"}:
        if "website" in words:
            return "Website walkthrough", "Explore the site step by step.", "play"
        return "Guided tour", "Open the walkthrough and follow along.", "play"
    if words & {"voice", "voices", "audio", "recording", "podcast"}:
        return "Audio preview", "Open the page to listen.", "audio"
    if words & {"designs", "design", "website", "mockup", "prototype"}:
        return "Design preview", "Explore the design in detail.", "design"
    if words & {"proposal", "plan", "roadmap"}:
        return "Project proposal", "Review the proposed approach.", "document"
    if words & {"report", "recap", "summary", "review", "brief", "status"}:
        return "Project brief", "Read the full overview.", "document"
    return "Shared with you", "View the full page with your private link.", "document"


def render_private_card(out: Path, title: str, kind: str, host: str = "") -> Path:
    """Draw a cover without reading the artifact or recipient metadata."""
    from PIL import Image, ImageDraw

    ink, paper, gold = "#12374c", "#fff9eb", "#f2c581"
    img = Image.new("RGB", (W, H), ink)
    d = ImageDraw.Draw(img)
    d.text((68, 70), "P R I V A T E   /   P R E V I E W", font=_font(_BOLD, 22), fill=gold)
    title = title[:180]
    for size in range(86, 41, -4):
        font = _font(_BOLD, size)
        lines = _wrap(d, title, font, 620, 3)
        if all(d.textlength(line, font=font) <= 620 for line in lines) and "…" not in lines[-1]:
            break
    step = int(size * 1.24)
    for i, line in enumerate(lines):
        while d.textlength(line, font=font) > 620:
            line = line[:-2] + "…"
        d.text((64, 312 + (i - (len(lines) - 1) / 2) * step), line,
               font=font, fill=paper, anchor="lm")
    d.line((68, 495, 610, 495), fill="#52818a", width=2)
    d.text((68, 516), host, font=_font(_REGULAR, 30), fill=paper)
    for radius in (335, 293, 251):
        d.ellipse((974-radius, 315-radius, 974+radius, 315+radius), outline="#326070", width=2)
    d.ellipse((769, 110, 1179, 520), fill="#235967")
    if kind == "play":
        d.ellipse((850, 191, 1098, 439), fill=gold)
        d.polygon([(943, 252), (943, 378), (1042, 315)], fill=ink)
    elif kind == "audio":
        for i, h in enumerate((26, 50, 94, 62, 116, 76, 32, 58, 24)):
            x = 838 + i * 34
            d.rounded_rectangle((x-10, 315-h, x+10, 315+h), 10, fill=gold)
    elif kind == "design":
        d.rounded_rectangle((812, 205, 1136, 425), 16, fill=paper)
        for x in (838, 856, 874):
            d.ellipse((x-5, 221, x+5, 231), fill=ink)
        d.rectangle((831, 248, 1117, 405), fill=gold)
        d.ellipse((1024, 263, 1084, 323), fill=paper)
        d.polygon([(831, 383), (935, 286), (1060, 405), (831, 405)], fill="#478a81")
        d.polygon([(948, 405), (1048, 336), (1117, 382), (1117, 405)], fill=ink)
    else:
        d.rounded_rectangle((884, 197, 1106, 469), 16, fill=gold)
        d.rounded_rectangle((842, 161, 1064, 433), 16, fill=paper)
        d.rectangle((875, 203, 950, 224), fill="#ce794b")
        for y, width in zip((265, 303, 341, 379), (154, 154, 154, 97)):
            d.line((875, y, 875+width, y), fill=ink, width=9)
    img.save(out, "PNG", optimize=True)
    return out
