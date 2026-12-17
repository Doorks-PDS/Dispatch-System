"""PDS public parts storefront, reading the EXISTING PDS parts catalog.

No PDS master data is modified. Orders are a separate durable ledger; Stripe is
opt-in and server-side only. No assumption that local warehouse stock is held.
"""
from __future__ import annotations

import fcntl
import hashlib
import math
import hmac
import json
import os
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request as UrlRequest, urlopen

from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/pds-parts", tags=["PDS Parts Store"])

CATEGORIES = (
    "Automatic Doors", "Exit Devices", "Door Closers", "Hinges & Pivots",
    "Locks & Latches", "Storefront & Glass", "Accessories & Hardware",
    "Levers & Knobs", "Deadbolts", "Spring Hinges", "Thresholds & Seals", "Thresholds & Weatherseals", "Pocket & Sliding Door", "Smart Locks & Electronics",
)
IMAGE_NAME = re.compile(r"^[0-9a-f]{32}\.(?:jpg|jpeg|png|webp)$")
STATES = {"requested", "needs_quote", "contacted", "cancelled", "paid", "supplier_ordered", "shipped", "completed", "needs_review"}
SHIP_ORIGIN_ZIP = '92025'
SHIP_FIELDS = ('ship_weight_lb', 'ship_length_in', 'ship_width_in', 'ship_height_in')
SHIP_REGIONS = ('local', 'california', 'west', 'central', 'east')
PRICE_UNITS = ('each', 'pair', 'set', 'kit', 'foot', 'inch', 'roll', 'box', 'case', 'pack', 'sheet', 'unknown')
# Editable PDS starting assumptions for ONE sellable unit, not measured product
# specifications. Nothing is written back to the part's measurement fields.
DEFAULT_PACKAGE_PROFILES = {
    'hardware_small': {'label': 'Small repair hardware', 'weight_lb': 2, 'length_in': 10, 'width_in': 8, 'height_in': 4},
    'lockset': {'label': 'Locks, levers and locksets', 'weight_lb': 5, 'length_in': 12, 'width_in': 10, 'height_in': 6},
    'closer': {'label': 'Door closers', 'weight_lb': 12, 'length_in': 18, 'width_in': 10, 'height_in': 6},
    'closer_arm': {'label': 'Closer arms', 'weight_lb': 4, 'length_in': 18, 'width_in': 8, 'height_in': 4},
    'exit_device': {'label': 'Exit devices / long hardware up to 36 in', 'weight_lb': 16, 'length_in': 44, 'width_in': 8, 'height_in': 6},
    'power_hardware': {'label': 'Electric lock hardware and kits', 'weight_lb': 6, 'length_in': 14, 'width_in': 10, 'height_in': 6},
}
# Estimation factors for PDS, NOT carrier tariffs. PDS may edit from Orders.
DEFAULT_SHIPPING = {'origin_zip': SHIP_ORIGIN_ZIP, 'handling_cents': 250, 'dim_divisor': 139,
 'regions': {'local': {'base_cents': 995, 'per_lb_cents': 125},
             'california': {'base_cents': 1395, 'per_lb_cents': 165},
             'west': {'base_cents': 1795, 'per_lb_cents': 225},
             'central': {'base_cents': 2195, 'per_lb_cents': 285},
             'east': {'base_cents': 2695, 'per_lb_cents': 350}},
 'package_profiles': DEFAULT_PACKAGE_PROFILES}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _enabled(name):
    return os.getenv(name, "").strip().lower() == "true"


def _flag(value):
    return value is True or str(value or '').strip().casefold() in ('true', 'yes', '1', 'on')


def _part_words(row):
    return ' '.join(str(row.get(k) or '') for k in
                    ('name', 'description', 'part_number', 'manufacturer')).casefold()


def _ordinary_power_hardware(words):
    """Lock electrification is not an automatic pedestrian-door operator."""
    return bool(re.search(
        r'\b(?:mlrk\w*|qel|rex|request[ -]to[ -]exit|latch retraction|'
        r'electric(?:al)? strike|electrified (?:lock|trim)|magnetic lock|maglock|'
        r'motorized (?:exit device|(?:mortise )?lock)|exit device motor|'
        r'power supply|power supplies|door contact|security (?:motion )?sensor|'
        r'door position (?:sensor|switch)|keypad|card reader|proximity reader|'
        r'access[ -]control (?:sensor|relay|power|controller)|lock controller)\b', words))


def _category(row):
    selected = str(row.get('category') or '').strip()
    if selected in CATEGORIES:
        return selected
    words = _part_words(row)
    if _auto_door_part(row):
        return "Automatic Doors"
    if any(x in words for x in ("spring hinge", "self closing hinge", "self-closing hinge")):
        return "Spring Hinges"
    if any(x in words for x in ("lever", "knob", "passage set", "privacy set", "handleset")) and 'exit device' not in words:
        return "Levers & Knobs"
    if 'deadbolt' in words or 'dead lock' in words:
        return "Deadbolts"
    if any(x in words for x in ("threshold", "weatherstrip", "weather seal", "door sweep", "door bottom", "drop seal")):
        return "Thresholds & Seals"
    if any(x in words for x in ("pocket door", "barn door", "sliding door track")):
        return "Pocket & Sliding Door"
    if any(x in words for x in ("exit device", "panic", "crash bar", "push bar", "pushbar", "von duprin", "rim device", "latch retraction", "mlrk")):
        return "Exit Devices"
    if any(x in words for x in ("closer", "lcn ", "surface closer")):
        return "Door Closers"
    if _ordinary_power_hardware(words):
        return "Smart Locks & Electronics"
    if any(x in words for x in ("hinge", "pivot", "continuous hinge", "offset pivot")):
        return "Hinges & Pivots"
    if any(x in words for x in ("lock", "latch", "strike", "cylinder", "deadbolt", "electrified trim")):
        return "Locks & Latches"
    if any(x in words for x in ("storefront", "glass", "glazing", "threshold", "weatherstrip")):
        return "Storefront & Glass"
    return "Accessories & Hardware"



def _auto_door_part(row):
    """Conservative lockout: all automatic-door parts must be quoted first.

    Even where a legacy item was categorized as a closer/exit device, an
    automatic-door part still cannot reach a Stripe Checkout Session.
    """
    if str(row.get('category') or '').strip() == 'Automatic Doors':
        return True
    words = _part_words(row)
    # A mechanical automatic door bottom/drop seal does not open the door.
    words = re.sub(r'\bautomatic door (?:bottoms?|sweeps?|seals?)\b', 'door seal', words)
    if re.search(r'\b(?:automatic (?:door|sliding|swing)|pedestrian door|'
                 r'door operator|swing operator|sliding operator|handicap opener|'
                 r'automatic opener|low[ -]energy operator)\b', words):
        return True
    # Keep explicit automation evidence above this exception: an operator with
    # an access-control interface is still an automatic-door part.
    if _ordinary_power_hardware(words):
        return False
    return bool(re.search(r'\b(?:operator|controller|control board|motor|motorized|'
                          r'gearbox|drive assembly|drive unit|activation sensor|'
                          r'presence sensor|motion sensor|actuator|pedestrian sensor)\b', words))


