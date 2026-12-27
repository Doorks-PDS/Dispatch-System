from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from app.services.file_transaction import transactional
from app.services.pds_roles import ACCOUNT_ROLES, effective_role, migrate_field_roles, former_crew_leads
from app.services.storage import writable_data_path


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_suffix(path.suffix + ".bak")
    text = json.dumps(obj, indent=2, ensure_ascii=False)

    try:
        if path.exists():
            _atomic_write_text(backup, path.read_text(encoding="utf-8"))
    except Exception:
        pass

    _atomic_write_text(path, text)


class UsersStore:
    ROLES = ACCOUNT_ROLES

    def __init__(self, project_root: Union[str, Path]):
        root = Path(project_root)
        self.project_root = root if root.is_dir() else root.parent
        self.path = writable_data_path(self.project_root, "users.json")
        self.backup_path = self.path.with_suffix(self.path.suffix + ".bak")
        self._ensure()

    def _empty_payload(self) -> Dict[str, Any]:
        return {"version": 1, "items": []}

    def _normalize_payload(self, data: Any) -> Dict[str, Any]:
        if not isinstance(data, dict):
            data = self._empty_payload()
        data.setdefault("version", 1)
        if not isinstance(data.get("items"), list):
            data["items"] = []
        return data

    @transactional
    def _recover_if_needed(self) -> Dict[str, Any]:
        current = _read_json(self.path, None)
        if isinstance(current, dict) and isinstance(current.get("items"), list):
            if migrate_field_roles(current):
                _write_json(self.path, current)
            return self._normalize_payload(current)

        backup = _read_json(self.backup_path, None)
        if isinstance(backup, dict) and isinstance(backup.get("items"), list):
            normalized = self._normalize_payload(backup)
            migrate_field_roles(normalized)
            _atomic_write_text(self.path, json.dumps(normalized, indent=2, ensure_ascii=False))
            return normalized

        fresh = self._empty_payload()
        _write_json(self.path, fresh)
        return fresh

    def _ensure(self) -> None:
        self._recover_if_needed()

    def _load(self) -> Dict[str, Any]:
        return self._recover_if_needed()

    def _save(self, data: Dict[str, Any]) -> None:
        _write_json(self.path, self._normalize_payload(data))

    def former_crew_leads(self):
        return former_crew_leads(self._load())

    def _sanitize(self, item: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": item.get("id", ""),
            "username": item.get("username", ""),
            "name": item.get("name", ""),
            "email": item.get("email", ""),
            "role": item.get("role", "tech"),
            "active": bool(item.get("active", True)),
            "created_at": item.get("created_at", ""),
            "updated_at": item.get("updated_at", ""),
        }

    def _find_index(self, items: List[Dict[str, Any]], user_id: str) -> int:
        for idx, item in enumerate(items):
            if isinstance(item, dict) and str(item.get("id", "")) == str(user_id):
                return idx
        return -1

    def _find_by_username(self, items: List[Dict[str, Any]], username: str) -> Optional[Dict[str, Any]]:
        uname = (username or "").strip().lower()
        for item in items:
            if isinstance(item, dict) and str(item.get("username", "")).strip().lower() == uname:
                return item
        return None

    def _active_admin_count(self, items: List[Dict[str, Any]]) -> int:
        return sum(
            1
            for item in items
            if isinstance(item, dict)
            and str(item.get("role") or "") == "office_admin"
            and bool(item.get("active", True))
        )

    @transactional
    def ensure_seed_user(
        self,
        *,
        username: str,
        name: str,
        email: str,
        password_hash: str,
        pin_hash: Optional[str] = None,
        role: str = "office_admin",
    ) -> Dict[str, Any]:
        data = self._load()
        items = data.get("items", [])
        existing = self._find_by_username(items, username)

        if existing is None:
            role = effective_role(role)
            if role not in self.ROLES:
                raise ValueError("Invalid role")
            existing = {
                "id": uuid.uuid4().hex,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
                "username": username.strip(),
                "name": name.strip(),
                "email": email.strip(),
                "role": role,
                "active": True,
                "password_hash": password_hash,
                "pin_hash": pin_hash or "",
            }
            items.append(existing)
            data["items"] = items
            self._save(data)
            return self._sanitize(existing)

        return self._sanitize(existing)

    def list_users(self) -> List[Dict[str, Any]]:
        return [self._sanitize(x) for x in self._load().get("items", []) if isinstance(x, dict)]

    def get_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        for item in self._load().get("items", []):
            if isinstance(item, dict) and str(item.get("id", "")) == str(user_id):
                return item
        return None

    def get_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        return self._find_by_username(self._load().get("items", []), username)

    def verify_password_only(self, username: str, password: str) -> Optional[Dict[str, Any]]:
        item = self.get_by_username(username)
        if not item or not item.get("active", True):
            return None
        stored = str(item.get("password_hash") or "")
        if not verify_password(password or "", stored):
            return None
        return item

    @transactional
    def verify_pin(self, user_id: str, pin: str) -> Optional[Dict[str, Any]]:
        item = self.get_by_id(user_id)
        if not item or not item.get("active", True):
            return None
        stored_pin_hash = str(item.get("pin_hash") or "")
        if stored_pin_hash and not verify_password(pin or "", stored_pin_hash):
            return None

        item["updated_at"] = _now_iso()
        data = self._load()
        items = data.get("items", [])
        idx = self._find_index(items, item.get("id", ""))
        if idx >= 0:
            items[idx] = item
            data["items"] = items
            self._save(data)
        return self._sanitize(item)

    @transactional
    def create_user(
        self,
        *,
        username: str,
        name: str,
        email: str,
        role: str,
        password: str,
        pin: str,
        active: bool = True,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        username = (username or "").strip()
        if not username:
            raise ValueError("Username is required")
        role = effective_role(role)
        if role not in self.ROLES:
            raise ValueError("Invalid role")

        data = self._load()
        items = data.get("items", [])
        if self._find_by_username(items, username):
            raise ValueError("Username already exists")

        now = _now_iso()
        item = {
            "id": user_id or uuid.uuid4().hex,
            "created_at": now,
            "updated_at": now,
            "username": username,
            "name": (name or username).strip(),
            "email": (email or "").strip(),
            "role": role,
            "active": bool(active),
            "password_hash": hash_secret(password),
            "pin_hash": hash_secret(str(pin).strip()),
        }
        items.append(item)
        data["items"] = items
        self._save(data)
        return self._sanitize(item)

    @transactional
    def update_user(
        self,
        user_id: str,
        *,
        username: Optional[str] = None,
        name: Optional[str] = None,
        email: Optional[str] = None,
        role: Optional[str] = None,
        active: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        data = self._load()
        items = data.get("items", [])
        idx = self._find_index(items, user_id)
        if idx < 0:
            return None

        item = items[idx]
        old_role = str(item.get("role") or "")
        old_active = bool(item.get("active", True))

        if username is not None:
            uname = username.strip()
            if not uname:
                raise ValueError("Username is required")
            other = self._find_by_username(items, uname)
            if other and str(other.get("id")) != str(user_id):
                raise ValueError("Username already exists")
            item["username"] = uname

        if name is not None:
            item["name"] = name.strip()

        if email is not None:
            item["email"] = email.strip()

        if role is not None:
            role = effective_role(role)
            if role not in self.ROLES:
                raise ValueError("Invalid role")
            if old_role == "office_admin" and role != "office_admin" and old_active:
                if self._active_admin_count(items) <= 1:
                    raise ValueError("You cannot change the last active office admin to another role")
            item["role"] = role

        if active is not None:
            next_active = bool(active)
            if old_role == "office_admin" and old_active and not next_active:
                if self._active_admin_count(items) <= 1:
                    raise ValueError("You cannot disable the last active office admin")
            item["active"] = next_active

        if old_role != item.get("role"):
            # Active sessions already reload the role. Discard saved tab proofs.
            item["resume_revision"] = uuid.uuid4().hex
        if old_active != item.get("active",True):
            # Reactivation must not reactivate a previous browser session.
            item["session_revision"] = uuid.uuid4().hex
        item["updated_at"] = _now_iso()
        items[idx] = item
        data["items"] = items
        self._save(data)
        return self._sanitize(item)

    @transactional
    def set_password(self, user_id: str, password: str) -> Optional[Dict[str, Any]]:
        if not password:
            raise ValueError("Password is required")
        data = self._load()
        items = data.get("items", [])
        idx = self._find_index(items, user_id)
        if idx < 0:
            return None
        items[idx]["password_hash"] = hash_secret(password)
        items[idx]["updated_at"] = _now_iso()
        data["items"] = items
        self._save(data)
        return self._sanitize(items[idx])

    @transactional
    def set_pin(self, user_id: str, pin: str) -> Optional[Dict[str, Any]]:
        pin = "".join(ch for ch in str(pin or "") if ch.isdigit())[-4:]
        if len(pin) != 4:
            raise ValueError("PIN must be 4 digits")
        data = self._load()
        items = data.get("items", [])
        idx = self._find_index(items, user_id)
        if idx < 0:
            return None
        items[idx]["pin_hash"] = hash_secret(pin)
        items[idx]["updated_at"] = _now_iso()
        data["items"] = items
        self._save(data)
        return self._sanitize(items[idx])

    def set_active(self, user_id: str, active: bool) -> Optional[Dict[str, Any]]:
        return self.update_user(user_id, active=active)

    @transactional
    def delete_user(self, user_id: str) -> bool:
        data = self._load()
        items = data.get("items", [])
        idx = self._find_index(items, user_id)
        if idx < 0:
            return False

        target = items[idx]
        if str(target.get("role") or "") == "office_admin" and bool(target.get("active", True)):
            if self._active_admin_count(items) <= 1:
                raise ValueError("You cannot delete the last active office admin")

        items = [x for x in items if not (isinstance(x, dict) and str(x.get("id", "")) == str(user_id))]
        data["items"] = items
        self._save(data)
        return True


UserStore = UsersStore


def hash_secret(secret: str, *, iterations: int = 260000) -> str:
    salt = hashlib.sha256((secret or "").encode("utf-8")).digest()[:16]
    digest = hashlib.pbkdf2_hmac("sha256", (secret or "").encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256${}${}${}".format(
        iterations,
        base64.b64encode(salt).decode("utf-8"),
        base64.b64encode(digest).decode("utf-8"),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iter_s, salt_b64, hash_b64 = str(stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_s)
        salt = base64.b64decode(salt_b64.encode("utf-8"))
        expected = base64.b64decode(hash_b64.encode("utf-8"))
        candidate = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt, iterations)
        return hmac.compare_digest(candidate, expected)
    except Exception:
        return False
