from pathlib import Path
import json
from app.services.file_transaction import transactional, atomic_write_text
from app.services.storage import get_writable_data_dir

DEFAULTS = {
    "document_flags": {"freight": True, "estimate_threshold": 5000.0},
    "trip": 190,
    "fuel": 20,
    "labor": 190,
    "crew_labor": 250,
    "tax": 7.75,
    "default_terms": "Due on Receipt",
    "billing_terms": [
        "Due on Receipt",
        "100% Materials Deposit/Remainder Upon Complete",
        "Net 5",
        "Net 10",
        "Net 15",
        "Net 30",
        "Net 60",
        "Net 90"
    ],
    "tax_cities": [
        {
                "city": "No Sales Tax",
                "rate": 0.0
        },
        {
                "city": "Default / San Diego",
                "rate": 7.75
        },
        {
                "city": "San Diego",
                "rate": 7.75
        },
        {
                "city": "Valley Center",
                "rate": 7.75
        },
        {
                "city": "Rancho Cucamonga",
                "rate": 7.75
        },
        {
                "city": "Rancho Mirage",
                "rate": 7.75
        },
        {
                "city": "Escondido",
                "rate": 8.75
        },
        {
                "city": "Carlsbad",
                "rate": 7.75
        },
        {
                "city": "Oceanside",
                "rate": 8.25
        },
        {
                "city": "Vista",
                "rate": 8.25
        },
        {
                "city": "San Marcos",
                "rate": 7.75
        },
        {
                "city": "Encinitas",
                "rate": 7.75
        },
        {
                "city": "Poway",
                "rate": 7.75
        },
        {
                "city": "El Cajon",
                "rate": 8.25
        },
        {
                "city": "La Mesa",
                "rate": 8.5
        },
        {
                "city": "Chula Vista",
                "rate": 8.75
        },
        {
                "city": "National City",
                "rate": 8.75
        },
        {
                "city": "Imperial Beach",
                "rate": 8.75
        },
        {
                "city": "Temecula",
                "rate": 8.75
        },
        {
                "city": "Murrieta",
                "rate": 8.75
        },
        {
                "city": "Riverside",
                "rate": 8.75
        },
        {
                "city": "Irvine",
                "rate": 7.75
        },
        {
                "city": "Los Angeles",
                "rate": 9.5
        }
]
}

class PricingStore:
    def __init__(self, project_root):
        self.path = get_writable_data_dir(project_root) / "pricing.json"
        self._ensure()

    def _ensure(self):
        if not self.path.exists():
            self.save(DEFAULTS)

    def load(self):
        data = json.loads(self.path.read_text())
        if not isinstance(data, dict):
            data = {}
        for key, value in DEFAULTS.items():
            data.setdefault(key, value)
        old_cities = ["No Sales Tax", "Default / San Diego", "San Diego", "Escondido"]
        saved_cities = data.get("tax_cities")
        if not isinstance(saved_cities, list):
            data["tax_cities"] = [dict(row) for row in DEFAULTS["tax_cities"]]
        elif (len(saved_cities) == 4
                and [x.get("city") for x in saved_cities if isinstance(x, dict)] == old_cities):
            # Legacy seeded defaults, not a full city list. Read-only fallback;
            # don't rewrite or destroy the persisted pricing file.
            data["tax_cities"] = [*saved_cities, *(dict(x) for x in DEFAULTS["tax_cities"] if x["city"] not in old_cities)]
        # CDTFA, effective October 1, 2026. Preserve office-specific rates and exemptions.
        existing = {str(row.get("city", "")).strip().casefold() for row in data["tax_cities"] if isinstance(row,dict)}
        report_cities = {"Valley Center", "San Diego", "Escondido", "Carlsbad", "Encinitas", "Rancho Cucamonga", "Rancho Mirage"}
        data["tax_cities"] = [*data["tax_cities"], *(dict(row) for row in DEFAULTS["tax_cities"]
                              if row["city"] in report_cities and row["city"].casefold() not in existing)]
        return data

    @transactional
    def save(self, data):
        current = self.load() if self.path.exists() else dict(DEFAULTS)
        if isinstance(data, dict):
            if "document_flags" in data:
                data = dict(data, document_flags={**current["document_flags"], **data["document_flags"]})
            current.update(data)
        atomic_write_text(self.path, json.dumps(current, indent=2))