def _has_core_charge(row):
    value = str(row.get("core_charge") or '').strip()
    if not value:
        return False
    try:
        amount = Decimal(value)
        return not amount.is_finite() or amount != 0
    except (InvalidOperation, ValueError, TypeError):
        return True  # Ambiguous legacy amounts must not flow to checkout.


def _inquiry_only(row):
    # Specialty/core flags fail closed: no automatic core billing or refunds.
    return (_flag(row.get("store_inquiry_only")) or
            _flag(row.get("core_return_required")) or
            _has_core_charge(row) or _auto_door_part(row))


def _cents(value):
    if value is None or isinstance(value, bool):
        return None
    s = str(value).replace("$", "").replace(",", "").strip()
    if not s:
        return None
    try:
        d = Decimal(s)
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d < Decimal("0.01") or d > Decimal("100000.00"):
        return None
    n = d * 100
    if n != n.to_integral_value():
        return None
    return int(n)


def _raw_items(request):
    from app.routers import data
    path = data._parts_path(request)  # PDS's single authoritative catalog, no copies.
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Parts catalog temporarily unavailable") from exc
    if not isinstance(stored, dict) or not isinstance(stored.get("items"), list):
        raise HTTPException(503, "Parts catalog needs review")
    return [r for r in stored["items"] if isinstance(r, dict)
            and r.get("item_type", "part") != "service"
            and not r.get('store_private') and r.get('catalog_archived') is not True]


def _store_segment(row):
    """Explicit PDS catalog assignment; historic untagged parts remain commercial."""
    value = str(row.get('store_segment') or 'commercial').strip().lower()
    return value if value in ('commercial', 'residential', 'both') else 'commercial'


def _in_segment(item, segment):
    return segment == 'all' or item['store_segment'] in (segment, 'both')


def _public_item(row):
    part_id = str(row.get("id") or "")
    title = str(row.get("description") or row.get("part_number") or "").strip()[:400]
    if not part_id or not title:
        return None
    number = str(row.get("part_number") or "").strip()[:120]
    manufacturer = str(row.get("manufacturer") or "").strip()[:140]
    src = str(row.get("image_url") or "").strip()
    image_url = ""
    if src.startswith("/moses/part-image/pds/") and IMAGE_NAME.fullmatch(src.rsplit("/", 1)[-1]):
        image_url = "/pds-parts/image/" + part_id
    elif src.startswith("https://"):
        p = urlsplit(src)
        if p.hostname and not p.username and not p.password:
            image_url = src
    return {"id": part_id, "part_number": number, "description": title,
            "manufacturer": manufacturer, "category": _category(row),
            "store_segment": _store_segment(row),
            "price_cents": _cents(row.get("price")),
            "price_unit": row.get('price_unit') if row.get('price_unit') in PRICE_UNITS else '',
            "image_url": image_url,
            "inquiry_only": _inquiry_only(row),
            "core_review": (_flag(row.get("core_return_required")) or
                            _has_core_charge(row) or _auto_door_part(row))}


def _catalog(request):
    return [p for p in (_public_item(r) for r in _raw_items(request)) if p]


def _admin(request):
    if not getattr(request.state, "auth_user", None):
        raise HTTPException(401, "Log in to view PDS orders")
    if (getattr(request.state, "auth_role", None) != "office_admin"
            or request.session.get("active_platform") != "pds"):
        raise HTTPException(403, "PDS office admin required")


def _sdc_sales_admin(request):
    # Narrow, explicit SDC report bridge. PDS catalog and accounting remain PDS-owned.
    if not getattr(request.state, 'auth_user', None):
        raise HTTPException(401, 'Sign in required')
    if (getattr(request.state, 'auth_role', None) != 'office_admin'
            or request.session.get('active_platform') != 'sdc'):
        raise HTTPException(403, 'SDC office admin required')


def _payment_settings():
    if not _enabled("PDS_PARTS_STORE_PAYMENTS_ENABLED"):
        raise HTTPException(503, "Card checkout is not enabled yet. Contact PDS for a quote.")
    # A dedicated parts-store key takes priority. Reuse the existing sandbox
    # key only for test sessions, never silently charge through a live key.
    dedicated = os.getenv("PDS_PARTS_STORE_STRIPE_SECRET_KEY", "").strip()
    key = dedicated or os.getenv("STRIPE_SECRET_KEY", "").strip()
    if not key.startswith(("sk_test_", "sk_live_")):
        raise HTTPException(503, "Stripe key is not configured")
    if key.startswith("sk_live_") and (not dedicated or not _enabled("PDS_PARTS_STORE_LIVE_ENABLED")):
        raise HTTPException(503, "Live checkout requires a dedicated key and explicit launch approval")
    shipping_raw = os.getenv("PDS_PARTS_STORE_SHIPPING_USD", "").strip()
    shipping = _cents(shipping_raw)
    if shipping_raw in ("0", "0.00", "0.0"):
        shipping = 0
    if shipping is None or shipping > 50000:
        raise HTTPException(503, "Configure the verified flat shipping fee before checkout")
    origin = os.getenv("PDS_PARTS_STORE_PUBLIC_ORIGIN", "").strip().rstrip("/")
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.path or url.query or url.fragment):
        raise HTTPException(503, "Configure the public HTTPS storefront origin")
    if not os.getenv("PDS_PARTS_STORE_STRIPE_WEBHOOK_SECRET", "").startswith("whsec_"):
        raise HTTPException(503, "Dedicated Stripe webhook secret required")
    return key, shipping, origin


def _shipping_settings_path(request):
    folder = Path(request.app.state.data_dir) / 'pds_parts_store'
    folder.mkdir(parents=True, exist_ok=True)
    return folder / 'shipping_settings.json'


