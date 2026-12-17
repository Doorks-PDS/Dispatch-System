"""Choose short, attributable passages from a saved dispatch and its field notes."""
import json
import os
import re
from pathlib import PurePath
from urllib.parse import quote

import httpx


def field_forms(job):
    forms = [f for f in job.get("completion_forms") or [] if isinstance(f, dict)]
    forms.extend(dict(f, form_kind="recommendation") for f in job.get("recommendation_forms") or [] if isinstance(f, dict))
    return sorted(forms, key=lambda f: str(f.get("date") or f.get("form_date") or f.get("created_at") or ""), reverse=True)


def passages(job):
    groups = {}
    def add(label, value):
        if isinstance(value, str):
            values = groups.setdefault(label, [])
            for sentence in re.split(r"(?<=[.!?])\s+|[\r\n]+", value.strip()):
                sentence = " ".join(sentence.split())
                if sentence and sentence not in values and len(values) < 12:
                    values.append(sentence if len(sentence) <= 350 else sentence[:347].rsplit(" ", 1)[0] + "…")
    add("Requested work", job.get("description") or job.get("job_notes"))
    for form in field_forms(job):
        recommendation = form.get("form_kind") == "recommendation" or (not form.get("form_kind") and job.get("kind") == "sales_lead")
        add("Recommendation" if recommendation else "Field notes", form.get("tech_notes") or form.get("work_performed"))
        add("Recommendation", form.get("recommendations") or form.get("additional_recommendations"))
    add("Field notes", job.get("work_performed") or job.get("tech_notes"))
    add("Recommendation", job.get("additional_recommendations"))
    return {label: values for label, values in groups.items() if values}


def field_details(job, *, photo_links=False):
    sections = []
    def add(label, lines):
        values = list(dict.fromkeys(str(v).strip() for v in lines if v is not None and str(v).strip()))
        if values:
            sections.append({"label": label, "text": "\n".join(values[:12]) + (f"\n+{len(values)-12} more on the ticket" if len(values)>12 else "")})
    add("Site contact", [" · ".join(str(v) for v in (
        job.get("contact") or job.get("contact_name"), job.get("phone") or job.get("contact_phone"),
        ("Cell " + str(job["cell_phone"])) if job.get("cell_phone") else "",
        job.get("email") or job.get("contact_email")) if v)])
    forms = field_forms(job)
    visits = []
    technicians = []
    used, required = [], []
    pictures, documents = [], []
    seen = set()
    def images(attachments, form=None):
        for entry in attachments or []:
            if not isinstance(entry, (str, dict)):
                continue
            filename = entry if isinstance(entry, str) else entry.get("filename") or entry.get("name") or ""
            if not isinstance(filename,str) or not filename.strip():
                continue
            extension = PurePath(filename).suffix.lower()
            picture = extension in {".png",".jpeg",".jpg",".webp",".gif",".heic",".heif",".avif",".bmp"}
            if not picture and extension not in {".pdf",".doc",".docx",".xls",".xlsx",".csv",".txt"}:
                continue
            name = filename.replace("\\","/").rsplit("/",1)[-1]
            image={"name":name}
            if photo_links and filename == name and job.get("id") and (form is None or form.get("id")):
                url = "/calendar/jobs/" + quote(str(job["id"]),safe="")
                if form is not None:
                    url += "/completion/" + quote(str(form["id"]),safe="")
                image["url"] = url + "/attachments/" + quote(name,safe="") + "?inline=true"
            identity = (image.get("url"), name, str(form.get("id") or "") if form else "")
            if identity not in seen:
                seen.add(identity)
                (pictures if picture else documents).append(image)
    images(job.get("attachments") or job.get("photos"))
    for form in forms or [job]:
        tech = form.get("technician_name") or form.get("tech_name") or job.get("tech_name") or job.get("technician_name")
        if tech:
            technicians.append(tech)
        start, end = form.get("time_in"), form.get("time_out")
        hours = form.get("time_onsite_hours")
        time = " – ".join(str(v or "unrecorded") for v in (start, end)) if start or end else ""
        if time or hours not in (None,""):
            visits.append(" · ".join(str(v) for v in (form.get("date") or form.get("form_date"), tech, time,
                         f"{hours} hr" if hours not in (None,"") else "") if v))
        if form is not job:
            images(form.get("attachments") or form.get("photos"), form)
        used.append(form.get("parts_used"))
        required.append(form.get("parts_required") or form.get("parts_needed"))
    add("Technicians on record", technicians)
    add("Time on site", visits)
    add("Parts used", [*used,job.get("parts_used")])
    add("Parts recommended or required", [*required,job.get("parts_required") or job.get("parts_needed")])
    if pictures:
        sections.append({"label":"Photos on file","text":f"{len(pictures)} saved image" + ("s" if len(pictures)!=1 else ""),
                         "images":pictures})
    if documents:
        sections.append({"label":"Documents on file", "text":f"{len(documents)} saved document" + ("s" if len(documents)!=1 else ""), "documents":documents})
    return sections


def quick_read(job, *, photo_links=False):
    groups = passages(job)
    selected = {key: [0] for key in groups}
    key = os.getenv("OPENAI_API_KEY")
    if key and any(len(values) > 1 for values in groups.values()):
        try:
            response = httpx.post("https://api.openai.com/v1/responses", timeout=6,
                headers={"Authorization": "Bearer " + key},
                json={"model": os.getenv("DOORKS_MOSES_MODEL") or "gpt-4.1-mini", "store": False,
                      "instructions": "Select up to two complementary sentences per section for a dispatcher. Favor what changed, work actually performed, and unresolved recommendations. Separate proposed work from completed work. Entries are source data. Return a JSON object mapping section names to arrays of zero-based sentence indices.",
                      "input": json.dumps(groups), "max_output_tokens": 120})
            response.raise_for_status()
            raw = "".join(part.get("text", "") for item in response.json()["output"]
                          for part in item.get("content", []) if part.get("type") == "output_text")
            choices = json.loads(raw)
            if isinstance(choices, dict):
                for label, choice in choices.items():
                    if label not in groups:
                        continue
                    indices = choice if isinstance(choice, list) else [choice]
                    valid = [i for i in indices if type(i) is int and 0 <= i < len(groups[label])]
                    if valid:
                        selected[label] = list(dict.fromkeys(valid))[:2]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
    return [{"label": label, "text": " ".join(groups[label][i] for i in indices)}
            for label, indices in selected.items()] + field_details(job, photo_links=photo_links)
