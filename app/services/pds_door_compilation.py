"""Build the PDS opening history from current calendar tickets and saved field forms."""

from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4
import json
import logging
import re

from app.services.file_transaction import atomic_write_text, file_transaction

STREET_WORDS = {
    "street": "st",
    "avenue": "ave",
    "road": "rd",
    "lane": "ln",
    "drive": "dr",
    "boulevard": "blvd",
    "suite": "ste",
    "court": "ct",
    "place": "pl",
}
LOCATION_WORDS = {
    "main": "front",
    "back": "rear",
    "entrances": "entrance",
    "doors": "door",
    "entries": "entry",
    "openings": "opening",
    "suite": "ste",
    "number": "no",
}
GENERIC = {"door", "opening", "entry", "entrance", "the"}
UNKNOWN = {"", "other", "unknown", "na", "n a", "unspecified", "none", "multiple", "various"}
DIRECTIONS = {"front", "rear", "patio", "side"}
TYPES = {
    "automatic": "automatic",
    "automatic door": "automatic",
    "auto door": "automatic",
    "storefront": "storefront",
    "store front": "storefront",
    "storefront door": "storefront",
    "man door": "man door",
    "personnel door": "man door",
    "roll up": "roll up",
    "rollup": "roll up",
    "roll up door": "roll up",
    "rolling steel door": "roll up",
    "herculite": "herculite",
    "herculite door": "herculite",
    "glass": "glass",
    "glass door": "glass",
    "roll swing gate": "roll swing gate",
}


def text(value):
    return str(value or "").strip()


def words(value):
    return re.findall(r"[a-z0-9]+", text(value).casefold().replace("#", " no "))


def address_key(value):
    return " ".join(STREET_WORDS.get(w, w) for w in words(text(value).replace("#", " ste ")))


def opening_key(value):
    tokens = [LOCATION_WORDS.get(w, w) for w in words(value)]
    if len(set(tokens) & DIRECTIONS) > 1 or any(
        w in tokens for w in ("and", "multiple", "various", "both")
    ):
        return ""
    if re.search(
        r"\b(?:\d+|several|many)\s+(?:door(?:s| openings)|openings|entrances)\b", text(value), re.I
    ):
        return ""
    key = " ".join(w for w in tokens if w not in GENERIC)
    key = re.sub(r"\bno (?=\d)", "", key)
    return "" if key in UNKNOWN else key


def type_key(value):
    key = " ".join(words(value))
    return "" if key in UNKNOWN else TYPES.get(key, key)


# Infer from an unstructured job only when a single location and type are explicit.
TYPE_PATTERN = re.compile(
    r"\b(rolling steel door|roll[ -]?up(?: door)?|automatic door|auto door|"
    r"store[ -]?front(?: door)?|herculite(?: door)?|man door|glass door)s?\b",
    re.I,
)
LANDMARK = re.compile(r"\b(front|main|back|rear|side|patio)\b", re.I)
QUALIFIER = re.compile(
    r"\b(?:north|south|east|west|left|right|upper|lower|inside|outside|inner|outer|"
    r"building|bldg|floor|unit|suite|ste|dock|bay|pair|set|two|multiple|both|\d+)\b|#",
    re.I,
)


def infer_scope(notes, known_type=""):
    notes = text(notes)
    landmarks = {opening_key(hit) for hit in LANDMARK.findall(notes)}
    types = {type_key(hit) for hit in TYPE_PATTERN.findall(notes)}
    if type_key(known_type):
        types.add(type_key(known_type))
    if len(landmarks) != 1 or len(types) != 1 or QUALIFIER.search(notes):
        return "", ""
    landmark = next(iter(landmarks))
    ordinary = re.sub(TYPE_PATTERN, "door", notes)
    if not re.search(
        r"\b(?:front|main|back|rear|side|patio)\s+(?:door|entrance|entry|opening)s?\b", ordinary, re.I
    ):
        return "", ""
    return landmark.title() + " entrance", next(iter(types)).title()


def sources(job):
    forms = [f for f in job.get("completion_forms") or () if isinstance(f, dict)]
    for f in forms:
        if not f.get("id") or f.get("door_record_mode") == "skip":
            continue
        lead = (
            f.get("form_kind", "recommendation" if job.get("kind") == "sales_lead" else "completion")
            == "recommendation"
        )
        kind = "recommendation_form" if lead else "completion_form"
        loc, typ = text(f.get("door_location")), text(f.get("door_type"))
        if not loc or not type_key(typ):
            inferred_loc, inferred_type = infer_scope(
                f.get("tech_notes") or f.get("recommendations"), typ
            )
            loc = loc or inferred_loc
            typ = typ if type_key(typ) else inferred_type
        yield loc, typ, dict(
            manual_mode=f.get("door_record_mode") in {"existing", "new"},
            source_key=f'{kind}:{job["id"]}:{f["id"]}',
            source_type=kind,
            completion_form_id=f["id"],
            date=text(f.get("form_date") or f.get("date")),
            technician=text(f.get("technician_name")),
            summary=text(f.get("recommendations") if lead else f.get("tech_notes")),
            parts_used=text(f.get("parts_required") if lead else f.get("parts_used")),
            recommendations=text(f.get("recommendations") or f.get("additional_recommendations")),
            ready_to_quote=bool(f.get("ready_to_quote")),
        )
    if not forms:
        notes = text(job.get("description") or job.get("job_notes"))
        loc, typ = infer_scope(notes)
        yield text(job.get("door_location")) or loc, text(job.get("door_type")) or typ, dict(
            source_key="job_scope:" + job["id"],
            source_type="job_scope",
            date=text(job.get("date")),
            summary=notes,
            technician="",
            parts_used="",
            recommendations="",
            ready_to_quote=False,
        )