def _validate_shipping_settings(value):
    if not isinstance(value, dict) or value.get('origin_zip') != SHIP_ORIGIN_ZIP:
        raise ValueError('Shipping origin must remain Escondido 92025')
    if type(value.get('handling_cents')) is not int or not 0 <= value['handling_cents'] <= 20000:
        raise ValueError('Handling fee out of range')
    if type(value.get('dim_divisor')) is not int or not 100 <= value['dim_divisor'] <= 300:
        raise ValueError('Invalid dimensional divisor')
    groups = value.get('regions')
    if not isinstance(groups, dict) or set(groups) != set(SHIP_REGIONS):
        raise ValueError('Missing shipping regions')
    for row in groups.values():
        if not isinstance(row, dict) or set(row) != {'base_cents', 'per_lb_cents'}:
            raise ValueError('Invalid shipping region')
        if any(type(row[k]) is not int or not 0 <= row[k] <= 20000 for k in row):
            raise ValueError('Shipping rate out of range')
    # Existing 596/598 rate files remain valid. Supply profile defaults in memory
    # without rewriting their rates or claiming that part measurements exist.
    profiles = value.get('package_profiles', DEFAULT_PACKAGE_PROFILES)
    if not isinstance(profiles, dict) or set(profiles) != set(DEFAULT_PACKAGE_PROFILES):
        raise ValueError('Missing or invalid package profiles')
    clean_profiles = {}
    for key, profile in profiles.items():
        if not isinstance(profile, dict) or set(profile) != {'label', 'weight_lb', 'length_in', 'width_in', 'height_in'}:
            raise ValueError('Invalid package profile')
        label = profile['label']
        if (not isinstance(label, str) or not 1 <= len(label.strip()) <= 70
                or any(ord(c) < 32 for c in label)):
            raise ValueError('Package profile needs a short label')
        numbers = {field: profile[field] for field in ('weight_lb', 'length_in', 'width_in', 'height_in')}
        if any(type(n) not in (int, float) or not math.isfinite(n) or not 0 < n <= 500
               for n in numbers.values()):
            raise ValueError('Package profile measurements must be positive numbers up to 500')
        clean_profiles[key] = {'label': label.strip(), **numbers}
    return {'origin_zip': SHIP_ORIGIN_ZIP, 'handling_cents': value['handling_cents'],
            'dim_divisor': value['dim_divisor'],
            'regions': {key: dict(groups[key]) for key in SHIP_REGIONS},
            'package_profiles': clean_profiles}


def _shipping_settings(request):
    path = _shipping_settings_path(request)
    if not path.exists():
        return json.loads(json.dumps(DEFAULT_SHIPPING))
    try:
        return _validate_shipping_settings(json.loads(path.read_text(encoding='utf-8')))
    except (ValueError, OSError, TypeError) as exc:
        raise HTTPException(503, 'Shipping estimate settings need staff review') from exc


@router.get('/api/shipping-settings')
def get_shipping_settings(request: Request):
    _admin(request)
    return _shipping_settings(request)


@router.put('/api/shipping-settings')
def save_shipping_settings(request: Request, settings: dict):
    _admin(request)
    try:
        settings = _validate_shipping_settings(settings)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    path = _shipping_settings_path(request)
    with _locked(path):
        _save(path, settings)
    return {'ok': True, 'settings': settings}


def _shipping_zone(zipcode):
    zipcode = str(zipcode or '').strip()
    if not re.fullmatch(r'\d{5}', zipcode) or zipcode == '00000':
        return None
    number = int(zipcode)
    if (99500 <= number <= 99999 or 96200 <= number <= 96999
            or 600 <= number <= 999 or 9000 <= number <= 9999 or 34000 <= number <= 34099):
        return None  # Outside the PDS contiguous-US estimate table.
    if 92000 <= number <= 92999: return 'local'
    if 90000 <= number <= 96199: return 'california'
    if 80000 <= number <= 99999: return 'west'
    if 60000 <= number <= 79999: return 'central'
    if 100 <= number <= 59999: return 'east'
    return None


def _measurement(item, key):
    value = item.get(key)
    if value is None or str(value).strip() == '':
        return None
    try:
        result = Decimal(str(value).strip())
        return result if result.is_finite() and 0 < result <= 500 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _long_shipping_part(item):
    words = _part_words(item)
    # A staff-profiled electric strike can fit a vertical-rod exit device without
    # containing the rods. Require the item's own subject to be a strike; a rod
    # or complete exit device merely mentioning a strike stays protected.
    if (str(item.get('ship_profile') or '').strip() == 'power_hardware'
            and any(re.match(r'^electric(?:al)? strike\s+(?:for|compatible with)\s+(?:surface\s+)?vertical[ -]rod\b',
                             str(item.get(key) or '').strip().casefold())
                    for key in ('name', 'description'))):
        words = re.sub(r'\b(for|compatible with)\s+(?:surface\s+)?vertical[ -]rod\b',
                       r'\1 compatible latch', words)
    return (item.get('price_unit') in ('foot', 'inch') or any(term in words for term in (
        'continuous hinge', 'threshold', 'weatherstrip', 'weather seal',
        'door sweep', 'door bottom', 'drop seal', 'astragal', 'full-length',
        'full length', 'pocket door track', 'sliding door track', 'barn door track',
        'vertical rod', 'top rod', 'bottom rod',
    )))


def _profiled_standard_length(item):
    """A staff-assigned long parcel may cover a stated, fixed product length.

    Product length is only an eligibility check. The package still uses the
    explicitly estimated profile, never a fabricated measured package.
    """
    if (str(item.get('ship_profile') or '').strip() != 'exit_device'
            or item.get('price_unit') in ('foot', 'inch')):
        return False
    words = _part_words(item)
    if re.search(r'\b(?:custom|variable|cut[ -]to[ -](?:length|size|order)|per (?:foot|inch))\b', words):
        return False
    lengths = [Decimal(n) for n in re.findall(
        r'(?<![\d./])(\d+(?:\.\d+)?)\s*(?:[ -]*(?:inches|inch|in)\b|["″])', words)]
    return bool(lengths) and all(0 < length <= 36 for length in lengths)


def _package_profile(item):
    """Choose only a recognizable standard-hardware profile; unknowns are quoted."""
    chosen = str(item.get('ship_profile') or '').strip()
    if chosen:
        return chosen if chosen in DEFAULT_PACKAGE_PROFILES else None
    words = _part_words(item)
    category = _category(item)
    if _ordinary_power_hardware(words):
        return 'power_hardware'
    # Whole-word arm avoids matching alarm; automatic-door arms are locked out
    # separately. This covers ordinary 3010-S top arms without a special SKU rule.
    if re.search(r'\barm\b', words):
        return 'closer_arm'
    if re.search(r'\b(?:screws?|fasteners?|end[ -]?caps?|clips?|rollers?|sliders?|'
                 r'spacers?|bushings?|brackets?|adapters?|mounting plates?|'
                 r'soffit plates?|arm shoes?|covers?|flush bolts?|rod guides?)\b', words):
        return 'hardware_small'
    if category == 'Door Closers':
        return 'closer'
    if category == 'Exit Devices':
        return 'hardware_small' if re.search(r'\b(?:trim|latch|dogging|repair kit)\b', words) else 'exit_device'
    if category in ('Locks & Latches', 'Levers & Knobs', 'Deadbolts'):
        return 'lockset'
    if category in ('Hinges & Pivots', 'Spring Hinges'):
        return 'hardware_small'
    if category == 'Smart Locks & Electronics':
        return 'power_hardware'
    return None


