"""Brief -> structured criteria extraction (essential / important / nice-to-have)."""
from .ollama_client import chat_json

SYSTEM = """You are an expert executive-search brief analyst. You convert a recruiter's natural-language request into a precise, judgeable set of selection criteria. Answer ONLY with a single valid JSON object, no commentary."""

USER = """A recruiter needs to find the best interim manager for a client. The brief is written in plain words:

BRIEF:
{brief}

Convert the brief into structured selection criteria. The brief may be in any language; write labels and descriptions in the language of the brief.

Return JSON with:
- "brief_language": language of the brief (e.g. "english", "italian", "french")
- "essential": array of MUST-HAVE requirements (max 8) - missing one disqualifies a candidate
- "important": array of strongly desired requirements (max 8)
- "nice_to_have": array of minor pluses (max 8)

Each criterion object: {{"id": "E1"/"I1"/"N1" (sequential), "label": short label (max 6 words), "description": precise, judgeable definition including any numeric thresholds mentioned in the brief, e.g. "10+ years as CEO/CFO/senior manager", "speaks at least intermediate French", "worked in at least 3 different fashion companies", "min_value": the minimum required level/amount for a quantifiable skill as a short string (e.g. "B2", "10 years", "3 companies") or null, "max_value": the maximum desired level/amount (e.g. "C2", "5 years") or null}}.

Rules:
- "min_value"/"max_value" are only for quantifiable skills with an explicit numeric or level threshold in the brief: min_value when a minimum is stated (e.g. "at least B2 English", "10+ years"), max_value when a maximum is stated (e.g. "max 5 years", "no more than C1"). Set to null otherwise. Never invent thresholds.
- Only extract criteria the brief implies - do not invent requirements.
- If the brief is vague, infer the most reasonable criteria.
- Keep 'essential' genuinely make-or-break; do not inflate it.
- If the brief names specific examples of what the client wants, fold them into the criteria.
"""


def extract_criteria(brief, model):
    brief = (brief or "").strip()
    if not brief:
        raise ValueError("The brief is empty")
    data = chat_json(SYSTEM, USER.format(brief=brief), model)
    essential = data.get("essential") or []
    important = data.get("important") or []
    nice = data.get("nice_to_have") or []
    if not essential and not important and not nice:
        raise ValueError("No criteria could be extracted from the brief")
    return {
        "brief_language": data.get("brief_language", "english"),
        "essential": essential,
        "important": important,
        "nice_to_have": nice,
    }
