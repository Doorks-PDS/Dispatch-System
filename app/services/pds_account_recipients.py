"""Recipient suggestions for the PDS estimate and invoice editors."""
from app.services.pds_roles import ACCOUNT_ROLES
from app.services.pds_staff_email_613 import _active, _guard, _read_store, _valid_email, directory as legacy_directory


def directory(request):
    _guard(request)
    store = getattr(request.app.state, 'users_store', None)
    accounts = _read_store(store, 'Login directory')['items']
    if not accounts:
        # Legacy installations may still have an employee roster only.
        return legacy_directory(request)

    items = []
    seen = set()
    for account in sorted(accounts, key=lambda row: str(row.get('name') or row.get('username') or '').casefold()):
        address = _valid_email(account.get('email'))
        name = str(account.get('name') or account.get('username') or '').strip()
        if not (_active(account) and address and name and account.get('id')):
            continue
        if account.get('role') not in ACCOUNT_ROLES:
            continue
        if address.casefold() in seen:
            continue
        seen.add(address.casefold())
        items.append({'employee_id': str(account['id']), 'name': name, 'email': address,
                      'label': name + ' · Staff', 'source': 'login'})
    return {'workspace': 'pds', 'items': items, 'count': len(items)}
