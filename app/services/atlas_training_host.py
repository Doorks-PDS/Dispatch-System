"""Private course installation and the separate Atlas learner directory."""
import hashlib
import io
import json
import os
import re
import secrets
import time
import zipfile
from functools import lru_cache
from pathlib import Path

from app.services.atlas_training_policy import Actor, LearningError, LearningService, SQLiteStore, need, private_keys

REGISTRY = Path(__file__).resolve().parents[1] / 'assets/atlas_training/registry.json'
REG = json.loads(REGISTRY.read_text())
WORKBOOK = next(name for name in REG['privateFiles'] if name.endswith('.pdf'))


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def import_payload(upload):
    """Accept the protected import ZIP or the complete Learning handoff from the course author."""
    try:
        with zipfile.ZipFile(io.BytesIO(upload)) as archive:
            inner = [info for info in archive.infolist()
                     if info.filename.split('/')[-1] == 'Atlas_Multilingual_Private_Import.zip']
            if inner:
                need(len(inner) == 1 and inner[0].file_size <= 8_000_000,
                     'input', 'Choose the verified Atlas private import ZIP')
                return archive.read(inner[0])
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise LearningError('input', 'Choose an Atlas Learning release ZIP') from exc
    need(len(upload) <= 8_000_000, 'input', 'Choose the private import inside the course handoff')
    return upload


def install(root, data):
    """Write a verified release into a versioned private directory on the persistent disk."""
    import tempfile
    target = root / 'editions' / REG['version']
    root.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        staged = Path(scratch) / 'verified'
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for name, expected in REG['privateFiles'].items():
                    info = archive.getinfo(name)
                    need(info.file_size < 4_000_000, 'input', 'Invalid course file size')
                    content = archive.read(info)
                    need(hashlib.sha256(content).hexdigest()==expected,'input','Course package differs from the release')
                    path = staged / name
                    path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_bytes(content)
        except (zipfile.BadZipFile, KeyError, RuntimeError) as exc:
            raise LearningError('input','Choose the complete Atlas Learning handoff ZIP') from exc
        target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists():
            try:
                staged.rename(target)
            except OSError:
                if not target.is_dir():
                    raise
        need(all((target/name).is_file() and hashlib.sha256((target/name).read_bytes()).hexdigest()==digest
                 for name,digest in REG['privateFiles'].items()),'configuration','Installed course verification failed')
    return target


def installed_edition(data_dir):
    if not data_dir:
        return None
    editions = Path(data_dir) / 'atlas_training' / 'editions'
    # Import verifies every file before atomically publishing the edition directory.
    for version in (REG['version'], '1.0.0-rc2'):
        if (editions / version).is_dir():
            return version
    return None


def checkout_links(mode):
    """Read public-product payment configuration without loading any learner data.

    Invalid or missing links should disable only the affected checkout, never
    prevent a paid learner from opening a course. URLs stay on the server.
    """
    need(mode in ('test', 'live'), 'configuration', 'Unknown checkout environment')
    env = 'ATLAS_TRAINING_' + mode.upper()
    if not os.getenv(env + '_WEBHOOK_SECRET', '').strip():
        return {}
    try:
        configured = json.loads(os.getenv(env + '_LINKS', '{}'))
    except ValueError:
        return {}
    if not isinstance(configured, dict):
        return {}
    links = {}
    for product in REG['products']:
        row = configured.get(product['id'])
        if product.get('salesChannel') == 'inquiry' or not isinstance(row, dict):
            continue
        url, identifier = row.get('url'), row.get('id')
        if not isinstance(url, str) or not re.fullmatch(r'https://buy[.]stripe[.]com/[A-Za-z0-9_-]{1,160}', url):
            continue
        if url.startswith('https://buy.stripe.com/test_') != (mode == 'test'):
            continue
        if isinstance(identifier, str) and re.fullmatch(r'plink_[A-Za-z0-9_-]+', identifier):
            links[product['id']] = {'url': url, 'id': identifier}
    return links


@lru_cache(maxsize=8)
def host(data_dir, mode):
    need(mode in ('test','live'), 'configuration', 'Unknown checkout environment')
    root = Path(data_dir) / 'atlas_training'
    edition = root / 'editions' / REG['version']
    if not edition.is_dir():
        # The prior English edition remains available during a rolling content installation.
        previous = root / 'editions' / '1.0.0-rc2'
        english = ['content/' + c['id'].lower() + '.json' for c in REG['courses']] + [WORKBOOK]
        need(all((previous/name).is_file() and hashlib.sha256((previous/name).read_bytes()).hexdigest()
                 == REG['privateFiles'].get(name) for name in english),
             'configuration', 'The course edition is awaiting installation')
        edition = previous
    courses = {c['id']: json.loads((edition / 'content' / (c['id'].lower()+'.json')).read_bytes())
               for c in REG['courses']}
    catalog = json.loads(REGISTRY.read_text())
    catalog['version'] = edition.name
    catalog['checkoutEnabled'] = True
    for row in catalog['courses'] + catalog['products']:
        row['status'] = 'published'
    db = SQLiteStore(root / mode / 'learning.sqlite3')
    # Verified accounts can belong to exactly one learning organization.
    def member(org, user):
        return db.run(lambda st: st.get('members', {}).get(user, {}).get('org') == org)
    env = 'ATLAS_TRAINING_' + mode.upper()
    links = checkout_links(mode)
    secret = os.environ.get(env+'_WEBHOOK_SECRET','')
    service = LearningService(catalog, {c['id']+'@'+c['version']: private_keys(c) for c in courses.values()},
                              db, is_member=member, mode=mode, webhook_secret=secret,
                              enable_checkout=bool(links and secret))
    return service, courses, links, edition


def issue_session(state, user_id):
    token = secrets.token_urlsafe(32)
    sessions = state.setdefault('sessions', {})
    now = int(time.time())
    for key in [k for k,v in sessions.items() if v['until'] < now]:
        del sessions[key]
    sessions[token_hash(token)] = {'user':user_id,'until':now+30*86400}
    return token


def create_member(state, name, invite=''):
    members = state.setdefault('members', {})
    user = secrets.token_hex(12)
    org = user
    if invite:
        item = state.get('invites', {}).get(token_hash(invite))
        need(item and item['until'] > time.time(), 'access', 'Invitation expired or already used')
        order = state['orders'][item['order']]
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        need(order['state']=='paid' and datetime.fromisoformat(order['expiresAt'])>now and
             len(order['assignments'])<order['seats'], 'access', 'No active seat is available')
        org = order['organizationId']
        order['assignments'][user] = {'assignedAt':now.isoformat(),'assignedBy':order['purchaserId']}
        del state['invites'][token_hash(invite)]
    recovery = secrets.token_urlsafe(32)
    members[user] = {'name':name,'org':org,'role':'learner' if invite else 'manager'}
    state.setdefault('credentials', {})[token_hash(recovery)] = user
    return issue_session(state,user), recovery


def actor_from_session(state, token):
    record = state.get('sessions', {}).get(token_hash(token))
    need(record and record['until']>time.time(), 'authentication','Sign in to My learning')
    user = record['user']
    member = state['members'][user]
    return Actor(user, member['org'], member['role'])
