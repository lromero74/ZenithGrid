"""
Canonical AI model IDs (single source of truth).

Both AI call sites (app.services.ai_service.get_ai_analysis and
app.services.reports.report_ai_service._call_ai) and the AI drift monitor
read from here, so a model bump never needs a second edit.

This module deliberately imports nothing from the app: it must stay a leaf
so neither call site nor the monitor gains an import-graph edge through it.
"""

# Model IDs used by get_ai_analysis().
AI_ANALYSIS_MODEL_IDS = {
    "anthropic": "claude-sonnet-4-5-20250929",
    "openai": "gpt-4-turbo-preview",
    "gemini": "gemini-2.0-flash",
    "grok": "grok-3",
    "groq": "openai/gpt-oss-120b",
}

# Model IDs used by report _call_ai().
REPORT_MODEL_IDS = {
    "claude": "claude-sonnet-4-5-20250929",
    "openai": "gpt-4o-mini",
    "gemini": "gemini-2.0-flash",
    "grok": "grok-3",
    "groq": "openai/gpt-oss-120b",
}
