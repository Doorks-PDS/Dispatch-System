from __future__ import annotations

from functools import lru_cache
import csv
import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.services.storage import get_writable_data_dir, first_existing_data_path


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        except Exception:
            pass


def _clean(value: Any) -> str:
    return " ".join(str(value or "").replace("\r", "\n").split())


def _normalize_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _clean_job_site_address(raw: Any, company: str = "") -> str:
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    lines = [" ".join(line.split()) for line in text.split("\n") if " ".join(line.split())]
    company_key = _normalize_key(company)
    kept: List[str] = []
    for line in lines:
        if company_key and _normalize_key(line) == company_key:
            continue
        kept.append(line)
    if not kept:
        kept = lines
    return ", ".join(kept)


class AddressStore:
    """
    Saved addresses now behave like CRM customers/contacts:
    - manual saved records live in addresses.json
    - create/update/list_saved only touches that JSON file
    - legacy CSV addresses are optional read-only suggestions for autocomplete
    """

    def __init__(self, project_root: str | Path):
        self.project_root = Path(project_root)
        self.data_dir = get_writable_data_dir(self.project_root)
        self.path = self.data_dir / "addresses.json"
        self.billable_time_csv = first_existing_data_path(self.project_root, "billable_time.csv")
        self.tech_notes_csv = first_existing_data_path(self.project_root, "tech_notes.csv")
        self._ensure()

    def _ensure(self) -> None:
        if not self.path.exists():
            _atomic_write_json(self.path, {"items": []})

    def _load_items(self) -> List[Dict[str, Any]]:
        self._ensure()
        data = _read_json(self.path, {"items": []})
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("items", [])
        else:
            items = []
        changed = False
        clean_items: List[Dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if not item.get("id"):
                item["id"] = uuid.uuid4().hex
                changed = True
            item["source"] = "saved"
            clean_items.append(item)
        if changed:
            self._save_items(clean_items)
        return clean_items

    def _save_items(self, items: List[Dict[str, Any]]) -> None:
        _atomic_write_json(self.path, {"items": items})

    def _read_csv_rows(self, path: Optional[Path], source: str) -> List[Dict[str, Any]]:
        if not path or not path.exists():
            return []
        out: List[Dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8-sig", errors="ignore", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    company = _clean(row.get("Company Name") or row.get("Customer") or row.get("customer") or "")
                    raw_addr = row.get("Job Site Address") or row.get("Address") or row.get("Job Address") or row.get("address") or ""
                    address = _clean_job_site_address(raw_addr, company)
                    if not address:
                        continue
                    job_number = _clean(row.get("Job Number") or row.get("Job #") or "")
                    out.append({
                        "id": f"{source}-{uuid.uuid5(uuid.NAMESPACE_URL, source + '|' + address + '|' + job_number).hex}",
                        "address": address,
                        "customer": company,
                        "company_name": company,
                        "contact": _clean(row.get("Contact Name") or ""),
                        "job_number": job_number,
                        "date": _clean(row.get("Date Job Performed") or row.get("Date") or ""),
                        "label": "",
                        "notes": "",
                        "source": source,
                        "readonly": True,
                    })
        except Exception:
            return []
        return out

    def list_legacy(self) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        rows.extend(self._read_csv_rows(self.billable_time_csv, "billable_time"))
        rows.extend(self._read_csv_rows(self.tech_notes_csv, "tech_notes"))
        return rows

    def _dedupe(self, combined: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        dedup: Dict[str, Dict[str, Any]] = {}
        for item in combined:
            address = _clean(item.get("address"))
            if not address:
                continue
            key = _normalize_key(address)
            existing = dedup.get(key)
            if existing:
                # Saved manual records win. Legacy only fills blanks.
                if existing.get("source") == "saved":
                    for k in ["customer", "company_name", "contact", "job_number", "label", "notes"]:
                        if not existing.get(k) and item.get(k):
                            existing[k] = item.get(k)
                elif item.get("source") == "saved":
                    merged = dict(existing)
                    merged.update(item)
                    merged["source"] = "saved"
                    merged["readonly"] = False
                    dedup[key] = merged
            else:
                dedup[key] = dict(item)
        return list(dedup.values())

    @lru_cache(maxsize=4)
    def _intake_history(self, stamps):
        return tuple(self.list_legacy())

    def saved_for_customer(self, identifier: str, company: str):
        paths = (self.billable_time_csv, self.tech_notes_csv)
        stamps = tuple(path.stat().st_mtime_ns if path and path.exists() else None for path in paths)
        rows = self._load_items() + list(self._intake_history(stamps))
        owned = [row for row in rows if row.get("address") and
                (row.get("customer_id") == identifier if row.get("customer_id") else
                 _normalize_key(row.get("customer") or row.get("company_name")) == _normalize_key(company))]

        return self._dedupe(owned)

    def customer_sites(self, customer: str) -> list[str]:
        name = _normalize_key(customer)
        if not name:
            return []
        rows = [r for r in self._load_items() + self.list_legacy()
                if _normalize_key(r.get("customer") or r.get("company_name")) == name]
        return sorted({r["address"] for r in self._dedupe(rows)}, key=str.casefold)

    def list(self, q: str = "", limit: int = 1000, include_legacy: bool = True, saved_only: bool = False) -> List[Dict[str, Any]]:
        qn = _normalize_key(q)
        saved = self._load_items()
        combined: List[Dict[str, Any]] = list(saved)
        if include_legacy and not saved_only:
            combined.extend(self.list_legacy())

        items = self._dedupe(combined)
        if qn:
            items = [
                item for item in items
                if qn in _normalize_key(" ".join(str(item.get(k) or "") for k in [
                    "address", "customer", "company_name", "contact", "job_number", "label", "notes", "source"
                ]))
            ]

        # Saved addresses first so the Addresses tab shows what you created at the top.
        items.sort(key=lambda x: (
            0 if str(x.get("source") or "") == "saved" else 1,
            _clean(x.get("customer") or x.get("company_name")),
            _clean(x.get("address")),
        ))
        return items[: max(1, min(int(limit or 1000), 5000))]

    def create(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        address = _clean(payload.get("address"))
        if not address:
            raise ValueError("Address is required")

        items = self._load_items()
        key = _normalize_key(address)
        owner = _normalize_key(payload.get("customer") or payload.get("company_name"))
        for item in items:
            existing_owner = _normalize_key(item.get("customer") or item.get("company_name"))
            if _normalize_key(item.get("address")) == key and not (owner and existing_owner and owner != existing_owner):
                item.update({
                    "address": address,
                    "customer": _clean(payload.get("customer") or payload.get("company_name") or item.get("customer")),
                    "company_name": _clean(payload.get("company_name") or payload.get("customer") or item.get("company_name")),
                    "customer_id": _clean(payload.get("customer_id") or item.get("customer_id")),
                    "label": _clean(payload.get("label") or item.get("label")),
                    "notes": _clean(payload.get("notes") or item.get("notes")),
                    "updated_at": _now_iso(),
                    "source": "saved",
                    "readonly": False,
                })
                self._save_items(items)
                return item

        item = {
            "id": uuid.uuid4().hex,
            "address": address,
            "customer": _clean(payload.get("customer") or payload.get("company_name")),
            "company_name": _clean(payload.get("company_name") or payload.get("customer")),
            "customer_id": _clean(payload.get("customer_id")),
            "label": _clean(payload.get("label")),
            "notes": _clean(payload.get("notes")),
            "source": "saved",
            "readonly": False,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        items.append(item)
        self._save_items(items)
        return item

    def update(self, item_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        item_id = str(item_id or "").strip()
        if not item_id:
            raise ValueError("Address ID is required")
        address = _clean(payload.get("address"))
        if not address:
            raise ValueError("Address is required")

        items = self._load_items()
        for item in items:
            if str(item.get("id") or "") == item_id:
                item.update({
                    "address": address,
                    "customer": _clean(payload.get("customer") or payload.get("company_name") or item.get("customer")),
                    "company_name": _clean(payload.get("company_name") or payload.get("customer") or item.get("company_name")),
                    "customer_id": _clean(payload.get("customer_id") or item.get("customer_id")),
                    "label": _clean(payload.get("label") or item.get("label")),
                    "notes": _clean(payload.get("notes") or item.get("notes")),
                    "updated_at": _now_iso(),
                    "source": "saved",
                    "readonly": False,
                })
                self._save_items(items)
                return item
        raise ValueError("Address not found")

    def delete(self, item_id: str) -> None:
        item_id = str(item_id or "").strip()
        items = self._load_items()
        kept = [x for x in items if str(x.get("id") or "") != item_id]
        if len(kept) == len(items):
            raise ValueError("Address not found")
        self._save_items(kept)
