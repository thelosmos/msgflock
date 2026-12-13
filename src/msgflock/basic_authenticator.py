"""This is the authentication functionality for the SMTP server."""

import secrets
import typing as typ

from aiosmtpd import smtp

from msgflock.throttle import Throttle

# Failed logins per client address. Shared by all connections, so a
# client can't reset its count by reconnecting.
THROTTLE = Throttle()


class BasicAuthenticator(typ.NamedTuple):
    """A simple SMTP authenticator with a static list of logins."""

    logins: typ.Mapping[str, str]

    # pylint: disable=too-many-arguments
    def __call__(
        self,
        server: smtp.SMTP,
        session: smtp.Session,
        envelope: smtp.Envelope,
        mechanism: str,
        auth_data: typ.Any,
    ):
        """Check a LOGIN or PLAIN login (the aiosmtpd authenticator)."""
        fail_nothandled = smtp.AuthResult(success=False, handled=False)
        if mechanism not in ("LOGIN", "PLAIN"):
            return fail_nothandled
        if not isinstance(auth_data, smtp.LoginPassword):
            return fail_nothandled

        peer = session.peer
        client = str(peer[0] if isinstance(peer, tuple) and peer else peer)
        if THROTTLE.locked_for(client):
            return smtp.AuthResult(
                success=False,
                handled=False,
                message='454 4.7.0 Too many failed logins, try again later',
            )

        username = auth_data.login.decode("utf-8", errors="replace")
        password = auth_data.password.decode("utf-8", errors="replace")
        expected = self.logins.get(username)
        # Compare in constant time, and do the same work for an unknown
        # user.
        success = (
            secrets.compare_digest(
                password.encode(),
                (
                    expected if expected is not None else secrets.token_hex(16)
                ).encode(),
            )
            and expected is not None
        )
        if success:
            THROTTLE.success(client)
        else:
            THROTTLE.failure(client)
        # Keep the login, so routing can match on it
        # (session.login_data).
        return smtp.AuthResult(
            success=success, auth_data=auth_data if success else None
        )

    def __str__(self) -> str:
        return f'Basic({len(self.logins)})'
