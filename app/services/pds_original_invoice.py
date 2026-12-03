"""Retire the one original PDS invoice identified by the office for 6.54."""
import json
from app.services.file_transaction import atomic_write_text, file_transaction

NUMBER = "JS00001"
FILENAME = NUMBER + ".pdf"
IDENTITY = dict(type="invoice", filename=FILENAME, number=NUMBER,
                job_id="53dfdf190d1a401fb99d469b4f32f8b7", job_number="0326-5",
                customer="Enlightened Skin Care, LLC", created_at="2026-03-13T19:32:55.013960+00:00")


def retire(documents, calendar):
    folder = documents.index_path.parent / "pds_retired_documents" / NUMBER
    marker = folder / "completed.json"
    # A deployment may start multiple workers or restart in the middle of the move.
    with file_transaction(documents.index_path), file_transaction(calendar.path):
        if marker.exists():
            return
        index = json.loads(documents.index_path.read_text())
        matches = [r for r in index["items"] if r.get("filename") == FILENAME or r.get("number") == NUMBER]
        backup = folder / "document.json"
        if matches and (len(matches) != 1 or any(matches[0].get(k) != v for k,v in IDENTITY.items())):
            return
        if not matches and not backup.is_file():
            return
        if matches:
            folder.mkdir(parents=True, exist_ok=True)
            if backup.exists() and json.loads(backup.read_text()) != matches[0]:
                return
            if not backup.exists():
                atomic_write_text(backup,json.dumps(matches[0],indent=2))
            pdf = documents.dir / FILENAME
            if pdf.exists():
                if (folder / FILENAME).exists():
                    return
                pdf.replace(folder / FILENAME)
            index["items"].remove(matches[0])
            atomic_write_text(documents.index_path,json.dumps(index,indent=2))
        # Clear the verified ticket's exact reference. Other job and accounting
        # records, including historical send/payment receipts, keep their identity.
        jobs = json.loads(calendar.path.read_text())
        for job in jobs["jobs"]:
            if job.get("id") == IDENTITY["job_id"] and job.get("job_number") == IDENTITY["job_number"] and job.get("invoice_number") == NUMBER:
                job["invoice_number"] = ""
                atomic_write_text(calendar.path,json.dumps(jobs,indent=2))
                break
        atomic_write_text(marker,json.dumps({"retired": NUMBER}))
