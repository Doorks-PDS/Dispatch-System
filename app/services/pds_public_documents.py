"""Reviewed external references for public storefront part details.

This module reads only the fixed, release-reviewed publication manifest. It
never opens the private technical library, accepts a URL from a request, fetches
a remote document, or publishes staff uploads. Catalog visibility is checked by
the caller before a manufacturer/part-number pair reaches this lookup.
"""
from __future__ import annotations

from datetime import date
import ipaddress
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


MANIFEST_NAME = 'pds_public_documents_604.json'
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_DOCUMENTS = 5
TYPE_LABELS = {
    'installation_manual': 'Installation manual',
    'instruction_sheet': 'Instructions',
    'user_manual': 'User manual',
    'service_manual': 'Service manual',
    'parts_breakdown': 'Parts breakdown',
    'wiring_diagram': 'Wiring diagram',
    'template': 'Installation template',
    'datasheet': 'Product specifications',
    'technical_catalog': 'Catalog',
}
RELATION_LABELS = {
    'exact_part': 'Part reference',
    'system_manual': 'System manual — check model',
    'family_reference': 'Product family reference',
}
TYPE_ORDER = {name: index for index, name in enumerate(TYPE_LABELS)}
RELATION_ORDER = {'exact_part': 0, 'system_manual': 1, 'family_reference': 2}


def _text(value, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        return None
    value = ' '.join(value.split())
    return value if value or not required else None


def _key(manufacturer, number):
    manufacturer = _text(manufacturer, 140, required=True)
    number = _text(number, 120, required=True)
    if manufacturer is None or number is None:
        return None
    # Preserve punctuation, variant suffixes, handing and spaces within SKUs.
    # No prefix, substring, catalog-family or cross-manufacturer guessing.
    return manufacturer.casefold(), number.casefold()


def _host(value):
    if not isinstance(value, str) or value != value.lower() or len(value) > 253:
        return False
    if not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}', value):
        return False
    try:
        ipaddress.ip_address(value)
        return False
    except ValueError:
        return True


def _url(value, approved_hosts):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048:
        return None
    if any(c.isspace() or ord(c) < 32 for c in value) or '\\' in value:
        return None
    if any(ord(c) < 32 for c in unquote(value)):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or not parsed.hostname or
                parsed.hostname not in approved_hosts or parsed.username or parsed.password or
                parsed.port not in (None, 443) or parsed.query or parsed.fragment):
            return None
    except ValueError:
        return None
    return value


def _load_publication(project_root):
    path = Path(project_root) / 'app' / 'resources' / MANIFEST_NAME
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
            return None
        with path.open('rb') as source:
            blob = source.read(MAX_MANIFEST_BYTES + 1)
        if len(blob) > MAX_MANIFEST_BYTES:
            return None
        value = json.loads(blob.decode('utf-8'))
        if (not isinstance(value, dict) or type(value.get('schema_version')) is not int or value.get('schema_version') != 1 or
                not isinstance(value.get('approved_source_hosts'), list) or
                not isinstance(value.get('documents'), list) or
                not isinstance(value.get('links'), list) or
                len(value['documents']) > 5000 or len(value['links']) > 20000):
            return None
        if not value['approved_source_hosts'] or not all(_host(x) for x in value['approved_source_hosts']):
            return None
        return value
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
        return None


def _document(row, hosts):
    if not isinstance(row, dict) or row.get('public_reviewed') is not True:
        return None
    identifier = row.get('id')
    if not isinstance(identifier, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', identifier):
        return None
    title = _text(row.get('title'), 240, required=True)
    manufacturer = _text(row.get('manufacturer'), 140, required=True)
    kind = row.get('document_type')
    url = _url(row.get('source_url'), hosts)
    count = row.get('page_count')
    checked = row.get('checked_date')
    if (title is None or manufacturer is None or not isinstance(kind, str) or kind not in TYPE_LABELS or not url or
            isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 5000 or
            not isinstance(checked, str)):
        return None
    try:
        if date.fromisoformat(checked).isoformat() != checked:
            return None
    except ValueError:
        return None
    revision = _text(row.get('revision', ''), 80)
    published = _text(row.get('publication_date', ''), 80)
    if revision is None or published is None:
        return None
    # An explicit allowlist prevents accidental private fields from reaching
    # this API even if an editor puts them in a reviewed source record.
    return {'id': identifier, 'title': title, 'manufacturer': manufacturer,
            'document_type': kind, 'type_label': TYPE_LABELS[kind],
            'source_url': url, 'revision': revision, 'publication_date': published,
            'page_count': count}


def documents_for_part(project_root, manufacturer, number):
    """Return at most five safe cards; unavailable data never breaks checkout."""
    identity = _key(manufacturer, number)
    publication = _load_publication(project_root)
    if publication is None:
        return {'documents': [], 'available': False}
    if identity is None:
        return {'documents': [], 'available': True}
    hosts = set(publication['approved_source_hosts'])
    documents, duplicates = {}, set()
    for raw in publication['documents']:
        item = _document(raw, hosts)
        if item is None:
            continue
        if item['id'] in documents:
            duplicates.add(item['id'])
        else:
            documents[item['id']] = item
    for identifier in duplicates:
        documents.pop(identifier, None)
    matches = []
    for link in publication['links']:
        if not isinstance(link, dict) or _key(link.get('manufacturer'), link.get('part_number')) != identity:
            continue
        identifier = link.get('document_id')
        if not isinstance(identifier, str):
            continue
        item = documents.get(identifier)
        relation = link.get('relation')
        pages = link.get('pages')
        note = _text(link.get('applicability', ''), 500)
        if (item is None or not isinstance(relation, str) or relation not in RELATION_LABELS or note is None or
                not isinstance(pages, list) or not pages or len(pages) > 20 or
                any(isinstance(page, bool) or not isinstance(page, int) or
                    not 1 <= page <= item['page_count'] for page in pages)):
            continue
        pages = sorted(set(pages))
        matches.append({**{key: value for key, value in item.items() if key != 'page_count'},
                        'source_url': item['source_url'] + '#page=' + str(pages[0]),
                        'relation': relation, 'relation_label': RELATION_LABELS[relation],
                        'pages': pages, 'applicability': note})
    matches.sort(key=lambda item: (RELATION_ORDER[item['relation']],
                                  TYPE_ORDER[item['document_type']], item['title'].casefold(), item['id']))
    # A single PDF may have several reviewed evidence links. Show its most
    # specific match once instead of repeating it in the small part dialog.
    output, seen = [], set()
    for item in matches:
        if item['id'] in seen:
            continue
        seen.add(item['id'])
        output.append(item)
        if len(output) == MAX_DOCUMENTS:
            break
    return {'documents': output, 'available': True}