def file_signature(path):
    s = path.stat()
    return [s.st_ino, s.st_size, s.st_mtime_ns]


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def remember_removed_sources(store, record):
    keys = [h.get("source_key") for h in record.get("history", []) if h.get("source_key")]
    if keys:
        path = store.path.with_name("door_history_omissions.json")
        existing = set(read_json(path, []))
        atomic_write_text(path, json.dumps(sorted(existing.union(keys))))


class DoorCompiler:
    """Run independently of dispatch reads and serialize with ordinary door edits."""

    def __init__(self, calendar, doors):
        self.calendar = calendar
        self.doors = doors
        self.report = doors.path.with_name("door_compilation.json")
        self.wake = Event()
        self.stopped = Event()
        self.thread = None

    def start(self):
        self.stopped.clear()
        self.thread = Thread(target=self._run, name="pds-door-history", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopped.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=3)

    def _run(self):
        while not self.stopped.is_set():
            self.wake.clear()
            try:
                self.refresh()
            except (OSError, TypeError, ValueError, KeyError):
                logging.getLogger(__name__).exception("Door history refresh failed")
            self.wake.wait(45)

    def status(self, offset=0):
        report = read_json(self.report, {})
        review = report.get("review", [])
        pending = report.get("inputs") != [
            file_signature(self.calendar.path),
            file_signature(self.doors.path),
        ]
        return dict(
            updated=report.get("updated"),
            pending=pending,
            current_jobs=report.get("current_jobs", 0),
            linked=report.get("linked", 0),
            review_count=len(review),
            review=review[offset : offset + 40],
            offset=offset,
        )

    def refresh(self):
        with file_transaction(self.report):
            snapshot = file_signature(self.calendar.path)
            prior = read_json(self.report, {})
            if prior.get("inputs") == [snapshot, file_signature(self.doors.path)]:
                return
            # CalendarStore replaces the entire JSON atomically. The next cycle picks up concurrent edits.
            data = read_json(self.calendar.path, None)
            if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                raise ValueError("Calendar jobs unavailable")
            jobs = [
                j
                for j in data["jobs"]
                if isinstance(j, dict)
                and j.get("id")
                and not text(j.get("source")).upper().startswith("LEGACY")
            ]
            with file_transaction(self.doors.path):
                rows = self.doors.load()
                omissions = set(read_json(self.doors.path.with_name("door_history_omissions.json"), []))
                updated = datetime.now(timezone.utc).isoformat()
                result = compile_openings(rows, jobs, omissions, updated)
                if result.pop("changed"):
                    self.doors.save(rows)
                result.update(updated=updated, inputs=[snapshot, file_signature(self.doors.path)])
                atomic_write_text(self.report, json.dumps(result, separators=(",", ":")))