def _shipping_estimate(request, lines, postal_code):
    """PDS estimate using one package per sellable unit, quantity and region.

    Each unit uses the larger of rounded weight and dimensional weight. Measured
    fields override editable profile assumptions; no assumptions become master
    measurements. This is not a live carrier quote or a carrier selection.
    """
    settings = _shipping_settings(request)
    zone = _shipping_zone(postal_code)
    result = {'origin_zip': SHIP_ORIGIN_ZIP, 'destination_zip': str(postal_code or '').strip(),
              'zone': zone, 'package_count': sum(x['qty'] for x in lines),
              'billable_weight_lb': None, 'shipping_cents': None,
              'quote_required': True, 'method': 'staff_quote',
              'package_basis': None, 'uses_estimated_packaging': False,
              'basis_note': '', 'package_sources': [],
              'reason': 'Enter a 5-digit shipping ZIP' if not postal_code else 'Carrier shipping quote required'}
    if zone is None:
        return result
    master = {str(x.get('id')): x for x in _raw_items(request)}
    billed_weight = 0
    sources = []
    for line in lines:
        item = master.get(line['id'])
        if item is None or _inquiry_only(item):
            result['reason'] = 'This item requires a PDS quote before shipping'
            return result
        if str(item.get('ship_profile') or '').strip() == 'quote_only':
            result['reason'] = 'This item requires a shipping quote'
            return result
        dimensions = [_measurement(item, key) for key in SHIP_FIELDS]
        if any(value is None and item.get(key) is not None and str(item.get(key)).strip()
               for key, value in zip(SHIP_FIELDS, dimensions)):
            result['reason'] = 'Shipping details need PDS confirmation'
            return result
        profile_key = None
        if any(value is None for value in dimensions):
            if _long_shipping_part(item) and not _profiled_standard_length(item):
                result['reason'] = 'Long or custom-length hardware requires a shipping quote'
                return result
            profile_key = _package_profile(item)
            if profile_key is None:
                result['reason'] = 'Shipping for this item needs PDS confirmation'
                return result
            profile = settings['package_profiles'][profile_key]
            dimensions = [value if value is not None else Decimal(str(profile[key.removeprefix('ship_')]))
                          for key, value in zip(SHIP_FIELDS, dimensions)]
        weight, length, width, height = dimensions
        longest, middle, shortest = sorted((length, width, height), reverse=True)
        if longest > 48 or weight > 70 or longest + 2 * (middle + shortest) > 130:
            result['reason'] = 'Oversize part: carrier quote required'
            return result
        dim_weight = math.ceil(math.ceil(length) * math.ceil(width) * math.ceil(height) / settings['dim_divisor'])
        billed_weight += max(1, math.ceil(weight), dim_weight) * line['qty']
        sources.append({'id': line['id'], 'part_number': line.get('part_number', ''),
                        'qty': line['qty'], 'basis': 'profile' if profile_key else 'measured',
                        'profile': profile_key or '',
                        'label': settings['package_profiles'][profile_key]['label'] if profile_key else 'Measured package'})
    region = settings['regions'][zone]
    amount = region['base_cents'] + settings['handling_cents'] + billed_weight * region['per_lb_cents']
    if amount > 50000 or billed_weight > 250:
        result['reason'] = 'Large shipment: carrier quote required'
        return result
    estimated = any(source['basis'] == 'profile' for source in sources)
    measured = any(source['basis'] == 'measured' for source in sources)
    result.update(shipping_cents=amount, billable_weight_lb=billed_weight,
                  quote_required=False, method='estimated_ground', reason='',
                  uses_estimated_packaging=estimated, package_sources=sources,
                  package_basis='mixed' if estimated and measured else 'profile' if estimated else 'measured',
                  basis_note=('Uses standard packaging estimates where measurements are unavailable. '
                              if estimated else 'Uses recorded package measurements. ')
                  + 'Quantity and destination ZIP are included. PDS confirms the carrier and actual cost.')
    return result


def _orders_path(request):
    # Existing Render persistent volume; never write customer data in static/ or Git.
    root = Path(request.app.state.data_dir) / "pds_parts_store"
    root.mkdir(parents=True, exist_ok=True)
    return root / "orders.json"


@contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _load(path):
    if not path.exists():
        return []
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(items, list):
            return items
    except (OSError, ValueError):
        pass
    raise HTTPException(503, "Parts orders require manual storage review")


def _save(path, items):
    fd, tmp = tempfile.mkstemp(prefix="orders-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(items, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@router.get("")
def storefront(request: Request):
    return FileResponse(Path(request.app.state.project_root) / "static" / "pds_parts_store.html",
                        media_type="text/html", headers={"Cache-Control": "no-store"})


@router.get('/commercial')
def commercial_storefront(request: Request):
    return storefront(request)


@router.get('/residential')
def residential_storefront(request: Request):
    return FileResponse(Path(request.app.state.project_root) / "static" / "pds_parts_residential.html",
                        media_type="text/html", headers={"Cache-Control": "no-store"})


def _checkout_mode():
    try:
        key, _, _ = _payment_settings()
        return "test" if key.startswith("sk_test_") else "live"
    except HTTPException:
        return "off"


def _checkout_ready():
    return _checkout_mode() != "off"


@router.get("/api/catalog")
def catalog(request: Request, q: str = "", category: str = "All", limit: int = 10000, segment: str = "all"):
    if len(q) > 120 or category not in ("All", *CATEGORIES) or segment not in ("all", "commercial", "residential"):
        raise HTTPException(422, "Invalid search")
    items = [p for p in _catalog(request) if _in_segment(p, segment)]
    if category != "All":
        items = [p for p in items if p["category"] == category]
    words = q.casefold().strip()
    if words:
        items = [p for p in items if words in " ".join((p["description"], p["part_number"], p["manufacturer"], p["category"])).casefold()]
    return {"items": items[:max(1, min(limit, 20000))], "categories": [x for x in CATEGORIES if any(p["category"] == x for p in items)],
            "matching": len(items), "checkout_enabled": _checkout_ready(),
            "shipping_note": "Usually ships in 1–3 business days after order confirmation. Manufacturer and specialty items may take longer. Shipping dates are confirmed by email.",
            "checkout_mode": _checkout_mode(),
            "tax_mode": "sandbox_no_tax" if (_checkout_mode() == "test" and _enabled("PDS_PARTS_STORE_TEST_NO_TAX")) else "automatic"}


@router.get('/api/catalog/{part_id}/documents')
def part_documents(part_id: str, request: Request, segment: str = 'commercial'):
    """Public references only for an actual current storefront part."""
    if segment not in ('commercial', 'residential'):
        raise HTTPException(422, 'Invalid storefront')
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,90}', part_id):
        raise HTTPException(404, 'Part not found')
    rows = [row for row in _raw_items(request) if str(row.get('id')) == part_id]
    # Ambiguous IDs and hidden/archived/service records never reveal a mapping.
    if len(rows) != 1:
        raise HTTPException(404, 'Part not found')
    part = _public_item(rows[0])
    if not part or not _in_segment(part, segment):
        raise HTTPException(404, 'Part not found')
    from app.services.pds_public_documents import documents_for_part
    result = documents_for_part(request.app.state.project_root,
                                rows[0].get('manufacturer'), rows[0].get('part_number'))
    return JSONResponse({'part_id': part_id, **result}, headers={
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


@router.get("/image/{part_id}")
def public_part_image(part_id: str, request: Request):
    # Publicly serve ONLY a PDS image referenced by an actual current catalog part.
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,90}", part_id):
        raise HTTPException(404, "Image not found")
    row = next((x for x in _raw_items(request) if str(x.get("id")) == part_id), None)
    if not row:
        raise HTTPException(404, "Image not found")
    path_value = str(row.get("image_url") or "")
    if not path_value.startswith("/moses/part-image/pds/"):
        raise HTTPException(404, "Image not found")
    name = path_value.rsplit("/", 1)[-1]
    if not IMAGE_NAME.fullmatch(name):
        raise HTTPException(404, "Image not found")
    path = Path(request.app.state.data_dir) / "business_workspaces" / "pds" / "part_images" / name
    if not path.is_file():
        raise HTTPException(404, "Image not found")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})


