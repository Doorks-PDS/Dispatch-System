"""Rebuild deterministic, compressed runtime packs from the authored reference sources."""
from collections import defaultdict
from pathlib import Path
import gzip
import json

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "app/knowledge"
FAMILIES = {
    "intake": "Reception / Intake / Service call", "completion": "Field service / Closeout / Completion",
    "recommendation": "Field service / Closeout / Recommendation", "email": "Business / Delivery / Approval",
    "invoice": "Business / Billing / Completed work", "callback": "Reception / Routing / Callback",
    "crew": "Dispatch / Board / Crew notes", "estimate": "Business / Estimates / Scope",
    "voice": "Dialogue / Conversation / Dictation",
}


def pack():
    books = defaultdict(list)
    lenses = defaultdict(list)
    cases = defaultdict(list)
    sources = json.loads((SOURCE / "research.json").read_text())
    for line in (SOURCE / "lenses.tsv").read_text().splitlines():
        kind, *rest = line.split("|")
        lenses[kind].append(rest)
    for line in (ROOT / "tests/moses_authored_cases.tsv").read_text().splitlines():
        family, first, second = line.split("\t")
        cases[FAMILIES[family]].append([first, second])
    for line in (SOURCE / "workflows.tsv").read_text().splitlines():
        path, example, guidance, evidence, related = line.split("|")
        root = path.split(" / ")[0]
        books[root].append(dict(path=path, example=example, guidance=guidance, evidence=evidence,
                                related=related, source=sources.get(path), cases=cases.get(path, [])))
    paths = [chapter["path"] for chapters in books.values() for chapter in chapters]
    out = SOURCE / "packs"
    out.mkdir(exist_ok=True)
    for name, chapters in books.items():
        for chapter in chapters:
            assert any(p == chapter["related"] or p.startswith(chapter["related"]+" / ") for p in paths), chapter
        # Common conditions and intents are factored once. Each (chapter, condition, intent)
        # has a stable address and expands to a concrete three-turn practice conversation.
        data = dict(root=name, chapters=chapters, **lenses)
        filename = out / (name.lower().replace(" ", "-") + ".json.gz")
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        filename.write_bytes(gzip.compress(raw, mtime=0))


if __name__ == "__main__":
    pack()
