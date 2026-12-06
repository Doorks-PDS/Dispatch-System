"""Local, cited shortcuts for manufacturer discovery, status tables and project files."""
import re

from app.services import pds_technical_library as library
from app.services.pds_reference_watch import DIRECTORIES, search

# The page numbers below are PDF page indices from the immutable reviewed seed.
TABLES = {"533528d988e2": 20, "7ba3a813a69b": 12, "a9b22f7941f1": 16, "8a3272bbfe9c": 12}
# Match only the descriptive table cell. Adjacent columns can contain service instructions.
DESCRIPTIONS = ("Encoder error", "Stall state", "System error", "Breakout", "Door length error",
                "Invalid mode", "Obstruction after Learn Mode", "Obstruction in Learn Mode", "Obstruction",
                "Motor Drive Failure", "Delayed Egress", "Display door cycle counter", "Invalid Door Type selected")


def controller(request, message):
    message = re.sub(r"\bmc\s*(?:five[ -]+twenty[ -]+one|5[ -]?21)\b", "MC521", message, flags=re.I)
    if not (re.search(r"\bMC521\b", message, re.I) and re.search(r"\b(error|code|fault|display)\b", message, re.I)):
        return None
    library.guard(request)
    code = re.search(r"\bcode\s*(?:is\s+|reads\s+|[:#-]\s*)?([a-z0-9]{2})\b", message, re.I)
    if not code or code[1].lower() in {"on", "is", "of", "in", "at", "do", "my"}:
        code = re.search(r"\b([a-z][0-9]|\d[a-z0-9])\b", message, re.I)
    if not code:
        return "What two characters are on the display? Include whether the label says MC521 or MC521 PRO and whether this is a sliding or swing door. A clear photo of the label and display also works."
    if not re.search(r"\b(swing|swinging|slide|sliding)\b", message, re.I):
        return f"I have display code {code[1]}. Is this a swing or sliding door, and does the label include PRO? The controller families have separate status tables."
    docs, _ = library._state(request)
    for doc, _ in library._model_references(docs.values(), message):
        page = TABLES.get(doc["id"][:12])
        if not page:
            continue
        row = library.page_text(request, doc["id"], [page], for_moses=True)["pages"][0]
        table = re.split(r"status\s+code\s+description", row["text"], maxsplit=1, flags=re.I)
        if len(table) != 2:
            continue
        match = re.search(r"^\s*"+re.escape(code[1])+r"\s+([^\n]+)", table[1], re.I|re.M)
        description = next((label for label in DESCRIPTIONS if match and match[1].casefold().startswith(label.casefold())), None)
        cite = f'[{doc["title"]} · PDF page {page}]({row["citation_url"]})'
        if description:
            return f"**{code[1]}** means **{description.lower()}** in this controller's status table.\n\n{cite}\n\nMatch the manual revision to the equipment label before using it in the job record."
        return f"I could not verify the meaning of **{code[1]}** from this indexed table. Check the exact characters and controller revision against {cite}."
    return "I could not match this controller and door type to a reviewed status table. Share the label or open the Technical Library."


def answer(request, platform, message):
    if platform not in {"pds", "sdc"}:
        return None
    if platform == "sdc":
        from app.services.jesus_quick_files import draft
        made = draft(request, message)
        if made:
            return made
    if re.search(r"\b(send|email|order|purchase|invoice|estimate|quote|approve|pay|schedule)\b", message, re.I):
        return None
    if platform == "pds" and (result := controller(request, message)):
        return result
    query = re.fullmatch(r"(?:find|search|show|browse)\s+(?:the\s+)?(?:weekly|manufacturer)\s+(?:documents|discoveries|manuals)(?:\s+(?:for\s+)?(.+?))?[.!?]*", message.strip(), re.I)
    if not query:
        return None
    term = (query[1] or "").strip()
    results = search(request.app.state.data_dir, term, limit=6)
    links = [f'- [{r["title"]}]({r["url"]}) · {r["directory"]}' for r in results["items"]]
    if not links:
        links = [f"- [{name}]({url})" for name, url in DIRECTORIES.items() if not term or
                 any(t in name.casefold() for t in term.casefold().split())][:6]
        heading = "Publisher directories to check"
    else:
        heading = "Weekly manufacturer discoveries"
    return ("**"+heading+"**\n"+"\n".join(links)+"\n\nCheck the model, revision and document type before linking it to a part."
            if links else "No indexed manufacturer link matched. Try the maker or exact model number.")
