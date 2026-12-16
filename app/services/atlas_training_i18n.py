"""Explicit locale selection for private Atlas courses; no implicit translations.
Copy into app/services. Existing authenticated access and English server grading
remain authoritative. Select the locale BEFORE calling learner_payload().
"""
import copy
import hashlib
import json
from functools import lru_cache
from pathlib import Path
from app.services.atlas_training_policy import need,private_keys


def allowed_locale(registry,locale):
    need(isinstance(locale,str) and locale in registry.get('localeFiles',{}),
         'input','Choose one of the available course languages')
    return locale


def localized_course(registry,edition,canonical,locale):
    locale=allowed_locale(registry,locale)
    if locale=='en':
        return copy.deepcopy(canonical)
    name=registry['localeFiles'][locale].get(canonical['id'])
    need(name in registry['privateFiles'],'configuration','Course language is not installed')
    base=Path(edition).resolve();path=(base/name).resolve()
    need(path.is_relative_to(base),'configuration','Invalid course language path')
    data=_read_verified(str(path),registry['privateFiles'][name])
    need(data['id']==canonical['id'] and data['version']==canonical['version'],
         'configuration','Language edition has a different course identity')
    need([m['id'] for m in data['modules']]==[m['id'] for m in canonical['modules']]
         and [q['id'] for q in data['final']]==[q['id'] for q in canonical['final']]
         and private_keys(data)==private_keys(canonical),
         'configuration','Language edition has incompatible assessments')
    return copy.deepcopy(data)


@lru_cache(maxsize=100)
def _read_verified(path,expected):
    p=Path(path)
    need(p.is_file() and p.stat().st_size<4_000_000,'configuration','Course language file is unavailable')
    raw=p.read_bytes()
    need(hashlib.sha256(raw).hexdigest()==expected,'configuration','Course language verification failed')
    return json.loads(raw)


def localized_catalog(registry,locale):
    locale=allowed_locale(registry,locale)
    titles=registry['localeCatalog'][locale]
    rows=[]
    for c in registry['courses']:
        localized=titles[c['id']]
        # Only explicit public metadata, never lesson bodies or answer keys.
        row={k:c[k] for k in ('id','title','shortDescription','durationLabel','level')}
        row.update(title=localized['title'],shortDescription=localized['subtitle'])
        rows.append(row)
    return rows
