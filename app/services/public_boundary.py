"""Keep public storefront requests independent of the employee's signed workspace."""
import os
import re
from base64 import b64encode
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

_PAGES = {
    '/software', '/software/learning', '/software/custom', '/software/contact',
    '/saddleback/doors', '/learning', '/pds-parts', '/pds-parts/commercial', '/pds-parts/residential',
    '/learning/business', '/static/atlas_courses/business.html',
    '/static/atlas_courses/index.html', '/static/atlas_courses/course.i18n.html',
    '/static/sdc_doors.html', '/static/pds_parts_store.html', '/static/pds_parts_residential.html',
}
_READ = {
    '/api/software/packages', '/pds-parts/api/catalog', '/pds-parts/api/checkout-status',
    '/api/atlas-learning/catalog', '/api/atlas-learning/me',
}
_SUBMIT = {
    '/doorks-assistant/public/atlas-chat', '/api/saddleback/door-quotes', '/api/software/inquiries',
    '/pds-parts/api/cart-quote', '/pds-parts/api/part-inquiries', '/pds-parts/api/order-requests',
    '/pds-parts/api/checkout', '/api/atlas-learning/login', '/api/atlas-learning/logout',
    '/api/atlas-learning/checkout',
}
_INLINE = {
    '/saddleback/doors': 'sdc_doors.html', '/pds-parts': 'pds_parts_store.html',
    '/pds-parts/commercial': 'pds_parts_store.html', '/pds-parts/residential': 'pds_parts_residential.html',
}
_INLINE.update({'/static/' + filename: filename for filename in tuple(_INLINE.values())})


def foreign_write(scope):
    """A browser write with an employee session must originate in this application."""
    if scope.get('method') in ('GET','HEAD','OPTIONS'):
        return False
    headers = Headers(scope=scope)
    if headers.get('sec-fetch-site','').lower() in ('cross-site','same-site'):
        return True
    origins = headers.getlist('origin')
    if not origins:
        return False
    scheme = scope.get('scheme','http')
    if os.getenv('RENDER','').lower() == 'true' or os.getenv('DOORKS_HTTPS_ONLY','').lower() == 'true':
        scheme = 'https'
    host = headers.get('host','').lower()
    return len(origins) != 1 or not host or origins[0].lower() != scheme + '://' + host


@lru_cache(maxsize=4)
def _scripts(filename):
    # Hash only executable blocks in the immutable packaged HTML, never response or submitted data.
    if not filename:
        return ''
    page = (Path(__file__).resolve().parents[2] / 'static' / filename).read_text(encoding='utf-8')
    blocks = re.findall(r'<script>(.*?)</script>',page,re.S)
    return ''.join(" 'sha256-"+b64encode(sha256(b.encode()).digest()).decode()+"'" for b in blocks)


def _public_request(scope, path):
    # Preserve the separate course login only on learner endpoints. Public POSTs and
    # private GETs can share the same URL, so this must be method-specific.
    headers = []
    for name,value in scope['headers']:
        if name.lower() == b'cookie':
            if path.startswith('/api/atlas-learning/'):
                for cookie in value.split(b';'):
                    if cookie.strip().partition(b'=')[0] in (b'atlas_learner_test',b'atlas_learner_live'):
                        headers.append((name,cookie.strip()))
        elif name.lower() not in (b'authorization',b'x-api-key'):
            headers.append((name,value))
    return dict(scope,headers=headers)


async def protect(scope,receive,send,dispatch,cookie):
    if scope['type'] != 'http':
        return await dispatch(scope,receive,send)
    path = scope['path'].rstrip('/') or '/'
    read = scope['method'] in ('GET','HEAD')
    page = read and (path in _PAGES or re.fullmatch(r'/learning/course/[^/]+',path))
    public = (page or read and (path in _READ or path.startswith('/pds-parts/image/') or
              re.fullmatch(r'/pds-parts/api/catalog/[^/]+/documents',path)) or
              scope['method']=='POST' and path in _SUBMIT or
              path.startswith('/api/atlas-learning/courses/') or path.startswith('/api/atlas-learning/orders/'))
    if public:
        scope = _public_request(scope,path)
    # Registration retains its gated staff-only test-mode path. Import and
    # private storefront management always go through their original guards.
    staff = any(piece.strip().partition(b'=')[0] == cookie.encode('ascii')
                for value in Headers(scope=scope).getlist('cookie')
                for piece in value.encode('latin-1').split(b';'))
    if (staff or path.startswith('/auth/')) and foreign_write(scope):
        error = JSONResponse({'detail':'Open Doorks directly and retry this change.'},status_code=403,
                             headers={'Cache-Control':'no-store'})
        return await error(scope,receive,send)

    async def response(message):
        if message['type']=='http.response.start':
            headers = MutableHeaders(scope=message)
            headers.setdefault('X-Content-Type-Options','nosniff')
            headers.setdefault('Referrer-Policy','no-referrer')
            if path.startswith('/api/atlas-learning/') or path.startswith('/auth/') or (
                    staff and not path.startswith('/static/')) or 'set-cookie' in headers:
                headers['Cache-Control']='private, no-store'
            if page:
                scripts = _scripts(_INLINE.get(path))
                headers['Content-Security-Policy'] = (
                    "default-src 'self'; script-src 'self'"+scripts+"; style-src 'self' 'unsafe-inline'; "
                    "img-src 'self' data: blob: https:; media-src 'self' blob:; font-src 'self' data:; "
                    "base-uri 'self'; object-src 'none'; form-action 'self'; frame-ancestors 'self'")
                headers.setdefault('X-Frame-Options','SAMEORIGIN')
            elif path in ('/','/ui') or staff and headers.get('content-type','').startswith('text/html'):
                headers.setdefault('X-Frame-Options','SAMEORIGIN')
                headers.setdefault('Content-Security-Policy',"frame-ancestors 'self'; base-uri 'self'")
        await send(message)
    return await dispatch(scope,receive,response)
