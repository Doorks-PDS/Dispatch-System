from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

try:
    from openai import OpenAI  # type: ignore
except Exception:
    OpenAI = None  # type: ignore

from app.services.forms_library import list_forms
from app.services.calendar_store import CalendarStore

MOSES_MODEL = os.getenv("MOSES_MODEL", os.getenv("ATLAS_MODEL", "gpt-4o-mini"))
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")

EXCLUDES_LINE = "****EXCLUDES: HIDDEN CONDITIONS OR SPECIAL SCHEDULING ARRANGEMENTS****"
DEFAULT_LEAD = "Please allow 1–3 weeks for scheduling and delivery."


def _client():
    if not OpenAI or not OPENAI_API_KEY:
        return None
    return OpenAI(api_key=OPENAI_API_KEY)


def _project_root() -> str:
    return os.getenv("DOORKS_PROJECT_ROOT", ".")


def _calendar() -> CalendarStore:
    return CalendarStore(project_root=_project_root())


def _is_forms(q: str) -> bool:
    t = (q or "").strip().lower()
    return t in {"forms", "show forms", "form", "takeoff", "takeoffs"}


def _mode(q: str) -> str:
    t = (q or "").strip().lower()
    if t.startswith("proposal"):
        return "proposal"
    if t.startswith("invoice"):
        return "invoice"
    return "chat"


def _strip_prefix(q: str) -> str:
    s = (q or "").strip()
    low = s.lower()
    for p in ["proposal", "proposal -", "proposal:", "invoice", "invoice -", "invoice:"]:
        if low.startswith(p):
            if ":" in s[:20]:
                return s.split(":", 1)[1].strip()
            if "-" in s[:20]:
                return s.split("-", 1)[1].strip()
            return s[len(p):].strip(" :-")
    return s


def _search_jobs_text(q: str) -> Optional[str]:
    jobs = _calendar().query_jobs(q=q, limit=10)
    if not jobs:
        return None
    lines = ["Matched jobs:"]
    for j in jobs:
        lines.append(
            f"- {j.get('job_number','')} | {j.get('status','')} | {j.get('customer','')} | {j.get('address','')} | {j.get('date_display') or j.get('date') or ''}"
        )
    return "\n".join(lines)


def moses_generate(q: str, attachments: Optional[List[Dict[str, Any]]] = None, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    attachments = attachments or []
    context = context or {}
    client = _client()

    if _is_forms(q):
        forms = list_forms(_project_root())
        msg = "Forms (download):\n" + "\n".join([f"- {f['title']}: {f['download_url']}" for f in forms])
        return {"mode": "forms", "text": msg}

    mode = _mode(q)
    notes = _strip_prefix(q)

    if mode == "chat":
        found = _search_jobs_text(q)
        if found:
            return {"mode": "chat", "text": found}
        if not client:
            return {"mode": "chat", "text": "Moses is not configured. Set OPENAI_API_KEY and restart."}
        system = (
            "You are Moses, the office assistant for a commercial door company.\n"
            "Behave like an office manager/search analyst, not a generic chatbot.\n"
            "Prefer concise, factual answers grounded in the provided company context.\n"
            "When context includes jobs, estimates, invoices, CRM, timecards, or time off, use that first.\n"
            "Do not invent job numbers, estimate numbers, invoice numbers, parts, vendors, or contacts.\n"
            "If context is thin, answer briefly and say what was not found.\n"
        )
        user = {"q": q, "attachments": attachments[:6], "context": context}
        resp = client.chat.completions.create(
            model=MOSES_MODEL,
            temperature=0.2,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
            ],
        )
        return {"mode": "chat", "text": (resp.choices[0].message.content or "").strip()}

    from app.routers.documents import generate_description_from_data, _ai_document_description
    kind = "estimate" if mode == "proposal" else "invoice"
    source = {"tech_notes": notes}
    if kind == "estimate" and not generate_description_from_data({"completion_forms":[source]}):
        source = {"recommendations":notes} if re.match(r"^(?:furnish|install|replace|repair|provide|adjust|inspect)\b", notes, re.I) else source
    data = {"doc_type":kind, "completion_forms":[source], "status":context.get("status","")}
    text = generate_description_from_data(data)
    if client:
        try:
            text = _ai_document_description(data) or text
        except Exception:
            pass
    if not text:
        text = "Enter the proposed work." if kind == "estimate" else "Enter the completed work."
    return {"mode": mode, "text": text}
