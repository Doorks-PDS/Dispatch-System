from __future__ import annotations

import csv
import json
import uuid
from pathlib import Path
from typing import Any, Dict, List

from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.storage import bootstrap_data_file, repo_data_path


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path,json.dumps(obj, indent=2, ensure_ascii=False))


def _norm(value: Any) -> str:
    return "".join(ch.lower() for ch in str(value or "").strip() if ch.isalnum())


def _intake_name(value):
    return " ".join(str(value or "").split())


def _matching_contact(contacts, values, *, adding=False):
    name = _intake_name(values.get("name")).casefold()
    matches = [c for c in contacts if _intake_name(c.get("name")).casefold() == name]
    email = str(values.get("email") or "").strip().casefold()
    if email:
        by_email = [c for c in matches if str(c.get("email") or "").strip().casefold() == email]
        if by_email:
            matches = by_email
        elif adding and matches and all(c.get("email") for c in matches):
            return None
    if len(matches) > 1:
        raise ValueError("Several contacts at this customer have that name. Enter the on-site contact’s email or review the customer’s contacts.")
    return matches[0] if matches else None


class CRMStore:
    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.customers_path = bootstrap_data_file(self.project_root, "customers_db.json")
        self.contacts_path = bootstrap_data_file(self.project_root, "contacts_db.json")
        self.customers_seed_csv = repo_data_path(self.project_root, "Customers.csv")
        self.contacts_seed_csv = repo_data_path(self.project_root, "Contacts.csv")
        self._ensure()

    def _ensure(self):
        if not self.customers_path.exists():
            self._seed_customers()
        if not self.contacts_path.exists():
            self._seed_contacts()

    def _load_items(self, path: Path) -> List[Dict[str, Any]]:
        data = _read_json(path, {"items": []})
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("items", [])
        else:
            items = []
        return [x for x in items if isinstance(x, dict)]

    def _save_items(self, path: Path, items: List[Dict[str, Any]]) -> None:
        _write_json(path, {"items": items})

    def _seed_customers(self):
        items: List[Dict[str, Any]] = []
        if self.customers_seed_csv.exists():
            with self.customers_seed_csv.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    name = str(row.get("Company Name") or row.get("company_name") or "").strip()
                    if not name:
                        continue
                    items.append({
                        "id": uuid.uuid4().hex,
                        "company_name": name,
                        "address": str(row.get("Address") or "").strip(),
                        "city": str(row.get("City") or "").strip(),
                        "state": str(row.get("State") or "").strip(),
                        "zip_code": str(row.get("ZIP") or row.get("Zip") or "").strip(),
                        "phone_number": str(row.get("Phone Number") or "").strip(),
                        "cell_phone": str(row.get("Cell Phone") or "").strip(),
                        "email": str(row.get("Email") or "").strip(),
                        "notes": str(row.get("Notes") or "").strip(),
                    })
        self._save_items(self.customers_path, items)

    def _seed_contacts(self):
        items: List[Dict[str, Any]] = []
        if self.contacts_seed_csv.exists():
            with self.contacts_seed_csv.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    name = str(row.get("Name") or row.get("name") or "").strip()
                    if not name:
                        continue
                    company_name = str(row.get("Customer - Company Name") or row.get("company_name") or "").strip()
                    items.append({
                        "id": uuid.uuid4().hex,
                        "name": name,
                        "company_name": company_name,
                        "customer_id": "",
                        "phone_number": str(row.get("Phone Number") or "").strip(),
                        "cell_phone": str(row.get("Cell Phone") or "").strip(),
                        "email": str(row.get("Email") or "").strip(),
                        "title": str(row.get("Title") or "").strip(),
                        "notes": str(row.get("Notes") or "").strip(),
                    })
        self._save_items(self.contacts_path, items)


    def _backfill_contact_links(self) -> None:
        with file_transaction(self.contacts_path):
            customers = self._load_items(self.customers_path)
            contacts = self._load_items(self.contacts_path)
            if not contacts or not customers:
                return
            customer_map = {}
            for customer in customers:
                key = _norm(customer.get("company_name"))
                customer_map[key] = "" if key in customer_map else str(customer.get("id") or "")
            changed = False
            for item in contacts:
                if not str(item.get("customer_id") or "").strip():
                    company_name = str(item.get("company_name") or "").strip()
                    link = customer_map.get(_norm(company_name), "")
                    if link:
                        item["customer_id"] = link
                        changed = True
            if changed:
                self._save_items(self.contacts_path, contacts)

    def ticket_phone_directory(self):
        # Display-only joins must not run list_customers' link backfill.
        return self._load_items(self.customers_path), self._load_items(self.contacts_path)

    def list_customers(self) -> List[Dict[str, Any]]:
        self._ensure()
        self._backfill_contact_links()
        items = self._load_items(self.customers_path)
        return sorted(items, key=lambda x: str(x.get("company_name", "")).lower())

    def create_customer(self, payload: Dict[str, Any], *, lead_setup_id: str = "") -> Dict[str, Any]:
        with file_transaction(self.customers_path):
            self._ensure()
            company_name = str(payload.get("company_name") or "").strip()
            if not company_name:
                raise ValueError("Missing company name")
            items = self._load_items(self.customers_path)
            item = {
                "id": uuid.uuid4().hex,
                "company_name": company_name,
                "address": str(payload.get("address") or "").strip(),
                "city": str(payload.get("city") or "").strip(),
                "state": str(payload.get("state") or "").strip(),
                "zip_code": str(payload.get("zip_code") or "").strip(),
                "phone_number": str(payload.get("phone_number") or "").strip(),
                "cell_phone": str(payload.get("cell_phone") or "").strip(),
                "email": str(payload.get("email") or "").strip(),
                "billing_address": str(payload.get("billing_address") or "").strip(),
                "payment_terms": str(payload.get("payment_terms") or "").strip(),
                "invoice_email": str(payload.get("invoice_email") or "").strip(),
                "invoice_cc": str(payload.get("invoice_cc") or "").strip(),
                "notes": str(payload.get("notes") or "").strip(),
            }
            if lead_setup_id:
                item["lead_setup_id"] = lead_setup_id
            items.append(item)
            self._save_items(self.customers_path, items)
            return item

    def intake_customer(self, values, customer_id=""):
        """Resolve typed intake names under the same lock used by the directory."""
        name = _intake_name(values.get("company_name"))
        if not name:
            raise ValueError("Enter the customer name before saving a contact.")
        with file_transaction(self.customers_path):
            matches = [
                row for row in self._load_items(self.customers_path)
                if _intake_name(row.get("company_name")).casefold() == name.casefold()
                and (not customer_id or row.get("id") == customer_id)
            ]
            if len(matches) > 1 or (customer_id and not matches):
                raise ValueError("Review the customer in the directory. The name matches multiple profiles or the selected profile has changed.")
            return matches[0] if matches else self.create_customer({**values, "company_name": name})

    def intake_contact(self, customer, values, *, adding=False):
        name = _intake_name(values.get("name"))
        if not name:
            raise ValueError("Enter a contact name.")
        with file_transaction(self.contacts_path):
            contacts = self.list_contacts(customer_id=customer["id"])
            return _matching_contact(contacts, values, adding=adding) or self.create_contact({
                **values, "name": name, "customer_id": customer["id"], "company_name": customer["company_name"]
            })

    def register_ticket_people(self, fields):
        site = _intake_name(fields.get("contact"))
        caller = _intake_name(fields.get("caller_name"))
        if not (site or caller or _intake_name(fields.get("customer"))):
            return
        customer = self.intake_customer({"company_name": fields.get("customer")}, fields.get("customer_id"))
        fields.update(customer=customer["company_name"], customer_id=customer["id"])
        if not (site or caller):
            return
        with file_transaction(self.contacts_path):
            separate_caller = caller and caller.casefold() != site.casefold()
            if separate_caller:
                # Resolve any ambiguous caller before creating a new site contact.
                contacts = self.list_contacts(customer_id=customer["id"])
                _matching_contact(contacts, {"name": caller})
            if site:
                person = self.intake_contact(customer, {
                    "name": site, "phone_number": fields.get("phone"), "cell_phone": fields.get("cell_phone"),
                    "email": fields.get("site_contact_email", fields.get("email")),
                })
                fields.update(contact=person["name"], contact_id=person["id"])
            if caller:
                if separate_caller:
                    contact = self.intake_contact(customer, {"name": caller})
                    fields.update(caller_name=contact["name"], caller_contact_id=contact["id"])
                else:
                    fields.update(caller_name=fields["contact"], caller_contact_id=fields["contact_id"])

    def confirm_billing_email(self, item_id: str, expected: str, email: str) -> str:
        with file_transaction(self.customers_path):
            items = self._load_items(self.customers_path)
            for item in items:
                if str(item.get('id')) == item_id:
                    if (item.get('invoice_email') or '') != expected:
                        raise ValueError('Customer AP changed. Reopen the review before saving.')
                    item['invoice_email'] = item['confirmed_invoice_email'] = email
                    self._save_items(self.customers_path, items)
                    return email
            raise ValueError('Customer not found.')

    def update_customer(self, item_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        with file_transaction(self.customers_path):
            self._ensure()
            items = self._load_items(self.customers_path)
            for item in items:
                if str(item.get("id")) == str(item_id):
                    if 'invoice_email' in payload and payload['invoice_email'] != item.get('invoice_email'):
                        item.pop('confirmed_invoice_email', None)
                    for key in ["company_name", "address", "city", "state", "zip_code", "phone_number", "cell_phone", "email", "invoice_email", "invoice_cc", "billing_address", "payment_terms", "notes"]:
                        if key in payload:
                            item[key] = str(payload.get(key) or "").strip()
                    self._save_items(self.customers_path, items)
                    return item
            raise ValueError("Customer not found")

    def list_contacts(self, company_name: str | None = None, customer_id: str | None = None) -> List[Dict[str, Any]]:
        self._ensure()
        self._backfill_contact_links()
        items = self._load_items(self.contacts_path)
        if customer_id:
            want_id = str(customer_id).strip()
            items = [x for x in items if str(x.get("customer_id") or "").strip() == want_id]
        elif company_name:
            want = _norm(company_name)
            items = [
                x for x in items
                if want and (
                    _norm(x.get("company_name")) == want
                    or want in _norm(x.get("company_name"))
                    or _norm(x.get("company_name")) in want
                )
            ]
        return sorted(items, key=lambda x: str(x.get("name", "")).lower())

    def create_contact(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with file_transaction(self.contacts_path):
            self._ensure()
            name = str(payload.get("name") or "").strip()
            if not name:
                raise ValueError("Missing contact name")
            items = self._load_items(self.contacts_path)
            item = {
                "id": uuid.uuid4().hex,
                "name": name,
                "company_name": str(payload.get("company_name") or "").strip(),
                "customer_id": str(payload.get("customer_id") or "").strip(),
                "phone_number": str(payload.get("phone_number") or "").strip(),
                "cell_phone": str(payload.get("cell_phone") or "").strip(),
                "email": str(payload.get("email") or "").strip(),
                "title": str(payload.get("title") or "").strip(),
                "notes": str(payload.get("notes") or "").strip(),
            }
            items.append(item)
            self._save_items(self.contacts_path, items)
            return item

    def update_contact(self, item_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        with file_transaction(self.contacts_path):
            self._ensure()
            items = self._load_items(self.contacts_path)
            for item in items:
                if str(item.get("id")) == str(item_id):
                    for key in ["name", "company_name", "customer_id", "phone_number", "cell_phone", "email", "title", "notes"]:
                        if key in payload:
                            item[key] = str(payload.get(key) or "").strip()
                    self._save_items(self.contacts_path, items)
                    return item
            raise ValueError("Contact not found")
