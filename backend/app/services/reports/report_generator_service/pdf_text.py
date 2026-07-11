"""
PDF text primitives — sanitization, truncation, markdown/tier rendering for fpdf2.
"""

import re as _re
from app.services.reports.report_generator_service.html_builder import _TIER_LABELS


# Regex to strip emoji characters (Helvetica lacks emoji glyphs)
_EMOJI_RE = _re.compile(
    "["
    "\U0001F300-\U0001F9FF"  # Misc Symbols, Emoticons, Supplemental Symbols
    "\U00002702-\U000027B0"  # Dingbats
    "\U0000FE00-\U0000FE0F"  # Variation Selectors
    "\U0000200D"             # Zero Width Joiner
    "\U000024C2-\U0001F251"  # Enclosed chars
    "]+",
)


def _sanitize_for_pdf(text: str) -> str:
    """Replace Unicode characters unsupported by Helvetica (Latin-1) with ASCII equivalents."""
    # Strip emoji first (they render in HTML but Helvetica lacks the glyphs)
    text = _EMOJI_RE.sub("", text)
    replacements = {
        "\u2013": "-",    # en-dash
        "\u2014": "--",   # em-dash
        "\u2018": "'",    # left single quote
        "\u2019": "'",    # right single quote
        "\u201c": '"',    # left double quote
        "\u201d": '"',    # right double quote
        "\u2026": "...",  # ellipsis
        "\u2022": "*",    # bullet
        "\u00a0": " ",    # non-breaking space
        "\u2032": "'",    # prime
        "\u2033": '"',    # double prime
        "\u2212": "-",    # minus sign
        "\u00b7": "*",    # middle dot
    }
    for char, replacement in replacements.items():
        text = text.replace(char, replacement)
    # Fallback: replace any remaining non-Latin-1 chars
    return text.encode("latin-1", errors="replace").decode("latin-1")


def _truncate_to_width(pdf, text: str, max_width: float) -> str:
    """Truncate text with '...' suffix if it exceeds the given cell width (mm)."""
    if pdf.get_string_width(text) <= max_width:
        return text
    ellipsis = "..."
    ew = pdf.get_string_width(ellipsis)
    for i in range(len(text), 0, -1):
        if pdf.get_string_width(text[:i]) + ew <= max_width:
            return text[:i] + ellipsis
    return ellipsis


def _render_pdf_markdown(pdf, text: str, br: int, bg: int, bb: int):
    """Render markdown-formatted text into PDF with styled headers and bullets.

    Parses markdown line by line:
    - ### Header → bold, brand color, larger size
    - **bold** → handled by fpdf2's markdown=True
    - - bullet → rendered as indented bullet item
    - Regular text → multi_cell with markdown=True
    """
    sanitized = _sanitize_for_pdf(text)
    lines = sanitized.split("\n")
    buf = []  # accumulate regular paragraph lines

    def flush_buf():
        if buf:
            paragraph = " ".join(buf)
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(60, 60, 60)
            pdf.set_x(pdf.l_margin)  # Reset x after bullet indents
            pdf.multi_cell(0, 6, paragraph, markdown=True)
            buf.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush_buf()
            continue

        if stripped.startswith("### "):
            flush_buf()
            header_text = stripped[4:]
            pdf.ln(3)
            pdf.set_font("Helvetica", "B", 11)
            pdf.set_text_color(br, bg, bb)
            pdf.cell(0, 7, header_text, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)
        elif stripped.startswith("- "):
            flush_buf()
            bullet_text = stripped[2:]
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(60, 60, 60)
            indent = pdf.l_margin + 5
            pdf.set_x(indent)
            avail_w = pdf.w - pdf.r_margin - indent
            pdf.multi_cell(avail_w, 6, "- " + bullet_text, markdown=True)
        else:
            buf.append(stripped)

    flush_buf()


def _render_pdf_tiers(pdf, tiered: dict, br: int, bg: int, bb: int):
    """Render all three AI tiers into the PDF."""
    tier_order = ["simple", "detailed"]

    for tier in tier_order:
        text = tiered.get(tier)
        if not text:
            continue

        label = _TIER_LABELS.get(tier, tier.capitalize())

        pdf.ln(6)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(br, bg, bb)
        pdf.cell(0, 8, label, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        _render_pdf_markdown(pdf, text, br, bg, bb)