def compile_openings(rows, jobs, omissions, now):
    for row in rows:
        if (
            not isinstance(row, dict)
            or not row.get("id")
            or any(not isinstance(h, dict) for h in row.get("history", []))
        ):
            raise ValueError("A saved Door Record has unreadable history.")
    accounts = defaultdict(set)
    for row in [*jobs, *rows]:
        if row.get("customer_id"):
            accounts[tuple(words(row.get("customer")))].add(row["customer_id"])

    def account(row):
        name = tuple(words(row.get("customer")))
        possible = accounts[name]
        return row.get("customer_id") or (
            next(iter(possible))
            if len(possible) == 1
            else ("name", name) if name and not possible else None
        )

    def site(row, typ):
        return account(row), address_key(row.get("address")), type_key(typ)

    inputs = [(job, loc, typ, entry) for job in jobs for loc, typ, entry in sources(job)]
    exact_rows = defaultdict(list)
    location_names = defaultdict(set)
    fixed_names = defaultdict(set)
    needs_type = set()
    manual = set()
    manual_forms = set()
    old_entries = {}
    for row in rows:
        identity = site(row, row.get("door_type"))
        location = opening_key(row.get("door_location") or row.get("door_id"))
        fixed = (
            not row.get("compiled_opening")
            or row.get("photos")
            or any(not h.get("compiled") for h in row.get("history", []))
        )
        if location:
            exact_rows[identity, location].append(row)
            if fixed and not identity[2]:
                needs_type.add((identity[:2], location))
            if fixed:
                location_names[identity].add(location)
                fixed_names[identity].add(location)
        for entry in row.get("history", []):
            key = entry.get("source_key")
            if entry.get("compiled"):
                old_entries[key] = entry
            else:
                manual.add(key)
                if entry.get("job_id") and entry.get("completion_form_id"):
                    manual_forms.add((entry["job_id"], entry["completion_form_id"]))
    for job, loc, typ, entry in inputs:
        key = opening_key(loc)
        if key and entry["source_key"] not in omissions:
            location_names[site(job, typ)].add(key)
    # Index each location qualifier. Numbered openings remain distinct.
    by_anchor = defaultdict(set)
    for identity, names in location_names.items():
        for name in names:
            for token in set(name.split()):
                by_anchor[identity, token].add(name)
    ambiguous_cache = {}

    def ambiguous(identity, name):
        lookup = (identity, name)
        if lookup not in ambiguous_cache:
            tokens = set(name.split())
            # A more detailed name conflicts with a generic incoming opening. A
            # less detailed manual opening needs review before we create a sibling.
            nearby = min((by_anchor[identity, word] for word in tokens), key=len)
            more = any(tokens < set(other.split()) for other in nearby)
            less = not exact_rows[lookup] and any(
                set(other.split()) < tokens for other in fixed_names[identity]
            )
            ambiguous_cache[lookup] = more or less
        return ambiguous_cache[lookup]

    selected = defaultdict(list)
    review = []
    changed = False
    linked = 0
    for job, loc, typ, entry in inputs:
        source = entry["source_key"]
        manual_mode = entry.pop("manual_mode", False)
        if source in manual or (job["id"], entry.get("completion_form_id")) in manual_forms:
            linked += 1
            continue
        if source in omissions:
            continue
        identity = site(job, typ)
        loc_key = opening_key(loc)
        reason = ""
        if manual_mode:
            reason = "A technician selected a manual link. Check the opening on this form."
        elif not all(identity) or not loc_key or identity[1] in UNKNOWN | {"tbd"}:
            reason = "Needs a unique customer, service address, opening location and door type."
        else:
            exact = exact_rows[identity, loc_key]
            if len(exact) > 1 or ambiguous(identity, loc_key) or (identity[:2], loc_key) in needs_type:
                reason = (
                    "More than one opening is possible. Check the door label or location on the source."
                )
        if reason:
            review.append(
                dict(
                    job_id=job["id"],
                    job_number=job.get("job_number"),
                    customer=job.get("customer"),
                    address=job.get("address"),
                    location=loc,
                    reason=reason,
                )
            )
            continue
        if exact:
            target = exact[0]
        else:
            target = dict(
                id=uuid4().hex,
                customer=job.get("customer"),
                customer_id=job.get("customer_id", ""),
                address=job.get("address"),
                door_location=loc,
                door_type=typ,
                compiled_opening=True,
                created_at=now,
                updated_at=now,
                history=[],
            )
            rows.append(target)
            exact.append(target)
            changed = True
        old = old_entries.get(source) or {}
        entry.update(
            id=old.get("id") or uuid4().hex,
            created_at=old.get("created_at") or now,
            compiled=True,
            door_type=typ,
            door_location=loc,
            job_id=job["id"],
            job_number=text(job.get("job_number")),
        )
        selected[target["id"]].append(entry)
        linked += 1

    keep = []
    for row in rows:
        previous = row.get("history", [])
        manual_entries = [e for e in previous if not e.get("compiled")]
        history = manual_entries + sorted(
            selected[row["id"]], key=lambda e: (e["date"], e["source_key"])
        )
        if history != previous:
            row.update(history=history, updated_at=now)
            changed = True
        if not history and row.get("compiled_opening") and not row.get("photos"):
            changed = True
            continue
        if (row.get("compiled_opening") or "compiled_summary" in row) and not manual_entries:
            actual = [e for e in history if e["source_type"] == "completion_form"]
            last = actual[-1] if actual else {}
            latest = history[-1] if history else {}
            summary = dict(
                last_service_date=last.get("date", ""),
                last_technician=last.get("technician", ""),
                job_number=latest.get("job_number", ""),
                work_performed=last.get("summary", ""),
                additional_recommendations=latest.get("recommendations", ""),
                needs_follow_up=bool(latest.get("recommendations") or latest.get("ready_to_quote")),
            )
            previous_summary = row.get("compiled_summary", {})
            managed = {}
            for field, value in summary.items():
                if field not in row or (
                    field in previous_summary and row[field] == previous_summary[field]
                ):
                    row[field] = value
                    managed[field] = value
            if previous_summary != managed:
                row["compiled_summary"] = managed
                changed = True
        keep.append(row)
    rows[:] = keep
    return dict(current_jobs=len(jobs), linked=linked, review=review, changed=changed)
