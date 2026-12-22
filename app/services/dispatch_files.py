"""Read common office attachments and structured ServiceChannel PDF exports."""
import csv
from datetime import datetime
from io import BytesIO, StringIO
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree

from fastapi import HTTPException
from pypdf import PdfReader
from app.services.outlook_intake import html_text

TEXT = {".txt", ".md", ".csv", ".tsv", ".html", ".htm"}
OFFICE = {".docx", ".xlsx", ".odt", ".ods", ".pptx", ".odp"}
MIME = {"application/vnd.oasis.opendocument.text":".odt",
        "application/vnd.oasis.opendocument.spreadsheet":".ods",
        "application/vnd.oasis.opendocument.presentation":".odp",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation":".pptx","application/pdf":".pdf","image/jpeg":".jpg","image/png":".png","image/webp":".webp",
        "message/rfc822":".eml","application/vnd.ms-outlook":".msg","text/plain":".txt",
        "text/csv":".csv","text/html":".html",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document":".docx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":".xlsx"}


def file_kind(filename, mime, raw):
    if raw[:1024].lstrip().startswith(b"%PDF-"):
        return ".pdf"
    return Path(filename).suffix.lower() or MIME.get((mime or "").partition(";")[0].lower())


def office_text(raw, suffix, *, structured=False):
    if suffix in TEXT:
        encoding = "utf-16" if raw.startswith((b"\xff\xfe",b"\xfe\xff")) else "utf-8-sig"
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            text = raw.decode("cp1252",errors="replace")
        return html_text(text,structured=structured) if suffix in {".html",".htm"} else text
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 24*1024*1024:
                raise HTTPException(413,"This Office document is too large to read.")
            if suffix == ".docx":
                root = ElementTree.fromstring(archive.read("word/document.xml"))
                if structured:
                    # Preserve Word table cells without turning unrelated paragraphs into columns.
                    lines = []
                    def read_blocks(block):
                        for child in block:
                            if child.tag.endswith("}tr"):
                                lines.append("\t".join("".join(t.text or "" for t in cell.iterfind(".//{*}t"))
                                                       for cell in child if cell.tag.endswith("}tc")))
                            elif child.tag.endswith("}p"):
                                lines.append("".join(t.text or "" for t in child.iterfind(".//{*}t")))
                            else:
                                read_blocks(child)
                    read_blocks(root)
                    return "\n".join(lines)
                return "\n".join("".join(t.text or "" for t in p.iterfind(".//{*}t"))
                                 for p in root.iterfind(".//{*}p"))
            if suffix in {".odt", ".odp", ".ods"}:
                root = ElementTree.fromstring(archive.read("content.xml"))
                if suffix == ".ods":
                    return "\n".join("\t".join(" ".join(cell.itertext()).strip()
                        for cell in row if cell.tag.endswith("}table-cell"))
                        for row in root.iterfind(".//{*}table-row"))
                return "\n".join("".join(p.itertext()) for p in root.iter()
                                 if p.tag.rsplit("}", 1)[-1] in {"p", "h"})
            if suffix == ".pptx":
                slides = sorted((n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                                key=lambda n: int(re.search(r"(\d+)\.xml$", n)[1]))
                return "\n".join("".join(t.text or "" for t in p.iterfind(".//{*}t"))
                                 for slide in slides for p in ElementTree.fromstring(archive.read(slide)).iterfind(".//{*}p"))
            from openpyxl import load_workbook
            book = load_workbook(BytesIO(raw),read_only=True,data_only=True)
            try:
                lines, length = [], 0
                for sheet in book:
                    lines.append(sheet.title)
                    if (sheet.max_row or 0)*(sheet.max_column or 0)>100000:
                        raise HTTPException(413,"Choose a smaller worksheet.")
                    for row in sheet.values:
                        line = "\t".join("" if value is None else str(value) for value in row).rstrip()
                        length += len(line)+1
                        if length>30000:raise HTTPException(413,"Choose a smaller worksheet.")
                        lines.append(line)
                return "\n".join(lines)
            finally:
                book.close()
    except (BadZipFile,KeyError,IndexError,TypeError,RuntimeError,ValueError,OSError,ElementTree.ParseError) as exc:
        raise HTTPException(422,"This Office file could not be read. Export a PDF and try again.") from exc


def intake_table(text, suffix):
    """Give the intake reader labelled values from one request without merging worksheet jobs."""
    names={"customer","customer name","company","jobsite address","site address","service address","site contact",
           "site contact name","contact name","phone","contact phone","requested work","scope","work order","po","po number"}
    delimiter="," if suffix==".csv" else "\t"
    try:
        rows=[[v.strip() for v in row] for row in csv.reader(StringIO(text),delimiter=delimiter) if len(row)>1]
    except csv.Error:
        return text
    if not rows:
        return text
    if all(len(row)==2 and row[0].casefold().rstrip(":") in names for row in rows):
        return "\n".join(row[0].rstrip(":")+": "+row[1] for row in rows)
    if len(rows)==2 and sum(v.casefold() in names for v in rows[0])>=2:
        return "\n".join(k+": "+v for k,v in zip(*rows) if k.casefold() in names and v)
    return text


def service_request(raw, *, customer_orders=False):
    try:
        reader=PdfReader(BytesIO(raw))
        if reader.is_encrypted or len(reader.pages)>24:
            return None
        text="\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:
        return None  # The existing PDF reader can also handle image-only pages.
    if customer_orders:
        from app.services.pds_dispatch_scope import labeled_customer_order
        order=labeled_customer_order(text)
        if order:return order
    if "servicechannel" not in text.casefold() or text.count("Problem Description")!=1:
        return None
    text=re.sub(r"(?m)^\s*\d+\s*/\s*\d+\s*$","",text)
    def capture(pattern):
        match=re.search(pattern,text,re.I|re.M)
        return " ".join(match[1].split()).strip('"') if match else ""
    number=capture(r"^Tracking Number\s*\n\s*(\d+)\b")
    description=capture(r"^Problem Description\s*\n([\s\S]+?)\n\s*View Work Order")
    references = set(re.findall(r"request\s*#\s*(\d+)",text,re.I))
    if not number or not description or references != {number}:
        return None
    fields=dict(po_number=capture(r"^PO#\s*\n\s*([^\n]+)\s*\n\s*Tracking Number") or number,
                job_notes=description,customer=capture(r"Location Details\s*\n\s*Customer\s*\n([^\n]+)"),
                address=capture(r"^Address\s*\n([\s\S]+?)\n\s*Region\b"),
                phone=capture(r"^Phone\s*\n([^\n]+)"),
                caller_name=capture(r"C\s*A\s*L\s*L\s*E\s*R\s*:\s*\n([^\n]+)").rstrip("."))
    date=capture(r"^Scheduled\s*\n([A-Za-z]+ \d{1,2}, \d{4})")
    try:fields["date"]=datetime.strptime(date,"%B %d, %Y").date().isoformat()
    except ValueError:pass
    fields["office_notes"]="\n".join(label+": "+value for label,value in (
        ("Priority",capture(r"^Priority\s*\n([^\n]+)")),("NTE",capture(r"^NTE\s*\n([\d,.]+)")),
        ("Scheduled",capture(r"^Scheduled\s*\n([A-Za-z]+ \d{1,2}, \d{4}\s*\n\s*\d{1,2}:\d{2} [AP]M)"))) if value)
    return fields
