from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.services.invoice_terms import due_date, display_date
from app.services.storage import bootstrap_data_dir, bootstrap_data_file
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    from app.services.file_transaction import atomic_write_text
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False))


def _safe_float(value: Any) -> float:
    try:
        return float(value or 0)
    except Exception:
        return 0.0


DOC_NUMBER_FLOORS = {"estimate": 75, "invoice": 20}
DOC_NUMBER_PREFIXES = {"estimate": "RE", "invoice": "JS"}
DOCUMENT_REFERENCE_MAX_LENGTH = 240


def document_amounts(lines, tax_rate):
    """Totals in the order and precision used by the customer PDF renderer."""
    subtotal = sum(line["total"] for line in lines)
    taxable = sum(line["total"] for line in lines if line["taxable"])
    tax = taxable * (tax_rate / 100.0)
    return subtotal, taxable, tax, subtotal + tax


def normalize_document_reference(value: Any) -> str:
    """A display-only reference; it never changes the saved job association."""
    text = str(value or "")
    if any((ord(char) < 32 and char not in "\t\r\n") or ord(char) == 127 for char in text):
        raise ValueError("Reference contains unsupported control characters")
    text = " ".join(text.split())
    if len(text) > DOCUMENT_REFERENCE_MAX_LENGTH:
        raise ValueError(f"Reference must be {DOCUMENT_REFERENCE_MAX_LENGTH} characters or fewer")
    return text


def _reference_lines(text: str, max_width: float, font_name="Helvetica", font_size=9) -> List[str]:
    """Wrap reference text without clipping long, unbroken customer numbers."""
    lines: List[str] = []
    line = ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if stringWidth(trial, font_name, font_size) <= max_width:
            line = trial
            continue
        if line:
            lines.append(line)
            line = ""
        for char in word:
            if line and stringWidth(line + char, font_name, font_size) > max_width:
                lines.append(line)
                line = ""
            line += char
    if line:
        lines.append(line)
    return lines


def _printed_item_code(code: str, width: float) -> str:
    text = " ".join(code.split())
    if stringWidth(text, "Helvetica", 9) <= width:
        return text
    suffix = "…"
    used = stringWidth(suffix, "Helvetica", 9)
    for index, char in enumerate(text):
        used += stringWidth(char, "Helvetica", 9)
        if used > width:
            return text[:index].rstrip() + suffix
    return text


def _parse_doc_number(value: Any, prefix: str) -> int:
    text = str(value or "").strip().upper()
    match = re.fullmatch(re.escape(prefix) + r"([0-9]+)(?:\.PDF)?", text)
    return int(match[1]) if match else 0


def _wrap_text(text: str, font_name: str, font_size: int, max_width: float) -> List[str]:
    text = str(text or "").replace("\r", "")
    if not text:
        return [""]
    out: List[str] = []
    for raw_line in text.splitlines() or [""]:
        out.extend(_reference_lines(raw_line, max_width, font_name, font_size) or [""])
    return out or [""]