class Line(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    qty: int = Field(ge=1, le=20)


class Cart(BaseModel):
    lines: list[Line] = Field(min_length=1, max_length=15)
    token: uuid.UUID
    name: str = Field(default='', max_length=120)
    email: str = Field(default='', max_length=254)
    phone: str = Field(default='', max_length=40)
    postal_code: str = Field(default='', max_length=16)


class OrderRequest(BaseModel):
    lines: list[Line] = Field(min_length=1, max_length=15)
    token: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=5, max_length=254)
    phone: str = Field(default='', max_length=40)
    postal_code: str = Field(default='', max_length=16)
    note: str = Field(default='', max_length=800)
    website: str = Field(default='', max_length=200)  # honeypot
    shipping_line1: str = Field(default='', max_length=150)
    shipping_line2: str = Field(default='', max_length=150)
    shipping_city: str = Field(default='', max_length=100)
    shipping_state: str = Field(default='', max_length=40)


def _price_lines(request, entries):
    products = {p['id']: p for p in _catalog(request)}
    if len({line.id for line in entries}) != len(entries):
        raise HTTPException(422, 'Duplicate products in cart')
    lines = []
    for entry in entries:
        p = products.get(entry.id)
        if p is None or p['price_cents'] is None:
            raise HTTPException(409, 'A selected item needs a current price review')
        if p['inquiry_only']:
            raise HTTPException(409, 'This part requires a direct quote and core review. Remove it from the cart.')
        lines.append({**{k: p[k] for k in ('id', 'description', 'part_number', 'manufacturer', 'price_cents', 'price_unit')}, 'qty': entry.qty})
    if sum(x['price_cents'] * x['qty'] for x in lines) > 2000000:
        raise HTTPException(422, 'Large orders require a manual quote')
    return lines


@router.post('/api/cart-quote')
def cart_quote(request: Request, payload: Cart):
    """Read-only, authoritative preview. Never trust browser prices or quantities."""
    lines = _price_lines(request, payload.lines)
    subtotal = sum(p['price_cents'] * p['qty'] for p in lines)
    mode = _checkout_mode()
    estimate = _shipping_estimate(request, lines, payload.postal_code)
    shipping = estimate['shipping_cents']
    if (shipping is None and mode == 'test' and
            _enabled('PDS_PARTS_STORE_LEGACY_SANDBOX_SHIPPING')):
        try:
            _, shipping, _ = _payment_settings()
        except HTTPException:
            pass
    payment_available = mode != 'off' and shipping is not None and subtotal + shipping >= 50
    return {'lines': lines, 'subtotal_cents': subtotal, 'shipping_cents': shipping,
            'shipping_estimate': estimate,
            'before_tax_cents': subtotal + shipping if shipping is not None else None,
            'tax_note': 'Calculated at Stripe checkout' if payment_available else 'Confirmed before payment',
            'checkout_mode': mode if payment_available else 'off',
            'payment_available': payment_available}



class PartInquiry(BaseModel):
    part_id: str = Field(min_length=1, max_length=100)
    qty: int = Field(ge=1, le=20)
    token: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=5, max_length=254)
    phone: str = Field(default='', max_length=40)
    note: str = Field(default='', max_length=800)
    website: str = Field(default='', max_length=200)


