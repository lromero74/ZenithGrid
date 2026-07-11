"""
PDF Generator — PDF report generation with fpdf2.

Part of the report_generator_service package.
"""

import logging
from typing import Dict, Optional

from app.services.brand_service import get_brand
from app.services.reports.report_generator_service.chart_pdf_renderer import _hex_to_rgb
from app.services.reports.report_generator_service.pdf_sections_capital import (
    _build_pdf_ai_section,
    _build_pdf_capital_movement,
    _build_pdf_comparison,
)
from app.services.reports.report_generator_service.pdf_sections_summary import (
    _build_pdf_footer,
    _build_pdf_goals_section,
    _build_pdf_header,
    _build_pdf_metadata,
    _build_pdf_metrics_table,
)

logger = logging.getLogger(__name__)


def generate_pdf(
    html_content: str,
    report_data: Optional[Dict] = None,
    schedule_name: Optional[str] = None,
    account_name: Optional[str] = None,
) -> Optional[bytes]:
    """
    Generate a PDF report using fpdf2.

    Supports tiered AI summaries passed via report_data["_ai_summary"]
    (dict with beginner/comfortable/experienced keys, or plain string).

    Returns PDF bytes, or None on failure.
    """
    if not report_data:
        logger.warning("No report_data provided for PDF generation")
        return None

    try:
        from io import BytesIO

        from fpdf import FPDF

        b = get_brand()
        # Parse brand color hex to RGB for fpdf
        brand_hex = b["colors"]["primary"]
        brand_rgb = _hex_to_rgb(brand_hex)

        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.add_page()

        _build_pdf_header(pdf, b, brand_rgb)
        _build_pdf_metadata(pdf, schedule_name, account_name)
        _build_pdf_metrics_table(pdf, report_data)
        _build_pdf_goals_section(pdf, report_data, brand_rgb)
        _build_pdf_capital_movement(pdf, report_data)
        _build_pdf_comparison(pdf, report_data)
        _build_pdf_ai_section(pdf, report_data, brand_rgb)
        _build_pdf_footer(pdf, b)

        buffer = BytesIO()
        pdf.output(buffer)
        return buffer.getvalue()

    except ImportError:
        logger.warning("fpdf2 not installed, skipping PDF generation")
        return None
    except Exception as e:
        logger.error(f"PDF generation failed: {e}", exc_info=True)
        return None
