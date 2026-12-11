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
    "gemini": "gemini-3.8-flash",
    "grok": "grok-3",
    "groq": "openai/gpt-oss-120b",
}

# Model IDs used by report _call_ai(). Groq runs the instruction-following
# Qwen here, not the reasoning model: gpt-oss-120b freelanced raw figures
# instead of copying [TOKEN]s in 9 straight validated rolls, while
# qwen/qwen3.8-27b complied on probe. Analysis keeps the stronger model.
REPORT_MODEL_IDS = {
    "claude": "claude-sonnet-4-5-20250929",
    "openai": "gpt-4o-mini",
    "gemini": "gemini-3.8-flash",
    "grok": "grok-3",
    "groq": "qwen/qwen3.8-27b",
}