@router.post('/api/part-inquiries', status_code=201)
def part_inquiry(request: Request, payload: PartInquiry):
    """Capture a specialty-part inquiry. Never bill for an unverified core."""
    from datetime import timedelta
    if payload.website:
        return {'ok': True, 'message': 'Inquiry received'}
    email = payload.email.strip().lower()
    name = payload.name.strip()
    if not name or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        raise HTTPException(422, 'Enter a name and valid email')
    if any(ord(c) < 32 and c not in '\t\r\n' for c in
           (payload.note + payload.name + payload.phone)):
        raise HTTPException(422, 'Invalid inquiry details')
    row = next((p for p in _catalog(request) if p['id'] == payload.part_id), None)
    if row is None:
        raise HTTPException(404, 'Part not found')
    # Inquiries are also supported for ordinary products where a buyer
    # wants to confirm suitability before paying.
    line = {k: row[k] for k in ('id', 'description', 'part_number',
                                'manufacturer', 'price_cents')}
    line['qty'] = payload.qty
    token = str(payload.token)
    path = _orders_path(request)
    with _locked(path):
        rows = _load(path)
        existing = next((r for r in rows if r.get('token') == token), None)
        if existing:
            if (existing.get('customer_email') != email or
                    existing.get('lines') != [line] or
                    existing.get('kind') != 'part_inquiry'):
                raise HTTPException(409, 'Inquiry reference was already used')
            return {'ok': True, 'reference': existing['id'][:8], 'duplicate': True}
        recent = 0
        cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
        for previous in rows:
            if str(previous.get('customer_email') or '').lower() != email:
                continue
            try:
                when = datetime.fromisoformat(str(previous.get('created_at', '')).replace('Z', '+00:00'))
                if when.tzinfo and when >= cutoff:
                    recent += 1
            except ValueError:
                pass
        if recent >= 5:
            raise HTTPException(429, 'Too many inquiries. Please contact PDS directly.')
        # Private reference for staff; NOT a billed line item or a quoted fee.
        master = next((m for m in _raw_items(request) if str(m.get('id')) == row['id']), {})
        core_estimate_cents = None
        if str(master.get('core_charge') or '').strip():
            try:
                core_amount = Decimal(str(master['core_charge']))
                if (core_amount.is_finite() and core_amount >= 0 and
                        core_amount * 100 == (core_amount * 100).to_integral_value()):
                    core_estimate_cents = int(core_amount * 100) * payload.qty
            except (InvalidOperation, ValueError, TypeError):
                pass
        stamp = _now()
        record = {'id': uuid.uuid4().hex, 'token': token, 'kind': 'part_inquiry',
                  'created_at': stamp, 'updated_at': stamp, 'state': 'needs_quote',
                  'lines': [line], 'subtotal_cents': None, 'shipping_cents': None,
                  'currency': 'usd', 'customer_name': name, 'customer_email': email,
                  'customer_phone': payload.phone.strip(),
                  'customer_note': payload.note.strip(),
                  'core_review_required': row['core_review'],
                  'core_estimate_cents': core_estimate_cents,
                  'core_return_status': 'unconfirmed' if row['core_review'] else 'not_applicable',
                  'customer_price_estimate_cents': (
                      (row['price_cents'] or 0) * payload.qty
                      if row['price_cents'] is not None else None),
                  'paid_at': None, 'test_mode': False}
        rows.append(record)
        _save(path, rows)
    return {'ok': True, 'reference': record['id'][:8],
            'payment_received': False, 'core_review_required': row['core_review']}


@router.get('/api/checkout-status')
def checkout_status(request: Request, session_id: str = Query(min_length=15, max_length=255)):
    """Non-sensitive payment-return status; only signed webhooks mark orders paid."""
    if not re.fullmatch(r'cs_(?:test|live)_[a-zA-Z0-9_]{5,250}', session_id):
        raise HTTPException(404, 'Order not found')
    path = _orders_path(request)
    with _locked(path):
        match = next((r for r in _load(path) if r.get('stripe_session_id') == session_id), None)
    if not match:
        raise HTTPException(404, 'Order not found')
    state = str(match.get('state') or '')
    return {'reference': str(match['id'])[:8],
            'payment_status': 'paid' if match.get('paid_at') else 'pending',
            'order_status': state if state in STATES else 'processing',
            'test_mode': bool(match.get('test_mode'))}


@router.post('/api/order-requests', status_code=201)
def request_order(request: Request, payload: OrderRequest):
    """No charge or supplier order. Request status is never treated as paid."""
    from datetime import timedelta
    if payload.website:
        return {'ok': True, 'message': 'Request received'}
    name, email = payload.name.strip(), payload.email.strip().lower()
    if not name or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        raise HTTPException(422, 'Enter your name and a valid email address')
    if any(ord(c) < 32 and c not in '\n\t\r' for c in payload.note):
        raise HTTPException(422, 'Invalid request note')
    ship_fields = (payload.shipping_line1, payload.shipping_line2,
                   payload.shipping_city, payload.shipping_state)
    if any(ord(c) < 32 for f in ship_fields for c in f):
        raise HTTPException(422, 'Invalid shipping address')
    if (payload.shipping_line1 or payload.shipping_city or payload.shipping_state) and not (
            payload.shipping_line1.strip() and payload.shipping_city.strip() and
            payload.shipping_state.strip() and payload.postal_code.strip()):
        raise HTTPException(422, 'Complete shipping address required')
    lines = _price_lines(request, payload.lines)
    token = str(payload.token)
    path = _orders_path(request)
    with _locked(path):
        rows = _load(path)
        old = next((row for row in rows if row.get('token') == token), None)
        if old:
            if (old.get('lines') != lines or old.get('customer_email') != email or
                    str(old.get('postal_code') or '') != payload.postal_code.strip()):
                raise HTTPException(409, 'This order reference was already used')
            return {'ok': True, 'reference': old['id'][:8], 'duplicate': True}
        cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
        recent = 0
        for row in rows:
            if row.get('customer_email', '').lower() != email:
                continue
            try:
                stamp = datetime.fromisoformat(str(row.get('created_at', '')).replace('Z', '+00:00'))
                if stamp.tzinfo and stamp >= cutoff:
                    recent += 1
            except ValueError:
                pass
        if recent >= 5:
            raise HTTPException(429, 'Too many requests; please contact our parts team')
        now = _now()
        estimate = _shipping_estimate(request, lines, payload.postal_code)
        record = {'id': uuid.uuid4().hex, 'token': token, 'created_at': now,
                  'updated_at': now, 'requested_at': now, 'state': 'requested',
                  'lines': lines, 'subtotal_cents': sum(p['price_cents'] * p['qty'] for p in lines),
                  'shipping_cents': None, 'shipping_estimate_cents': estimate['shipping_cents'],
                  'shipping_estimate': estimate, 'actual_shipping_cents': None,
                  'currency': 'usd', 'customer_name': name, 'customer_email': email,
                  'customer_phone': payload.phone.strip(),
                  'postal_code': payload.postal_code.strip(), 'customer_note': payload.note.strip(),
                  'shipping_address': {'line1': payload.shipping_line1.strip(),
                                       'line2': payload.shipping_line2.strip(),
                                       'city': payload.shipping_city.strip(),
                                       'state': payload.shipping_state.strip(),
                                       'postal_code': payload.postal_code.strip(), 'country': 'US'},
                  'paid_at': None}
        rows.append(record)
        _save(path, rows)
    return {'ok': True, 'reference': record['id'][:8], 'payment_received': False}


