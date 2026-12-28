"""Read-only, source-backed inputs for Moses's editable PDS document drafts.

These helpers never number a document, change a job, save catalog data, or send.
Unknown financial values remain None so an incomplete draft cannot masquerade
as a free line item or a final quote. Catalog discovery does not establish fit.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import HTTPException
from app.services.pds_roles import can_view_prices


def _guard(request):
    if not getattr(request.state, 'auth_user', None):
        raise HTTPException(401, 'Sign in to use Moses')
    if (request.session.get('active_platform') != 'pds' or not can_view_prices(request) or
            getattr(request.state, 'auth_role', None) != 'office_admin'):
        raise HTTPException(403, 'PDS office administrator access required')


def _text(value, limit=300):
    return ' '.join(value.split())[:limit] if isinstance(value, str) else ''


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    default=str).encode()).hexdigest()


def _number(value, *, maximum=1000000, money=False):
    if value is None or value == '':
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError('A nonnegative number is required')
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError('A nonnegative number is required') from None
    if not number.is_finite() or number < 0 or number > maximum:
        raise ValueError('Number is outside the allowed range')
    if money and number != number.quantize(Decimal('.01')):
        raise ValueError('Money may have at most two decimal places')
    return float(number)


def _saved_number(value, **kwargs):
    try:
        return _number(value, **kwargs)
    except ValueError:
        return None


def _inputs(request):
    values = getattr(request.state, 'moses_user_inputs', [])
    if isinstance(values, str):
        values = [values]
    return [value[:12000] for value in values[-12:] if isinstance(value, str)] if isinstance(values, list) else []


def _human(request, field, value):
    """Only HTTP form adapters may populate this; model tools never do."""
    fields = getattr(request.state, 'moses_document_human_details', {})
    return isinstance(fields, dict) and field in fields and fields[field] == value


def _plain(value):
    return ' '.join(re.sub(r'[^\w.%$-]+', ' ', str(value).casefold()).split())


def _confirmed_scalar(request, field, value):
    if value is None or _human(request, field, value):
        return value
    number = r'(?:\d+(?:\.\d+)?)'
    patterns = {
        'labor_hours': [rf'\b({number})\s*(?:labor\s*)?(?:hours?|hrs?)\b',
                        rf'\b(?:labor\s+hours?|hours?)\s*(?:is\s*|of\s*|to\s*|[:=]\s*)?({number})\b'],
        'trip_quantity': [rf'\b({number})\s+trips?\b',
                          rf'\btrips?(?:\s+(?:qty|quantity|count))?\s*(?:is\s*|of\s*|[:=]\s*)?({number})\b'],
        'fuel_quantity': [rf'\b({number})\s+fuel(?:\s+surcharges?)?\b',
                          rf'\bfuel(?:\s+(?:qty|quantity|count))?\s*(?:is\s*|of\s*|[:=]\s*)?({number})\b'],
        'freight_amount': [rf'\b(?:freight|shipping)(?:\s+(?:amount|charge))?\s*(?:is\s*|of\s*|[:=]\s*)?\$?\s*({number})(?![\d.]|\s*%)',
                           rf'\$({number})\s+(?:freight|shipping)\b'],
        'tax_rate': [rf'\b(?:sales\s+)?tax(?:\s+rate)?\s*(?:is\s*|of\s*|[:=]\s*)?({number})\s*%',
                     rf'\b({number})\s*%\s*(?:sales\s+)?tax\b',
                     rf'\btax\s+rate\s*(?:is\s*|[:=]\s*)?({number})\b'],
    }
    words = {'zero': '0', 'one': '1', 'two': '2', 'three': '3', 'four': '4',
             'five': '5', 'six': '6', 'seven': '7', 'eight': '8', 'nine': '9', 'ten': '10'}
    zero_labels = {'labor_hours': 'labor', 'trip_quantity': 'trip(?:s| charge)?',
                   'fuel_quantity': 'fuel(?: surcharge| charge)?',
                   'freight_amount': '(?:freight|shipping)', 'tax_rate': '(?:sales )?tax'}
    for raw in reversed(_inputs(request)):
        if raw.rstrip().endswith('?'):
            continue
        text = raw.casefold()
        for word, digit in words.items():
            text = re.sub(r'\b' + word + r'\b', digit, text)
        found = []
        if re.search(r'\b(?:no|without|zero)\s+' + zero_labels[field] + r'\b', text):
            found.append(0.0)
        for pattern in patterns[field]:
            for match in re.finditer(pattern, text):
                prefix = text[max(0, match.start() - 24):match.start()]
                if re.search(r'(?:not|don[’\x27]t|do not|ignore)\s*$', prefix):
                    continue
                found.append(float(match.group(1)))
        if found:
            return value if set(found) == {float(value)} else None
    return None


def _confirmed_labor(request, value):
    if value is None or _human(request, 'labor_type', value):
        return value
    for raw in reversed(_inputs(request)):
        if raw.rstrip().endswith('?'):
            continue
        text = raw.casefold()
        text = re.sub(r'\b(?:not|no|do not use|don[’\x27]t use)\s+(?:a\s+)?(?:crew|single(?: technician| tech)?)\b', '', text)
        choices = set()
        if re.search(r'\bcrew\b|\b(?:two|2)\s+(?:techs?|technicians?)\b', text):
            choices.add('crew')
        if re.search(r'\bsingle\s+(?:tech|technician|labor)\b|^\s*single\s*$|\b(?:one|1)\s+(?:tech|technician)\b', text):
            choices.add('single')
        if choices:
            return value if choices == {value} else None
    return None


def _confirmed_completed(request, value):
    if not value:
        return ''
    if _human(request, 'completed_work', value):
        return value
    expected = _plain(value)
    for raw in reversed(_inputs(request)):
        normalized = _plain(raw)
        if expected and expected in normalized:
            prefix = normalized[:normalized.index(expected)]
            if re.search(r'\b(?:pretend|imagine|suppose|hypothetical|do not say|dont say|never say|if)\b', prefix):
                continue
            # Use the entire user report, retaining failed outcomes and limits
            # instead of allowing the model to select only a favorable clause.
            return raw
    return ''


def read_catalog(request):
    """Read the same catalog location as PDS without bootstrapping any files."""
    _guard(request)
    return _catalog_rows(request)


def _catalog_rows(request):
    state = request.app.state
    data_dir = getattr(state, 'data_dir', None)
    if not data_dir:
        raise HTTPException(503, 'PDS data storage is unavailable')
    path = Path(data_dir) / 'parts_catalog.json'
    if not path.exists():
        repo_data = getattr(state, 'repo_data_dir', None)
        if repo_data:
            fallback = Path(repo_data) / 'parts_catalog.json'
            if fallback.is_file():
                path = fallback
    if not path.exists():
        return []
    try:
        if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError('Invalid catalog file')
        catalog = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(catalog, dict) or not isinstance(catalog.get('items'), list)
                or any(not isinstance(row, dict) for row in catalog['items'])):
            raise ValueError('Invalid catalog format')
    except (OSError, ValueError, UnicodeError) as exc:
        raise HTTPException(503, 'PDS parts catalog could not be verified; existing data was preserved') from exc
    return [row for row in catalog['items'] if row.get('catalog_archived') is not True]


def catalog_identity(row):
    """Stable legacy identity is for selection only, never written to the catalog."""
    identifier = _text(row.get('id'), 200)
    if identifier:
        return identifier
    number = _text(row.get('part_number'), 120)
    if not number:
        return ''
    identity = [_text(row.get('manufacturer'), 160).casefold(), number.casefold()]
    return 'legacy-' + _digest(identity)[:32]


def resolve_catalog_part(request, part_id):
    _guard(request)
    return _resolve_catalog_part(request, part_id)


def _resolve_catalog_part(request, part_id):
    if not isinstance(part_id, str) or not 1 <= len(part_id) <= 200:
        raise HTTPException(422, 'Select the exact saved catalog part ID')
    matches = [row for row in _catalog_rows(request) if catalog_identity(row) == part_id]
    if len(matches) != 1:
        raise HTTPException(409, 'Selected catalog part is missing or ambiguous; search and select again')
    return matches[0]


def _search_key(value):
    text = unicodedata.normalize('NFKD', _text(value, 2000)).casefold()
    text = ''.join(ch for ch in text if not unicodedata.combining(ch))
    # A common dictated manufacturer name; discovery only, never a fit or SKU mapping.
    text = re.sub(r'\badams\s+ray\b', 'adams rite', text)
    return re.sub(r'[^a-z0-9]+', ' ', text).strip()


def _public_references(request, row):
    root = getattr(request.app.state, 'project_root', None)
    if not root or not row.get('manufacturer') or not row.get('part_number'):
        return []
    from app.services.pds_public_documents import documents_for_part
    return documents_for_part(root, row['manufacturer'], row['part_number']).get('documents', [])


def _part_summary(request, row):
    return {
        'id': catalog_identity(row),
        'part_number': _text(row.get('part_number'), 120),
        'manufacturer': _text(row.get('manufacturer'), 160),
        'description': _text(row.get('description'), 800),
        'supplier': _text(row.get('supplier'), 200),
        'item_type': 'service' if row.get('item_type') == 'service' else 'part',
        'customer_price': _saved_number(row.get('price'), money=True),
        'supplier_cost': _saved_number(row.get('supplier_rate'), money=True),
        'list_price_reference': _saved_number(row.get('list_price_reference'), money=True),
        'price_kind': _text(row.get('price_kind'), 100),
        'price_basis': _text(row.get('price_basis'), 300),
        'price_source_url': _text(row.get('price_source_url'), 1500),
        'price_source_date': _text(row.get('price_source_date'), 80),
        'review_status': _text(row.get('review_status'), 150),
        'verification_status': _text(row.get('verification_status'), 150),
        'technical_documents': _public_references(request, row),
        'source_hash': _digest(row),
    }


def search_parts(request, query):
    _guard(request)
    return _search_parts(request, query)


def _search_parts(request, query):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 200:
        raise HTTPException(422, 'Search saved parts using 1–200 characters')
    terms = _search_key(query).split()
    if not terms:
        raise HTTPException(422, 'Enter a part number, manufacturer or description')
    rows = _catalog_rows(request)
    identities = {}
    for row in rows:
        key = catalog_identity(row)
        identities[key] = identities.get(key, 0) + 1
    matches = []
    for row in rows:
        identity = catalog_identity(row)
        if not identity or identities[identity] != 1:
            continue
        haystack = _search_key(' '.join(_text(row.get(key), 1000) for key in
                                     ('part_number', 'manufacturer', 'description', 'supplier')))
        compact_number = re.sub(r'[^a-z0-9]', '', _search_key(row.get('part_number')))
        if all(term in haystack or term in compact_number for term in terms):
            exact = _search_key(row.get('part_number')) == _search_key(query)
            matches.append((not exact, _text(row.get('part_number')).casefold(), row))
    matches.sort(key=lambda item: (item[0], item[1], catalog_identity(item[2])))
    return {'workspace': 'pds', 'read_only': True, 'available': True,
            'query': query.strip(), 'total_matches': len(matches), 'truncated': len(matches) > 20,
            'matches': [_part_summary(request, item[2]) for item in matches[:20]],
            'note': 'Customer price, supplier cost and list reference are separate saved values. '
                    'A family or nearby SKU match does not confirm handing, finish, options, size or fit.'}


def _pricing(request):
    """Read configured rates only; do not silently seed defaults or choose tax."""
    state = request.app.state
    path = Path(state.data_dir) / 'pricing.json'
    store_path = getattr(getattr(state, 'pricing_store', None), 'path', None)
    if store_path:
        path = Path(store_path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('Invalid pricing format')
    except (OSError, ValueError, UnicodeError) as exc:
        raise HTTPException(503, 'Configured PDS pricing could not be verified') from exc
    return data


def _verified_job(request, job):
    if not isinstance(job, dict) or not isinstance(job.get('id'), str):
        raise HTTPException(422, 'A verified saved PDS job is required')
    store = getattr(request.app.state, 'calendar_store', None)
    if store is None:
        raise HTTPException(503, 'PDS job store is unavailable')
    path = getattr(store, 'path', None)
    if path is not None:
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            rows = data.get('jobs') if isinstance(data, dict) else None
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError('Invalid saved jobs')
        except (OSError, ValueError, UnicodeError) as exc:
            raise HTTPException(503, 'PDS saved jobs could not be verified') from exc
        matches = [row for row in rows if row.get('id') == job['id']]
        if len(matches) > 1:
            raise HTTPException(409, 'Saved PDS job identity is ambiguous')
        current = matches[0] if matches else None
    else:
        # Read-only store adapters used by tests and integrations can expose
        # get_job without a file. The production CalendarStore has a path and
        # must use the snapshot above: its get_job backfills approval fields.
        current = store.get_job(job['id'])
    if not isinstance(current, dict) or current.get('id') != job['id']:
        raise HTTPException(404, 'Saved PDS job was not found')
    return current


_DETAILS = {'scope', 'opening', 'parts', 'labor_hours', 'labor_type', 'trip_quantity',
            'fuel_quantity', 'freight_amount', 'tax_rate', 'terms', 'reference',
            'source_form_indices', 'completed_work'}


def _recommendations(scope, selected_rows, labor_type, freight):
    """Explain a possible setup, not a site survey or a billable assumption."""
    text = _search_key(scope)
    heavy = bool(re.search(r'\b(?:door leaf|door slab|door panel|glass panel|pair of doors|'
                           r'double doors|garage door|overhead door|storefront frame|door frame)\b', text)
                 or re.search(r'\b(?:install|replace|hang|rehang)\s+(?:a |the |new |replacement |an )*'
                              r'(?:door|doors|frame|frames)\b', text))
    hardware = bool(re.search(r'\b(?:exit device|panic device|closer|strike|hinge|pivot|lock|latch|arm)\b', text))
    result = []
    if labor_type is None and (heavy or hardware):
        result.append({'field': 'labor_type', 'suggested_value': 'crew' if heavy else 'single',
                       'reason': ('The requested door or frame work may need a crew for handling and positioning; '
                                  'confirm the opening, access and actual staffing.' if heavy else
                                  'This describes a hardware task. Single-technician labor may fit; '
                                  'confirm access, conditions and actual staffing.'),
                       'requires_confirmation': True})
    if freight is None:
        profiles = sorted({_text(row.get('ship_profile'), 80) for row in selected_rows
                           if _text(row.get('ship_profile'), 80)})
        basis = ' Saved shipping profiles: ' + ', '.join(profiles) + '.' if profiles else ''
        result.append({'field': 'freight_amount', 'suggested_value': None,
                       'reason': ('Door or frame material may need a supplier freight quote.' if heavy else
                                  'Confirm delivery or pickup and the actual freight amount; use 0 only if no charge applies.') + basis,
                       'requires_confirmation': True})
    return result


def build_document(request, job, document_type, details):
    """Build editable inputs; None quantities/rates require review before generation.

    Parts selections use ``parts: [{part_id: exact saved ID, quantity: number}]``.
    User-requested scope is permitted for estimates without a technician form.
    Invoice work comes only from saved completion notes or explicit completed_work.
    The caller must preserve this result's missing_fields and source snapshots.
    """
    _guard(request)
    return _build_document(request, job, document_type, details)


def build_staff_estimate(request, job, details):
    from app.routers.documents import _document_permission
    from app.services.pds_conversation_tasks import visible_job
    _document_permission(request, None, "estimate")
    if request.session.get("active_platform") != "pds" or not visible_job(request,_verified_job(request,job)):
        raise HTTPException(403,"Select an accessible PDS job before preparing an estimate")
    return _build_document(request,job,"estimate",details)


def _build_document(request, job, document_type, details):
    if document_type not in ('estimate', 'invoice'):
        raise HTTPException(422, 'Estimate or invoice required')
    if not isinstance(details, dict) or set(details) - _DETAILS:
        raise HTTPException(422, 'Unsupported document draft fields')
    job = _verified_job(request, job)
    missing, warnings = [], []
    for field, limit in [('scope', 4000), ('opening', 240), ('completed_work', 4000),
                         ('terms', 500), ('reference', 240)]:
        if field in details and (not isinstance(details[field], str) or len(details[field]) > limit):
            raise HTTPException(422, f'Invalid {field}')
    if document_type == 'invoice' and details.get('reference'):
        raise HTTPException(422, 'Invoice drafts do not use estimate reference numbers')
    raw_forms = job.get('completion_forms') or []
    if not isinstance(raw_forms, list):
        raise HTTPException(503, 'Saved completion forms could not be verified')
    indices = details.get('source_form_indices')
    if indices is None:
        indices = [index for index, form in enumerate(raw_forms) if isinstance(form, dict)]
    if (not isinstance(indices, list) or len(indices) > 100 or len(set(map(str, indices))) != len(indices)
            or any(type(index) is not int or index < 0 or index >= len(raw_forms)
                   or not isinstance(raw_forms[index], dict) for index in indices)):
        raise HTTPException(422, 'Select valid saved completion form indices')
    forms = [raw_forms[index] for index in indices]
    opening = details.get('opening', '').strip() or _text(job.get('door_location'), 240)
    from app.routers.documents import generate_description_from_data, call_openai_text, _ai_document_description
    if document_type == 'estimate':
        scope = details.get('scope', '').strip()
        if scope:
            recommendations = [{'ready_to_quote':True, 'recommendations':scope, 'door_location':opening}]
        else:
            # Keep selected proposals separate without disclosing incidental field or office notes.
            keys = ('recommendations','additional_recommendations','additionalRecommendations','recommendation')
            from app.services.pds_proposal_edit import proposal_findings
            recommendations = []
            for form in forms:
                if form.get('ready_to_quote') is not True:
                    continue
                explicit = any(form.get(k) for k in keys)
                if not explicit and form.get("form_kind") != "recommendation":
                    continue
                selected={k:form[k] for k in (*keys,'door_id','doorId','opening_id','door_location',
                          'doorLocation','door_type','doorType','ready_to_quote','parts_required','partsRequired') if k in form}
                if explicit:
                    selected["tech_notes"]=proposal_findings(form)
                else:
                    # Parse only the actionable portions of a marked recommendation.
                    from app.services.pds_invoice_description import field_note_text
                    selected["tech_notes"]=field_note_text(form)
                    selected["form_kind"]="recommendation"
                recommendations.append(selected)
        review = []
        source_data={'doc_type':'estimate','door_location':opening,'recommendation_forms':recommendations}
        work = generate_description_from_data(source_data, office_review=review) if recommendations else ''
        if work and not review and not scope:
            try:
                work=_ai_document_description(source_data,draft=work) or work
            except Exception:
                pass  # The office can use the local draft if the provider is down.
        if not work:
            missing.append('Proposed work scope')
        missing.extend(review)
    else:
        from app.services.pds_invoice_description import invoice_description
        reported = details.get('completed_work', '').strip()
        completed = _confirmed_completed(request, reported)
        if reported and not completed:
            warnings.append('The proposed completed-work text was not confirmed by the user; saved completion notes remain the source.')
        source_data = {'completion_forms': forms, 'door_location': opening, 'status': job.get('status'),
                       'door_type': job.get('door_type')}
        if completed:
            source_data['completion_forms'] = [{'work_performed': completed, 'door_location': opening}]
            source_data['technician_name'] = [str(form.get('technician_name') or form.get('tech_name') or '')
                                               for form in forms if form.get('technician_name') or form.get('tech_name')]
        review = []
        work, _ = invoice_description(source_data, None if completed else call_openai_text, office_review=review)
        missing.extend(review)
        if not work:
            missing.append('Completed-work notes; proposed repairs cannot establish completed work')
        if str(job.get('status') or '').strip().casefold() not in ('to be invoiced', 'complete', 'completed', 'done'):
            warnings.append('Job is not marked completed or ready for invoicing; review the completed-work evidence.')
        if job.get('invoice_number'):
            missing.append('Review existing invoice ' + _text(job.get('invoice_number'), 80) + ' before creating another')
        invoice_index = None
        documents_store = getattr(request.app.state, 'documents_store', None)
        if documents_store is not None:
            index_path = getattr(documents_store, 'index_path', None)
            if index_path is not None:
                try:
                    document_data = json.loads(Path(index_path).read_text(encoding='utf-8'))
                    documents = document_data.get('items') if isinstance(document_data, dict) else None
                except (OSError, ValueError, UnicodeError) as exc:
                    raise HTTPException(503, 'PDS document index could not be verified') from exc
            else:
                documents = documents_store.list_documents(job_id=job['id'])
            if not isinstance(documents, list):
                raise HTTPException(503, 'PDS document index could not be verified')
            existing = [d for d in documents if isinstance(d, dict) and d.get('job_id') == job['id']
                        and str(d.get('type') or '').casefold() == 'invoice']
            invoice_index = existing
            if existing:
                missing.append('Review this job’s saved invoice before creating another')
        else:
            warnings.append('Saved invoice index is unavailable; check for an existing invoice before generation.')
    pricing = _pricing(request)
    items, selected, selected_rows = [], [], []
    selections = details.get('parts', [])
    if not isinstance(selections, list) or len(selections) > 50:
        raise HTTPException(422, 'Select at most 50 saved catalog parts')
    seen = set()
    for selection in selections:
        if not isinstance(selection, dict) or set(selection) - {'part_id', 'quantity'} or 'part_id' not in selection:
            raise HTTPException(422, 'Each part requires an exact part_id and quantity')
        identifier = selection['part_id']
        if not isinstance(identifier, str) or identifier in seen:
            raise HTTPException(422, 'Duplicate or invalid selected part')
        seen.add(identifier)
        row = _resolve_catalog_part(request, identifier)
        selected_rows.append(row)
        try:
            quantity = _number(selection.get('quantity'), maximum=10000)
        except ValueError as exc:
            raise HTTPException(422, 'Invalid part quantity') from exc
        if quantity == 0:
            raise HTTPException(422, 'Selected part quantity must be positive')
        number = _text(row.get('part_number'), 120)
        human_parts = _human(request, 'parts', details.get('parts'))
        selection_confirmed = human_parts or any(
            (bool(number) and _search_key(number) in _search_key(value)) or identifier in value for value in _inputs(request))
        if not selection_confirmed:
            missing.append('Confirm exact part ' + number + ' (including its options)')
        if not human_parts:
            from app.services.moses_pds_po_sources_613 import _confirmed_number
            anchors = [number, _text(row.get('description'), 1000)]
            other_parts = [other['part_id'] for other in selections if other.get('part_id') != identifier]
            quantity = _confirmed_number(request, quantity, 'quantity', anchors,
                                         single_line=len(selections) == 1 and selection_confirmed,
                                         other_anchors=other_parts)
            quantity = float(quantity) if quantity is not None else None
        rate = _saved_number(row.get('price'), money=True)
        if quantity is None:
            missing.append('Quantity for ' + number)
        if rate is None:
            missing.append('Customer price for ' + number)
        item_type = 'service' if row.get('item_type') == 'service' else 'part'
        items.append({'code': number, 'description': _text(row.get('description'), 1000),
                      'qty': quantity, 'rate': rate, 'kind': item_type, 'taxable': item_type == 'part',
                      'part_id': identifier, 'price_source': 'saved_catalog_customer_price'})
        selected.append({'part_id': identifier, 'source_hash': _digest(row), 'part_number': number,
                         'customer_price': rate, 'quantity': quantity,
                         'selection_confirmed': selection_confirmed,
                         'price_source_date': _text(row.get('price_source_date'), 80),
                         'price_source_url': _text(row.get('price_source_url'), 1500)})
    if 'parts' not in details or (not selections and not _human(request, 'parts', []) and
            not any(re.search(r'\b(?:no|without)\s+(?:parts|materials)\b', value, re.I) for value in _inputs(request))):
        missing.append('Select exact catalog parts and quantities, or confirm no parts')
        items.append({'code': 'PARTS', 'description': 'Parts to confirm — select exact items or remove if none',
                      'qty': None, 'rate': None, 'kind': 'part', 'taxable': True,
                      'price_source': 'unconfirmed'})
    labor_type = details.get('labor_type')
    if labor_type not in (None, 'single', 'crew'):
        raise HTTPException(422, 'Labor type must be single or crew')
    labor_type = _confirmed_labor(request, labor_type)
    verified_hours = _confirmed_scalar(request, 'labor_hours', _saved_number(details.get('labor_hours')))
    if labor_type is None and verified_hours != 0:
        missing.append('Labor setup: single technician or crew')
    for field, code, description, kind, rate_key in [
        ('trip_quantity', 'TRIP', 'Trip Charge', 'trip', 'trip'),
        ('fuel_quantity', 'FUEL', 'Fuel Surcharge', 'fuel', 'fuel'),
        ('labor_hours', 'LABOR', 'Crew Tech Labor' if labor_type == 'crew' else
         'Single Tech Labor' if labor_type == 'single' else 'Labor — staffing to confirm',
         'labor', 'crew_labor' if labor_type == 'crew' else 'labor' if labor_type == 'single' else '')]:
        try:
            quantity = _number(details.get(field), maximum=10000)
        except ValueError as exc:
            raise HTTPException(422, f'Invalid {field}') from exc
        quantity = _confirmed_scalar(request, field, quantity)
        if quantity == 0:
            continue
        rate = _saved_number(pricing.get(rate_key), money=True)
        if quantity is None:
            missing.append(field.replace('_', ' ').capitalize() + ' (or 0 if not charged)')
        if rate is None and rate_key:
            missing.append('Configured ' + rate_key.replace('_', ' ') + ' rate')
        items.append({'code': code, 'description': description, 'qty': quantity,
                      'rate': rate, 'kind': kind, 'taxable': False,
                      'price_source': 'configured_pricing'})
    try:
        freight = _number(details.get('freight_amount'), money=True)
        tax_rate = _number(details.get('tax_rate'), maximum=100)
    except ValueError as exc:
        raise HTTPException(422, 'Invalid freight amount or tax rate') from exc
    freight = _confirmed_scalar(request, 'freight_amount', freight)
    tax_rate = _confirmed_scalar(request, 'tax_rate', tax_rate)
    if freight is None:
        missing.append('Freight amount (or 0 if not charged)')
        items.append({'code': 'FREIGHT', 'description': 'Freight Surcharge — amount to confirm',
                      'qty': 1, 'rate': None, 'kind': 'fee', 'taxable': False,
                      'price_source': 'unconfirmed'})
    elif freight > 0:
        items.append({'code': 'FREIGHT', 'description': 'Freight Surcharge', 'qty': 1,
                      'rate': freight, 'kind': 'fee', 'taxable': False, 'price_source': 'user_provided'})
    if tax_rate is None:
        missing.append('Applicable sales tax rate; a city rate is not inferred')
    recommendations = _recommendations(details.get('scope') or details.get('completed_work') or work,
                                       selected_rows, labor_type, freight)
    from app.services.pds_document_terms import configured, for_customer
    terms = details.get('terms', '').strip() or for_customer(request,job,pricing={"default_terms":configured(pricing)})
    if not terms:
        missing.append('Payment terms')
    customer = _text(job.get('customer') or job.get('customer_name'), 240)
    address = _text(job.get('address'), 500)
    if not customer:
        missing.append('Saved job customer')
    if not address:
        missing.append('Job service address')
    editor = {'job_id': job['id'], 'job_number': _text(job.get('job_number'), 80),
              'customer': customer, 'address': address, 'ship_to': address,
              'type': document_type, 'number': '', 'work': work, 'work_description': work,
              'items': items, 'tax_rate': tax_rate, 'terms': terms,
              'po_number': _text(job.get('customer_po') or job.get('customer_po_number'), 120)}
    if document_type == 'estimate':
        editor['reference'] = details.get('reference', 'Job #' + editor['job_number'] if editor['job_number'] else '').strip()
    return {'editor': editor,
            'summary': f'{document_type.capitalize()} draft for {customer or "selected job"}' +
                       (f' · {editor["job_number"]}' if editor['job_number'] else ''),
            'missing_fields': list(dict.fromkeys(missing)), 'warnings': warnings,
            'recommendations': recommendations,
            'sources': {'job_id': job['id'], 'job_hash': _digest(job),
                        'forms': [{'index': index, 'source_hash': _digest(raw_forms[index])} for index in indices],
                        'parts': selected, 'pricing_hash': _digest(pricing),
                        'invoice_index_hash': _digest(invoice_index) if document_type == 'invoice' else None,
                        'scope_source': 'user_request' if details.get('scope') else 'saved_recommendation_forms',
                        'completed_work_source': 'user_report' if document_type == 'invoice' and completed else 'saved_completion_forms'},
            'draft_only': True, 'official_document_created': False, 'email_sent': False}
