"""Keep background responses from restoring a workspace the operator has left."""
from copy import deepcopy

from starlette.middleware.sessions import SessionMiddleware
from app.services.staff_sessions import lock_idle


class WorkspaceSessionMiddleware(SessionMiddleware):
    def __init__(self, app, **options):
        async def remember_session(scope, receive, send):
            if scope["type"] == "http":
                session = scope["session"]
                scope["session_on_entry"] = deepcopy(dict(session))
                lock_idle(session)
                if session and (scope.get("path")=="/ui" or (b"sec-fetch-mode",b"navigate") in scope.get("headers",())):
                    # Starlette writes changed sessions only. Preserve foreground renewal.
                    session.update(dict(session))
            await app(scope, receive, send)

        super().__init__(remember_session, **options)

    async def __call__(self, scope, receive, send):
        from app.services.public_boundary import protect
        return await protect(scope, receive, send, self._session_request, self.session_cookie)

    async def _session_request(self, scope, receive, send):
        navigation = (b"sec-fetch-mode", b"navigate") in scope.get("headers", ())
        if scope["type"] != "http" or navigation or scope.get("path") == "/ui":
            return await super().__call__(scope, receive, send)

        async def send_response(message):
            # Starlette also renews an unchanged cookie on a read. An old JSON response
            # finishing after a workspace switch can otherwise roll back the new cookie.
            if (message["type"] == "http.response.start" and scope.get("session")
                    and scope["session"] == scope["session_on_entry"]):
                cookie = self.session_cookie.encode("ascii") + b"="
                message = dict(message, headers=[
                    (key, value) for key, value in message["headers"]
                    if not (key.lower() == b"set-cookie" and value.startswith(cookie))
                ])
            await send(message)

        await super().__call__(scope, receive, send_response)
