"""Index manufacturer links weekly. A PDF stays on its publisher's server."""
import json
import logging
import os
import re
import threading
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote_plus, urljoin, urlsplit, urlunsplit

import httpx

from app.services.file_transaction import atomic_write_text, file_transaction

DIRECTORIES = {
    **{"BEA " + label: f"https://us.beasensors.com/en/product/{slug}/downloads/"
       for label, slug in [("BR3-X", "br3-x"), ("IXIO-DT1", "ixio-dt1"), ("LZR-MICROSCAN", "lzr-microscan"),
                           ("LZR-WIDESCAN", "lzr-widescan"), ("Restroom Kit", "restroom-kit")]},
    "Record": "https://www.recorddoors.com/us/en/resources/downloads",
    "Command Access MLRK1-AR": "https://www.commandaccess.com/distributors/mlrk1-ar/",
    "Command Access MLRK1-JAC12": "https://www.commandaccess.com/distributors/mlrk1-jac12/",
}
WEEK = 7 * 86400


class DocumentLinks(HTMLParser):
    def __init__(self, directory, page):
        super().__init__(convert_charrefs=True)
        self.directory, self.page, self.rows = directory, page, {}

    def handle_starttag(self, tag, attrs):
        if tag != "a" or len(self.rows) >= 100:
            return
        href = dict(attrs).get("href")
        if not href:
            return
        try:
            url = urlsplit(urljoin(self.page, href))
            hosts = {urlsplit(self.page).netloc}
            if self.page.startswith("https://www.commandaccess.com/"):
                hosts.add("commandaccess.cdn.prismic.io")
            if (url.scheme != "https" or url.netloc.lower() not in hosts
                    or not url.path.lower().endswith(".pdf") or len(url.geturl()) > 1500):
                return
            target = urlunsplit((url.scheme, url.netloc, url.path, url.query, ""))
        except ValueError:
            return
        name = re.sub(r"[-_]+", " ", unquote_plus(url.path.rsplit("/", 1)[-1][:-4])).strip()
        name = re.sub(r"^[a-f0-9]{8} [a-f0-9]{4} [a-f0-9]{4} [a-f0-9]{4} [a-f0-9]{12} ", "", name, flags=re.I)
        self.rows[target] = {"title": name[:200], "url": target, "directory": self.directory}


def fetch(page):
    with httpx.stream("GET", page, timeout=10, headers={"User-Agent": "PDS-Technical-Library/1.0"}) as response:
        response.raise_for_status()
        data = bytearray()
        for block in response.iter_bytes():
            data.extend(block)
            if len(data) > 2_500_000:
                raise ValueError("Directory too large")
        return data.decode("utf-8", "replace")


def read(directory):
    path = Path(directory) / "pds_weekly_manual_links.json"
    return json.loads(path.read_text()) if path.exists() else {}


def scan(directory, now=None, loader=fetch):
    path = Path(directory) / "pds_weekly_manual_links.json"
    now = int(time.time() if now is None else now)
    with file_transaction(path):
        old = read(directory)
        if now < old.get("due", 0):
            return old
        rows = {r["url"]: r for r in old.get("items", [])}
        checked = []
        for label, page in DIRECTORIES.items():
            try:
                parser = DocumentLinks(label, page)
                parser.feed(loader(page))
                if not parser.rows:
                    continue
                rows = {url: row for url, row in rows.items() if row["directory"] != label}
                rows.update(parser.rows)
                checked.append(label)
            except (OSError, httpx.HTTPError, ValueError):
                continue
        state = {"checked_at": now, "due": now + (WEEK if checked else 86400),
                 "checked": checked, "total_sources": len(DIRECTORIES), "items": list(rows.values())[:800]}
        atomic_write_text(path, json.dumps(state, ensure_ascii=False, separators=(",", ":")))
        logging.getLogger("uvicorn.error").info("Technical Library weekly scan: %d/%d directories checked, %d unique links",
                                                len(checked), len(DIRECTORIES), len(state["items"]))
        return state


def search(directory, query="", offset=0, limit=30):
    state = read(directory)
    terms = query.casefold().split()
    hits = [row for row in state.get("items", []) if all(t in (row["directory"]+" "+row["title"]).casefold() for t in terms)]
    return {"items": hits[offset:offset+limit], "total": len(hits), "checked_at": state.get("checked_at"),
            "checked": state.get("checked", []), "total_sources": len(DIRECTORIES)}


class WeeklyWorker:
    def __init__(self, directory):
        self.directory = directory
        self.stop_event = threading.Event()

    def start(self):
        if os.getenv("PDS_WEEKLY_TECHNICAL_SCAN", os.getenv("RENDER", "false")).lower() == "true":
            self.stop_event.clear()
            threading.Thread(target=self.run, daemon=True, name="pds-manual-watch").start()

    def run(self):
        while not self.stop_event.is_set():
            try:
                scan(self.directory)
            except (OSError, ValueError):
                logging.getLogger("uvicorn.error").exception("Technical Library scan unavailable")
            self.stop_event.wait(3600)

    def stop(self):
        self.stop_event.set()


def knowledge_rows(directory, query):
    words = set(re.findall(r"[a-z0-9-]{3,}", query.casefold())) - {"the", "for", "what", "find", "this", "manual", "with"}
    if not words:
        return []
    ranked = []
    for row in read(directory).get("items", []):
        name = (row["title"]+" "+row["directory"]).casefold()
        score = sum(w in name for w in words)
        if score:
            ranked.append((score, row))
    ranked.sort(key=lambda pair: -pair[0])
    return [dict(bin="Technical Library / Manufacturer documents / Weekly discoveries", situation=row["title"],
                 guidance="Publisher discovery from "+row["directory"]+". Confirm the model and revision in the document.",
                 source=row["url"], kind="Manufacturer discovery") for _,row in ranked[:6]]
