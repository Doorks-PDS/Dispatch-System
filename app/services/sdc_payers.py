"""SDC expense identities are independent of the dispatch staff directory."""
from hashlib import sha256


PAYERS = {
    'sdc:jason-brewster': ('Jason Brewster', 'Jason Daniel Brewster', 'Jason Daniel Brewste', 'Jason D Brewster'),
    'sdc:reese-brewster': ('Reese Brewster', 'Reese Brewste'),
}


def name_key(value):
    return ' '.join(str(value or '').casefold().split())


NAMES = {name_key(name): key for key, names in PAYERS.items() for name in names}
# Previously the importer persisted a digest of the printed cardholder name.
OLD_CARD_IDS = {'cardholder:' + sha256(name.encode()).hexdigest()[:24]: key for name, key in NAMES.items()}


def saved_payer(identifier, name):
    if identifier in PAYERS or identifier == 'unassigned':
        return identifier
    return NAMES.get(name_key(name)) or OLD_CARD_IDS.get(identifier, 'unassigned')


def roster(user):
    me = NAMES.get(name_key(user.get('name'))) or NAMES.get(name_key(user.get('username')))
    result = {key: dict(id=key, name=names[0], kind='sdc', active=True, is_self=key == me)
              for key, names in PAYERS.items()}
    result['unassigned'] = dict(id='unassigned', name='Unassigned', kind='unassigned', active=True, is_self=False)
    return result
