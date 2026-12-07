from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.services.file_transaction import atomic_write_text, transactional
from app.services.storage import bootstrap_data_file


class SharedSettingsStore:
    sections = ("rollup_profiles", "pto_bank", "ot_bank", "pto_accrual_rates")

    def __init__(self, project_root: Path):
        self.path = bootstrap_data_file(Path(project_root), "shared_settings.json")

    @transactional
    def get_all(self):
        data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"version": 1}
        for key in (*self.sections, "payroll_history"):
            data.setdefault(key, {})
        return data

    @transactional
    def change(self, edit):
        data = self.get_all()
        edit(data)
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        atomic_write_text(self.path, json.dumps(data, indent=2, ensure_ascii=False))
        return data

    def update_all(self, payload):
        return self.change(lambda data: data.update({k: v for k, v in payload.items()
                                                    if k in self.sections and isinstance(v, dict)}))

    def update_section(self, section, payload):
        if section not in self.sections or not isinstance(payload, dict):
            raise ValueError("Invalid settings section")
        return self.update_all({section: payload})