def _checkout_payload(order, origin, shipping):
    fields = {"mode": "payment", "payment_method_types[0]": "card",
              "client_reference_id": order["id"],
              "metadata[pds_parts_order_id]": order["id"],
              "success_url": origin + "/pds-parts?payment=success&session_id={CHECKOUT_SESSION_ID}",
              "cancel_url": origin + "/pds-parts?payment=cancel",
              "shipping_address_collection[allowed_countries][0]": "US",
              "phone_number_collection[enabled]": "true",
              "automatic_tax[enabled]": "false" if (
                  _enabled("PDS_PARTS_STORE_TEST_NO_TAX") and
                  (os.getenv("PDS_PARTS_STORE_STRIPE_SECRET_KEY") or os.getenv("STRIPE_SECRET_KEY", "")).startswith("sk_test_")
              ) else "true",  # Test-only bypass; production always requires Stripe Tax.
              "shipping_options[0][shipping_rate_data][type]": "fixed_amount",
              "shipping_options[0][shipping_rate_data][fixed_amount][amount]": str(shipping),
              "shipping_options[0][shipping_rate_data][fixed_amount][currency]": "usd",
              "shipping_options[0][shipping_rate_data][display_name]": "Standard shipping"}
    if order.get('customer_email'):
        fields['customer_email'] = order['customer_email']
    for i, line in enumerate(order["lines"]):
        pre = f"line_items[{i}]"
        fields[f"{pre}[price_data][currency]"] = "usd"
        fields[f"{pre}[price_data][unit_amount]"] = str(line["price_cents"])
        fields[f"{pre}[price_data][product_data][name]"] = (line["manufacturer"] + " " + line["part_number"]).strip()[:160] or line["description"][:160]
        fields[f"{pre}[quantity]"] = str(line["qty"])
    return fields


def _stripe_session(key, order, origin, shipping):
    body = urlencode(_checkout_payload(order, origin, shipping)).encode()
    req = UrlRequest("https://api.stripe.com/v1/checkout/sessions", body, {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/x-www-form-urlencoded",
        "Idempotency-Key": "pds-parts-" + order["id"],
    }, method="POST")
    with urlopen(req, timeout=15) as response:
        return json.loads(response.read(100000))


@router.post("/api/checkout")
def checkout(request: Request, cart: Cart):
    key, shipping, origin = _payment_settings()
    lines = _price_lines(request, cart.lines)
    estimate = _shipping_estimate(request, lines, cart.postal_code)
    if estimate['quote_required']:
        if not (key.startswith('sk_test_') and _enabled('PDS_PARTS_STORE_LEGACY_SANDBOX_SHIPPING')):
            raise HTTPException(409, estimate['reason'] + '. Submit an order request for confirmation.')
    else:
        shipping = estimate['shipping_cents']
    subtotal = sum(line['price_cents'] * line['qty'] for line in lines)
    # USD minimum applies to the payment, not an individual unit price.
    # https://docs.stripe.com/currencies#minimum-and-maximum-charge-amounts
    if subtotal + shipping < 50:
        raise HTTPException(409, 'Card payment requires at least $0.50 including shipping. Submit an order request instead.')
    name, email, phone = cart.name.strip(), cart.email.strip().lower(), cart.phone.strip()
    if email and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        raise HTTPException(422, 'Enter a valid email address')
    if any(ord(ch) < 32 for field in (name, email, phone, cart.postal_code) for ch in field):
        raise HTTPException(422, 'Invalid contact details')
    token = str(cart.token)
    path = _orders_path(request)
    # Lock held through provider response. A retried token cannot create a second session.
    with _locked(path):
        orders = _load(path)
        previous = next((x for x in orders if x.get("token") == token), None)
        if previous:
            if (previous.get("lines") != lines or previous.get("shipping_cents") != shipping
                    or str(previous.get('postal_code') or '') != cart.postal_code.strip()):
                raise HTTPException(409, "Cart changed; refresh checkout")
            if previous.get("state") == "checkout_pending" and previous.get("checkout_url"):
                return {"checkout_url": previous["checkout_url"], "reference": previous["id"][:8]}
            raise HTTPException(409, "Existing checkout needs review; do not retry payment")
        record = {"id": uuid.uuid4().hex, "token": token, "created_at": _now(),
                  "updated_at": _now(), "state": "creating", "lines": lines,
                  "subtotal_cents": subtotal, "shipping_cents": shipping, "currency": "usd",
                  "shipping_estimate": estimate, "shipping_estimate_cents": shipping,
                  "actual_shipping_cents": None,
                  "customer_name": name, "customer_email": email,
                  "customer_phone": phone, "postal_code": cart.postal_code.strip(),
                  "test_mode": key.startswith("sk_test_")}
        orders.append(record)
        _save(path, orders)
        try:
            session = _stripe_session(key, record, origin, shipping)
            session_id = str(session.get("id") or "")
            checkout_url = str(session.get("url") or "")
            url = urlsplit(checkout_url)
            expected_prefix = "cs_live_" if key.startswith("sk_live_") else "cs_test_"
            if (not session_id.startswith(expected_prefix) or url.scheme != "https"
                    or url.hostname not in ("checkout.stripe.com", "checkout.stripe.dev")
                    or session.get("mode") != "payment" or session.get("currency") != "usd"
                    or (session.get("amount_subtotal") is not None and session.get("amount_subtotal") != subtotal)):
                raise ValueError("Stripe checkout mismatch")
        except Exception:
            record.update(state="checkout_uncertain", updated_at=_now())
            _save(path, orders)
            raise HTTPException(503, "Checkout needs review. Please contact PDS before retrying payment.")
        record.update(state="checkout_pending", checkout_url=checkout_url,
                      stripe_session_id=session_id, updated_at=_now())
        _save(path, orders)
    return {"checkout_url": checkout_url, "reference": record["id"][:8]}


def _signed_event(raw: bytes, signature: str, secret: str):
    if not secret or len(raw) > 300000:
        raise HTTPException(400, "Invalid Stripe event")
    chunks = [p.strip().split("=", 1) for p in signature.split(",") if "=" in p]
    timestamps = [v for k, v in chunks if k == "t"]
    signatures = [v for k, v in chunks if k == "v1"]
    if len(timestamps) != 1 or not signatures:
        raise HTTPException(400, "Invalid signature")
    try:
        stamp = int(timestamps[0])
    except ValueError as exc:
        raise HTTPException(400, "Invalid signature time") from exc
    if abs(time.time() - stamp) > 300:
        raise HTTPException(400, "Signature expired")
    calculated = hmac.new(secret.encode(), str(stamp).encode() + b"." + raw, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(calculated, x) for x in signatures):
        raise HTTPException(400, "Invalid signature")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise HTTPException(400, "Invalid Stripe payload") from exc


