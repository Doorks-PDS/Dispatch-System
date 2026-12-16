"""PDS operating mailbox and required business correspondence copies."""
from app.services.moses_delivery import _email
from app.services.moses_email_transport import merged_cc

MOSES = 'moses@prioritydoors.com'
OFFICE = ('estimates@prioritydoors.com', 'invoice@prioritydoors.com', 'reception@prioritydoors.com')


REMINDER_COPIES = ('invoice@prioritydoors.com', 'office@prioritydoors.com')


def reminder_copies(to):
    return merged_cc(to, (), REMINDER_COPIES)


def staff_email(request, *, mailbox=_email):
    user = getattr(request.state, 'auth_user', {}) or {}
    if not isinstance(user, dict):
        return ''
    address = mailbox(user.get('email'))
    if address:
        return address
    users = getattr(request.app.state, 'users_store', None)
    if users and user.get('id') and hasattr(users, 'get_by_id'):
        address = mailbox((users.get_by_id(user['id']) or {}).get('email'))
    if not address:
        employees = getattr(request.app.state, 'employees_store', None)
        from app.services.pds_staff_email_613 import _read_store
        rows = _read_store(employees, 'Employee directory')['items'] if employees and user.get('id') else []
        matches = [emp for emp in rows if emp.get('login_user_id') == user['id'] and emp.get('active') is not False]
        if len(matches) == 1:
            address = mailbox(matches[0].get('email'))
    return address or mailbox(user.get('username'))


def copies(request, to, selected=()):
    return merged_cc(to, selected, (*OFFICE, staff_email(request)))