class DocumentsStore:
    def __init__(self, project_root: Path | str):
        self.project_root = Path(project_root)
        self.dir = bootstrap_data_dir(self.project_root, "documents")
        self.index_path = bootstrap_data_file(self.project_root, "documents_index.json")
        self.dir.mkdir(parents=True, exist_ok=True)
        from app.services.file_transaction import file_transaction
        with file_transaction(self.index_path):
            self._ensure()

    def _ensure(self):
        """Create the document index only when it does not already exist.

        Never rewrite an existing index during startup. The prior behavior read the
        file with an empty default and immediately wrote that result back. A
        temporary read/parse failure could therefore replace a populated index with
        an empty one while leaving every PDF untouched.
        """
        if self.index_path.exists():
            return
        base = {
            "version": 5,
            "estimate_next": DOC_NUMBER_FLOORS["estimate"],
            "invoice_next": DOC_NUMBER_FLOORS["invoice"],
            "items": [],
        }
        _write_json(self.index_path, base)

    def _load(self) -> Dict[str, Any]:
        data = json.loads(self.index_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("Document index is unreadable. Existing documents have been preserved.")
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        self._normalize_counters(data)
        _write_json(self.index_path, data)

    def _normalize_counters(self, data: Dict[str, Any]) -> None:
        references = [p.name for p in self.dir.iterdir() if p.suffix.lower() == ".pdf"]
        references.extend(data.get("retired_invoice_numbers") or [])
        for row in data["items"]:
            references.extend(row.get(k) for k in ("number", "filename", "invoice_number", "estimate_number"))
        calendar_path = self.index_path.parent / "calendar_jobs.json"
        if calendar_path.exists():
            jobs = json.loads(calendar_path.read_text(encoding="utf-8"))["jobs"]
            for job in jobs:
                references.extend(job.get(k) for k in ("invoice_number", "estimate_number", "sent_quote_number"))
        for doc_type, prefix in DOC_NUMBER_PREFIXES.items():
            key = doc_type + "_next"
            floor = DOC_NUMBER_FLOORS[doc_type]
            # PDS confirmed its production sequence through JS00049 on December 7.
            if doc_type == "invoice" and os.getenv("RENDER") == "true":
                floor = max(floor, 50)
            max_seen = max((_parse_doc_number(value, prefix) for value in references), default=0)
            try:
                current = int(data.get(key, floor) or floor)
            except Exception:
                current = floor
            data[key] = max(current, floor, max_seen + 1)

    def _number_exists(self, data: Dict[str, Any], number: str) -> bool:
        target = str(number or "").strip().upper()
        if target in data.get("retired_invoice_numbers", []):
            return True
        filename = f"{target}.PDF"
        for item in data.get("items", []):
            if not isinstance(item, dict):
                continue
            if str(item.get("number") or "").strip().upper() == target:
                return True
            if str(item.get("filename") or "").strip().upper() == filename:
                return True
        return False

    def preview_number(self, doc_type: str, data=None) -> str:
        if data is None:
            data = self._load()
            self._normalize_counters(data)
        if doc_type not in DOC_NUMBER_PREFIXES:
            raise ValueError("Unknown doc_type")
        key = "estimate_next" if doc_type == "estimate" else "invoice_next"
        prefix = DOC_NUMBER_PREFIXES[doc_type]
        floor = DOC_NUMBER_FLOORS[doc_type]
        n = max(int(data.get(key, floor) or floor), floor)
        while self._number_exists(data, f"{prefix}{n:05d}"):
            n += 1
        return f"{prefix}{n:05d}"

    def _valid_requested_number(self, doc_type: str, requested_number: str, data: Dict[str, Any]) -> bool:
        if doc_type not in DOC_NUMBER_PREFIXES:
            return False
        prefix = DOC_NUMBER_PREFIXES[doc_type]
        n = _parse_doc_number(requested_number, prefix)
        if not re.fullmatch(prefix + r"[0-9]+", requested_number) or n < data[doc_type + "_next"]:
            return False
        if self._number_exists(data, requested_number):
            return False
        return True

    def _read_only_pdf_entries(self) -> List[Dict[str, Any]]:
        """Return temporary metadata for PDFs missing from the JSON index.

        This method is deliberately read-only. It never writes the index, renames a
        PDF, changes counters, or deletes anything. It simply allows existing files
        on the Render disk to appear in Saved Estimates/Invoices again.
        """
        recovered: List[Dict[str, Any]] = []
        for path in sorted(self.dir.glob("*.pdf")):
            filename = path.name
            stem = path.stem
            upper = stem.upper()
            if upper.startswith("RE") and _parse_doc_number(upper, "RE") > 0:
                doc_type = "estimate"
            elif upper.startswith("JS") and _parse_doc_number(upper, "JS") > 0:
                doc_type = "invoice"
            elif upper.startswith("SIGNOFF"):
                doc_type = "signoff"
            else:
                continue
            try:
                created_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
            except Exception:
                created_at = ""
            recovered.append({
                "type": doc_type,
                "number": stem,
                "filename": filename,
                "path": str(path),
                "job_id": "",
                "customer": "",
                "address": "",
                "ship_to": "",
                "po_number": "",
                "job_number": "",
                "invoice_number": stem if doc_type == "invoice" else "",
                "estimate_number": stem if doc_type == "estimate" else "",
                "completed_by": "",
                "tax_rate": 0.0,
                "terms": "",
                "items": [],
                "work": "",
                "labor": "",
                "parts": "",
                "date": "",
                "created_at": created_at,
                "updated_at": created_at,
                "_read_only_pdf_fallback": True,
            })
        return recovered

    def list_indexed_documents(self) -> List[Dict[str, Any]]:
        return self._load()["items"]

    def list_documents(self, job_id: str = "") -> List[Dict[str, Any]]:
        indexed = self.list_indexed_documents()

        # Merge in PDFs that still exist on disk but are absent from the index.
        # This is display-only and performs no write or recovery operation.
        by_filename: Dict[str, Dict[str, Any]] = {}
        for item in indexed:
            if isinstance(item, dict):
                filename = str(item.get("filename") or "")
                if filename:
                    by_filename[filename] = item
        for item in self._read_only_pdf_entries():
            filename = str(item.get("filename") or "")
            if filename and filename not in by_filename:
                by_filename[filename] = item

        out: List[Dict[str, Any]] = []
        for item in by_filename.values():
            if job_id and str(item.get("job_id") or "") != str(job_id):
                continue
            out.append(item)
        out.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
        return out

    def get_document(self, filename: str) -> Optional[Dict[str, Any]]:
        for item in self._load().get("items", []):
            if str(item.get("filename") or "") == str(filename):
                return item
        return None

    def _write_box(self, c: canvas.Canvas, x: float, y_top: float, w: float, h: float, title: str) -> None:
        c.setStrokeColor(colors.HexColor("#d1d5db"))
        c.setLineWidth(1)
        c.roundRect(x, y_top - h, w, h, 8, stroke=1, fill=0)
        c.setFillColor(colors.HexColor("#111827"))
        c.setFont("Helvetica-Bold", 9)
        c.drawString(x + 10, y_top - 15, title)

    def _publish_pdf(self, path, kind, payload, number, *, creating):
        # Render completely before publishing. A new PDF must never replace an existing file.
        fd, name = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        os.close(fd)
        ready = Path(name)
        try:
            self._write_pdf(ready, kind, payload, number)
            if creating:
                os.link(ready, path)
            else:
                os.replace(ready, path)
        finally:
            ready.unlink(missing_ok=True)

    def _write_pdf(self, path: Path, doc_type: str, payload: Dict[str, Any], number: str, *, desktop_confirmed=False) -> None:
        c = canvas.Canvas(str(path), pagesize=letter)
        page_w, page_h = letter
        left = 42
        right = page_w - 42
        content_w = right - left
        y = page_h - 44

        brand = "PRIORITY DOOR SYSTEMS"
        subbrand = "836 W. Washington Ave. - Escondido, CA 92025 - 760-233-5037 - www.prioritydoors.com"
        title = "INVOICE" if doc_type == "invoice" else "ESTIMATE"

        c.setFillColor(colors.HexColor("#111827"))
        c.setFont("Helvetica-Bold", 20)
        c.drawString(left, y, brand)
        y -= 16
        c.setFont("Helvetica", 9)
        c.setFillColor(colors.HexColor("#4b5563"))
        c.drawString(left, y, subbrand)

        c.setFillColor(colors.HexColor("#111827"))
        c.setFont("Helvetica-Bold", 16)
        c.drawRightString(right, page_h - 44, title)

        top_box_y = page_h - 96
        left_box_w = 300
        right_box_w = 220
        customer_text = [payload.get("customer"), payload.get("address")]
        if payload.get("ship_to"):
            customer_text.append("Bill to: " + str(payload["ship_to"]))
        customer_lines = _wrap_text("\n".join(str(v) for v in customer_text if v),
                                    "Helvetica", 10, left_box_w - 20)
        number_label = "Number"
        if doc_type == "invoice":
            from app.services.pds_desktop_numbers import uses_desktop_numbers
            if desktop_confirmed:
                number_label = "Invoice #"
            elif uses_desktop_numbers(self.index_path.parent):
                number_label = "Doorks ref."
        info = [("Date", payload.get("date")), (number_label, number), ("Prepared By", payload.get("completed_by")),
                ("PO #", payload.get("po_number")), ("Terms", payload.get("terms")), ("Job #", payload.get("job_number"))]
        if doc_type == "invoice" and (due := due_date(payload.get("terms"), payload.get("date"))):
            info.append(("Due date", display_date(due)))
        if desktop_confirmed:
            info.append(("Doorks ref.", payload.get("number")))
        elif number_label == "Doorks ref.":
            info.append(("QuickBooks #", "Pending"))
        if doc_type == "estimate" and payload.get("reference"):
            info.append(("Reference", normalize_document_reference(payload["reference"])))
        info_rows = []
        for label, value in info:
            lines = _reference_lines(str(value or ""), right_box_w - 86) or [""]
            # Long custom terms print in full below the totals. Keep the summary box on the first page.
            if label == "Terms" and len(lines) > 3:
                lines = ["See terms below"]
            info_rows.extend((label if index == 0 else "", line) for index, line in enumerate(lines))
        box_h = max(86, 33 + 12 * len(customer_lines), 34 + 11 * len(info_rows))
        self._write_box(c, left, top_box_y, left_box_w, box_h, "Customer")
        self._write_box(c, right - right_box_w, top_box_y, right_box_w, box_h, "Document Info")
        c.setFillColor(colors.HexColor("#111827"))
        c.setFont("Helvetica", 10)
        for index, line in enumerate(customer_lines):
            c.drawString(left + 10, top_box_y - 30 - index * 12, line)
        for index, (label, line) in enumerate(info_rows):
            iy = top_box_y - 30 - index * 11
            if label:
                c.setFont("Helvetica-Bold", 9)
                c.drawString(right - right_box_w + 10, iy, label + ":")
            c.setFont("Helvetica", 9)
            c.drawString(right - right_box_w + 74, iy, line)
        y = top_box_y - box_h - 25
        work_title = "Work Scope" if doc_type == "estimate" else "Work Performed"
        c.setFillColor(colors.HexColor("#111827"))
        c.setFont("Helvetica-Bold", 11)
        c.drawCentredString(page_w / 2, y, work_title)
        y -= 18
        c.setFont("Helvetica", 10)
        work_lines = _wrap_text(str(payload.get("work") or ""), "Helvetica", 10, content_w - 12)
        if not work_lines:
            work_lines = [""]
        line_h = 12
        for idx, line in enumerate(work_lines):
            # Keep a trip heading with at least its first line of field work.
            trip = re.match(r"^(?:Trip [0-9]+|Field report) · |^Undated field report$", line)
            if y < 84 + (line_h if trip else 0):
                c.showPage()
                y = page_h - 50
                c.setFillColor(colors.HexColor("#111827"))
                c.setFont("Helvetica-Bold", 11)
                cont_title = f"{work_title} (continued)" if idx < len(work_lines) else work_title
                c.drawCentredString(page_w / 2, y, cont_title)
                y -= 18
                c.setFont("Helvetica", 10)
            # Wrapping trims leading spaces. Indent the completion footer in the PDF itself.
            indent = 18 if doc_type == "invoice" and line == "***** JOB COMPLETE *****" else 0
            c.drawString(left + indent, y, line)
            y -= line_h

        y -= 12

        items = payload.get("items") or []
        normalized_items: List[Dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            qty = _safe_float(item.get("qty"))
            rate = _safe_float(item.get("rate"))
            total = qty * rate
            kind = str(item.get("kind") or "other").lower()
            normalized_items.append({
                "code": str(item.get("code") or ""),
                "description": str(item.get("description") or ""),
                "qty": qty,
                "rate": rate,
                "total": total,
                "kind": kind,
                "taxable": bool(item.get("taxable", True)),
            })

        item_x, description_x = 46, 118
        headers = [("Item", item_x), ("Description", description_x), ("Qty", 385), ("Price", 437), ("Amount", 520)]
        row_h = 18

        def draw_items_header(draw_y: float) -> float:
            c.setFillColor(colors.HexColor("#f3f4f6"))
            c.roundRect(left, draw_y - row_h, content_w, row_h, 6, stroke=0, fill=1)
            c.setFillColor(colors.HexColor("#111827"))
            c.setFont("Helvetica-Bold", 9)
            for label, x in headers:
                c.drawString(x, draw_y - 12, label)
            return draw_y - row_h - 4

        # Keep short rows intact. Long descriptions continue onto additional
        # pages without repeating the quantity, unit price or extended price.
        fresh_y = page_h - 60
        capacity = int((fresh_y - row_h - 4 - 150 - 6) // 11)
        for index, item in enumerate(normalized_items):
            desc_lines = _wrap_text(item["description"], "Helvetica", 9, 250)
            for start in range(0, len(desc_lines), capacity):
                chunk = desc_lines[start:start + capacity]
                needed_h = len(chunk) * 11 + 6
                first = index == 0 and start == 0
                page_break = y - (row_h + 4 if first else 0) - needed_h < 150
                if page_break:
                    c.showPage()
                    y = fresh_y
                if first or page_break:
                    y = draw_items_header(y)
                    c.setFont("Helvetica", 9)
                c.setStrokeColor(colors.HexColor("#e5e7eb"))
                c.line(left, y - needed_h, right, y - needed_h)
                code = "(continued)" if start else _printed_item_code(item["code"], description_x - item_x - 8)
                c.drawString(item_x, y - 12, code)
                for offset, line in enumerate(chunk):
                    c.drawString(description_x, y - 12 - offset * 11, line)
                if not start:
                    c.drawRightString(416, y - 12, f"{item['qty']:g}")
                    c.drawRightString(492, y - 12, f"${item['rate']:,.2f}")
                    c.drawRightString(right - 6, y - 12, f"${item['total']:,.2f}")
                y -= needed_h

        if not normalized_items:
            y = draw_items_header(y)
            c.setFont("Helvetica", 9)

        tax_rate = _safe_float(payload.get("tax_rate"))
        subtotal, taxable, tax, total = document_amounts(normalized_items, tax_rate)

        if y < 140:
            c.showPage()
            y = page_h - 60

        y -= 16
        summary_w = 250
        summary_h = 78
        self._write_box(c, right - summary_w, y, summary_w, summary_h, "Totals")

        ty = y - 30
        rate_label = format(tax_rate, ".3f").rstrip("0").rstrip(".")
        exemption = {"tribal":"Tribal exempt","government":"Government exempt"}.get(payload.get("tax_exemption"))
        tax_label = f"Sales Tax ({rate_label}%)" + (f" - {exemption}" if exemption else "")
        total_rows = [
            ("Subtotal", subtotal),
            (tax_label, tax),
            ("Total", total),
        ]
        for idx, (label, value) in enumerate(total_rows):
            c.setFont("Helvetica-Bold" if idx == len(total_rows) - 1 else "Helvetica", 9 if idx < 2 else 10)
            c.drawString(right - summary_w + 10, ty, label)
            c.drawRightString(right - 10, ty, f"${value:,.2f}")
            ty -= 16 if idx == 1 else 14

        terms_text = str(payload.get("terms") or "").strip()
        if terms_text:
            terms_y = y - summary_h - 18
            if terms_y < 48:
                c.showPage()
                terms_y = page_h - 60
            c.setFillColor(colors.HexColor("#111827"))
            c.setFont("Helvetica-Bold", 9)
            c.drawString(left, terms_y, "Terms:")
            c.setFont("Helvetica", 9)
            term_lines = _wrap_text(terms_text, "Helvetica", 9, content_w - 48)
            line_y = terms_y
            for line in term_lines:
                if line_y < 48:
                    c.showPage()
                    c.setFont("Helvetica", 9)
                    line_y = page_h - 60
                c.drawString(left + 42, line_y, line)
                line_y -= 11
        c.showPage()
        c.save()

    def _build_item(self, doc_type: str, number: str, filename: str, path: Path, payload: Dict[str, Any], created_at: Optional[str] = None) -> Dict[str, Any]:
        return {
            "type": doc_type,
            "number": number,
            "filename": filename,
            **({"save_key":payload["save_key"]} if payload.get("save_key") else {}),
            "path": str(path),
            "job_id": str(payload.get("job_id") or ""),
            **({"platform": payload["platform"]} if payload.get("platform") else {}),
            **({"created_by_id": payload["created_by_id"]} if payload.get("created_by_id") else {}),
            "customer": str(payload.get("customer") or ""),
            "customer_id": str(payload.get("customer_id") or ""),
            "address": str(payload.get("address") or ""),
            **({'invoice_purpose': 'materials_deposit'}
               if doc_type == 'invoice' and payload.get('invoice_purpose') == 'materials_deposit' else {}),
            **({'source_estimate_number': payload['source_estimate_number']}
               if doc_type == 'invoice' and payload.get('source_estimate_number') else {}),
            **({k:payload[k] for k in ('external_estimate_id','external_estimate_number') if k in payload}
               if doc_type=='invoice' and payload.get('external_estimate_id') else {}),
            "service_address": str(payload.get("service_address") or "").strip(),
            "tax_exemption": payload.get("tax_exemption") or "",
            "ship_to": str(payload.get("ship_to") or ""),
            "po_number": str(payload.get("po_number") or ""),
            "job_number": str(payload.get("job_number") or ""),
            **({"reference": normalize_document_reference(payload.get("reference"))} if doc_type == "estimate" else {}),
            "invoice_number": str(payload.get("invoice_number") or ""),
            "completed_by": str(payload.get("completed_by") or ""),
            "tax_rate": float(payload.get("tax_rate") or 0.0),
            "terms": str(payload.get("terms") or ""),
            **({"due_date": due} if doc_type == "invoice" and (due := due_date(payload.get("terms"), payload.get("date"))) else {}),
            "items": payload.get("items") or [],
            "work": str(payload.get("work") or ""),
            "labor": str(payload.get("labor") or ""),
            "parts": str(payload.get("parts") or ""),
            "date": str(payload.get("date") or ""),
            "created_at": created_at or _now_iso(),
            "updated_at": _now_iso(),
        }

    def create_pdf(self, doc_type: str, payload: Dict[str, Any], *, command_id="") -> Dict[str, Any]:
        from app.services.file_transaction import file_transaction
        with file_transaction(self.index_path):
            if payload.get("save_key"):
                saved = next((r for r in self._load()["items"] if r.get("save_key") == payload["save_key"]
                              and r.get("job_id") == (payload.get("job_id") or "") and r.get("type") == doc_type), None)
                if saved:
                    return saved
            if command_id:
                prior = next((r for r in self._load()["items"] if r.get("moses_command") == command_id), None)
                if prior:
                    return prior
            return self._create_pdf(doc_type, payload, command_id)

    def _create_pdf(self, doc_type, payload, command_id):
        payload = dict(payload)
        # References belong to estimates only, including when callers copy a quote.
        # Validate before allocating a number or writing a PDF/index.
        if doc_type == "estimate":
            payload["reference"] = normalize_document_reference(payload.get("reference"))
        else:
            payload.pop("reference", None)
        requested_number = str(payload.get("number") or "").strip()
        data = self._load()
        self._normalize_counters(data)
        number = requested_number if self._valid_requested_number(doc_type, requested_number, data) else self.preview_number(doc_type, data)
        payload = dict(payload)
        payload["number"] = payload[doc_type + "_number"] = number
        filename = f"{number}.pdf"
        path = self.dir / filename
        self._publish_pdf(path, doc_type, payload, number, creating=True)
        item = self._build_item(doc_type, number, filename, path, payload)
        if command_id:
            item["moses_command"] = command_id
        data["items"].append(item)
        self._save(data)
        return item

    def update_document(self, filename: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        from app.services.file_transaction import file_transaction
        with file_transaction(self.index_path):
            return self._update_document(filename, payload)

    def _update_document(self, filename: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = self._load()
        matches = [r for r in data["items"] if r.get("filename") == filename]
        if len(matches) > 1:
            raise ValueError("Two saved entries point to this PDF. Its records have been preserved for review.")
        existing = next(iter(matches), None)
        if not existing:
            raise KeyError("Document not found")
        payload = dict(payload)
        doc_type = str(payload.get("type") or existing.get("type") or "estimate")
        if doc_type == "estimate" and "reference" in payload:
            payload["reference"] = normalize_document_reference(payload["reference"])
        elif doc_type != "estimate":
            payload.pop("reference", None)
        number = str(payload.get("number") or existing.get("number") or "").strip()
        if (number != existing.get("number") or doc_type != existing.get("type")
                or not re.fullmatch(DOC_NUMBER_PREFIXES.get(doc_type, "(?!)") + r"[0-9]+", number)
                or filename != number + ".pdf"):
            raise ValueError("A saved document keeps its number and type. Create a new document for another estimate or invoice.")
        if payload.get("expected_updated_at") and existing.get("updated_at") != payload["expected_updated_at"]:
            raise ValueError("This document was edited since you opened it. Reopen the latest version.")
        if existing.get("job_id") and payload.get("job_id") and existing["job_id"] != payload["job_id"]:
            raise ValueError("This document belongs to another job.")
        payload[doc_type + "_number"] = number
        new_filename = f"{number}.pdf"
        new_path = self.dir / new_filename
        merged = dict(existing)
        if ("customer_id" not in payload and "customer" in payload
                and str(payload["customer"]).strip().casefold() != str(existing.get("customer", "")).strip().casefold()):
            merged.pop("customer_id", None)
        if existing.get("job_id") and not payload.get("job_id"):
            payload["job_id"] = existing["job_id"]
        merged.update(payload)
        if existing.get("save_key"):
            merged["save_key"] = existing["save_key"]
        if doc_type != "estimate":
            merged.pop("reference", None)
        merged["type"] = doc_type
        merged["number"] = number
        prior_pdf = None
        if new_path.exists():
            with new_path.open("rb") as pdf:
                digest = hashlib.file_digest(pdf, "sha256").hexdigest()
            prior_pdf = self.index_path.parent / "document_revisions" / filename / (digest + ".pdf")
            prior_pdf.parent.mkdir(parents=True, exist_ok=True)
            if not prior_pdf.exists():
                os.link(new_path, prior_pdf)
        self._publish_pdf(new_path, doc_type, merged, number, creating=False)
        item = self._build_item(doc_type, number, new_filename, new_path, merged, created_at=str(existing.get("created_at") or _now_iso()))

        updated = {**existing, **item}
        if doc_type == 'invoice' and not item.get('due_date'):
            updated.pop('due_date', None)
        if doc_type != "estimate":
            updated.pop("reference", None)
        data["items"][data["items"].index(existing)] = updated
        try:
            self._save(data)
        except Exception:
            if prior_pdf:
                with tempfile.TemporaryDirectory(dir=self.dir) as stage:
                    rollback = Path(stage) / "previous.pdf"
                    os.link(prior_pdf, rollback)
                    os.replace(rollback, new_path)
            else:
                new_path.unlink(missing_ok=True)
            raise
        return item

    def delete_document(self, filename: str) -> None:
        from app.services.file_transaction import file_transaction
        with file_transaction(self.index_path):
            return self._delete_document(filename)

    def _delete_document(self, filename: str) -> None:
        data = self._load()
        items = data.get("items", [])
        kept = [x for x in items if str(x.get("filename") or "") != str(filename)]
        if len(kept) == len(items):
            raise KeyError("Document not found")
        data["items"] = kept
        self._save(data)
        path = self.dir / filename
        if path.exists():
            try:
                path.unlink()
            except Exception:
                pass
