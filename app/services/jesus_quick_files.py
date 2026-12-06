"""Create personally scoped, editable form and CSV drafts from a short brief."""
import csv
import hashlib
import html
import io
import re

from fastapi import HTTPException
from app.services import jesus_files


def draft(request, message):
    match = re.fullmatch(r"(?:build|create|make|generate) (?:me )?(?:a |an )?(?:printable )?"
                         r"(form|checklist|csv template) (?:for |called |named )?(.{1,80}?) "
                         r"with (?:fields? (?:for )?)?(.{1,500})[.!?]?", message.strip(), re.I)
    if not match:
        return None
    kind, title, fields = match.groups()
    labels = [s.strip(" .") for s in re.split(r",\s*(?:and\s+)?|\s+and\s+", fields, flags=re.I) if s.strip(" .")]
    if not labels or len(labels)>18 or any(len(label)>80 for label in labels):
        return "Use up to 18 fields, each under 81 characters. Separate them with commas."
    if kind.lower() == "csv template":
        buffer = io.StringIO()
        csv.writer(buffer).writerow([("'"+label) if label.startswith(("=", "+", "-", "@")) else label for label in labels])
        content, ext = buffer.getvalue(), "csv"
    else:
        title_html = html.escape(title)
        box = "☐ " if kind.lower() == "checklist" else ""
        rows = "".join("<p>"+box+html.escape(label)+"<br>______________________________________</p>" for label in labels)
        content = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>'+title_html+
                   '</title><style>body{max-width:42em;margin:2em auto;padding:0 1em;font:16px/1.5 system-ui}'
                   'p{break-inside:avoid}@page{margin:16mm}</style><h1>'+title_html+'</h1>'+rows+'</html>')
        ext = "html"
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:45] or "form"
    name = f"drafts/{slug}-{hashlib.sha256(content.encode()).hexdigest()[:10]}.{ext}"
    try:
        jesus_files.save(request,"doorks",name,content,"")
    except HTTPException as error:
        if error.status_code!=409 or name not in jesus_files.files(request,"doorks")["files"]:
            raise
    return f"Your {kind.lower()} is in **Project files → doorks → {name}**. Open it to edit or download.\n\nFields\n"+"\n".join("- "+label for label in labels)