@router.post("/api/stripe-webhook")
async def stripe_webhook(request: Request):
    raw = await request.body()
    signature = request.headers.get("stripe-signature", "")
    secret = os.getenv("PDS_PARTS_STORE_STRIPE_WEBHOOK_SECRET", "")
    event = _signed_event(raw, signature, secret)
    if event.get("type") not in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        return {"received": True, "processed": False}
    session = event.get("data", {}).get("object", {})
    if session.get("payment_status") != "paid":
        return {"received": True, "processed": False}
    order_id = str(session.get("client_reference_id") or "")
    session_id = str(session.get("id") or "")
    if not order_id or not session_id or str(session.get("currency")) != "usd":
        raise HTTPException(400, "Unexpected Stripe session")
    path = _orders_path(request)
    with _locked(path):
        orders = _load(path)
        order = next((x for x in orders if x["id"] == order_id), None)
        if not order:
            raise HTTPException(404, "Order not found")
        if (order.get("stripe_session_id") != session_id
                or str(session.get("metadata", {}).get("pds_parts_order_id")) != order_id):
            raise HTTPException(409, "Payment does not match order")
        if (bool(event.get("livemode")) != session_id.startswith("cs_live_")
                or bool(order.get("test_mode")) == bool(event.get("livemode"))):
            raise HTTPException(409, "Stripe payment mode mismatch")
        # Check Stripe's authoritative breakdown, not the redirect URL or a
        # browser-supplied amount. Tax can vary by customer's shipping address.
        details = session.get("total_details") or {}
        amount_subtotal = session.get("amount_subtotal")
        amount_shipping = details.get("amount_shipping")
        amount_tax = details.get("amount_tax")
        total = session.get("amount_total")
        if (not isinstance(amount_subtotal, int) or amount_subtotal != order["subtotal_cents"]
                or not isinstance(amount_shipping, int) or amount_shipping != order["shipping_cents"]
                or not isinstance(amount_tax, int) or amount_tax < 0
                or not isinstance(total, int)
                or total != amount_subtotal + amount_shipping + amount_tax):
            raise HTTPException(409, "Payment total needs reconciliation")
        if order["state"] in STATES:
            return {"received": True, "processed": False, "duplicate": True}
        if order["state"] != "checkout_pending":
            raise HTTPException(409, "Order requires manual review")
        details = session.get("customer_details") or {}
        collected = session.get("collected_information") or {}
        ship = collected.get("shipping_details") or session.get("shipping_details") or {}
        verified_address = ship.get("address") or details.get("address") or {}
        submitted_zip = str(order.get('postal_code') or '').strip()
        confirmed_zip = str(verified_address.get('postal_code') or '').strip()
        changed_zip = bool(submitted_zip and submitted_zip != confirmed_zip)
        # The buyer may change the destination at hosted Stripe checkout.
        # Capture successful payment, but pause shipment on a different ZIP.
        order.update(state="needs_review" if changed_zip else "paid",
                     shipping_address_changed=changed_zip, paid_at=_now(), updated_at=_now(),
                     tax_cents=amount_tax, total_cents=total,
                     stripe_payment_intent=str(session.get("payment_intent") or ""),
                     customer_email=str(details.get("email") or order.get("customer_email") or "")[:254],
                     customer_phone=str(details.get("phone") or order.get("customer_phone") or "")[:45],
                     shipping_name=str(ship.get("name") or details.get("name") or "")[:150],
                     shipping_address=verified_address)
        _save(path, orders)
    return {"received": True, "processed": True}


def _public_order_rows(request):
    path = _orders_path(request)
    with _locked(path):
        orders = list(reversed(_load(path)))
    # Omit internal token and hosted checkout session URL.
    public = []
    for row in orders[:1000]:
        safe = {k: v for k, v in row.items() if k not in ('token', 'checkout_url')}
        safe['test_mode'] = bool(row.get('test_mode') or str(row.get('stripe_session_id') or '').startswith('cs_test_'))
        public.append(safe)
    return {'items': public}


@router.get('/api/sdc/orders')
def sdc_order_report(request: Request):
    _sdc_sales_admin(request)
    return _public_order_rows(request)


@router.get("/orders")
def order_manager(request: Request):
    _admin(request)
    return FileResponse(Path(request.app.state.project_root) / "static" / "pds_parts_orders.html",
                        media_type="text/html", headers={"Cache-Control": "no-store"})


@router.get("/api/orders")
def list_orders(request: Request):
    _admin(request)
    return _public_order_rows(request)


class OrderUpdate(BaseModel):
    status: str
    tracking: str = Field(default='', max_length=160)
    carrier: str = Field(default='', max_length=80)
    eta_date: str = Field(default='', max_length=10)
    staff_notes: str = Field(default='', max_length=1600)
    actual_shipping_usd: str | None = Field(default=None, max_length=20)


def _update_fulfillment(order_id, payload, request):
    if not re.fullmatch(r'[0-9a-f]{32}', order_id):
        raise HTTPException(404, 'Order not found')
    if payload.eta_date:
        from datetime import date
        try:
            date.fromisoformat(payload.eta_date)
        except ValueError as exc:
            raise HTTPException(422, 'Invalid estimated delivery date') from exc
    path = _orders_path(request)
    with _locked(path):
        orders = _load(path)
        order = next((x for x in orders if x.get('id') == order_id), None)
        if not order:
            raise HTTPException(404, 'Order not found')
        if order['state'] not in STATES:
            raise HTTPException(409, 'Checkout is not confirmed')
        paid = bool(order.get('paid_at'))
        statuses = ('paid', 'supplier_ordered', 'shipped', 'completed', 'needs_review') if paid else ('requested', 'needs_quote', 'contacted', 'needs_review', 'cancelled')
        if payload.status not in statuses:
            raise HTTPException(409, 'Confirm payment before fulfillment')
        actual_shipping_cents = order.get('actual_shipping_cents')
        if payload.actual_shipping_usd is not None:
            raw_amount = payload.actual_shipping_usd.strip()
            if raw_amount:
                cents = 0 if raw_amount in ('0', '0.0', '0.00') else _cents(raw_amount)
                if cents is None or cents > 500000:
                    raise HTTPException(422, 'Actual shipping must be a valid amount in USD')
                actual_shipping_cents = cents
            else:
                actual_shipping_cents = None
        before = order['state']
        order.update(actual_shipping_cents=actual_shipping_cents,
                     state=payload.status, tracking=payload.tracking.strip(),
                     carrier=payload.carrier.strip(), eta_date=payload.eta_date.strip(),
                     staff_notes=payload.staff_notes.strip(), updated_at=_now(),
                     updated_by=str(request.state.auth_user.get('id') or '')[:90])
        if payload.status == 'shipped' and before != 'shipped':
            order['shipped_at'] = _now()
        history = order.setdefault('history', [])
        history.append({'at': _now(), 'status': payload.status, 'by': order['updated_by']})
        order['history'] = history[-100:]
        _save(path, orders)
    return {'ok': True, 'status': order['state'], 'paid': paid}


@router.patch('/api/orders/{order_id}')
def update_order(order_id: str, payload: OrderUpdate, request: Request):
    _admin(request)
    return _update_fulfillment(order_id, payload, request)


@router.patch('/api/sdc/orders/{order_id}')
def sdc_update_order(order_id: str, payload: OrderUpdate, request: Request):
    _sdc_sales_admin(request)
    return _update_fulfillment(order_id, payload, request)
