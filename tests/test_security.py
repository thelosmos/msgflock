"""Tests for fixes from the December 2026 security review.

They cover !env_var limits, HTTP API body and credential limits, log
field caps, SMTP login throttling, the route tester and Apprise asset
keys, and file permissions of config backups.
"""

import logging
import os
import stat
import typing as typ
from io import StringIO
from pathlib import Path

import pytest
from aiosmtpd import smtp

import msgflock.basic_authenticator as basic
from msgflock import activity
from msgflock.config import load_config
from msgflock.simple_router import _Key
from msgflock.throttle import Throttle

_logger = logging.getLogger(__name__)


# ---- !env_var ----


def test_env_var_cannot_read_web_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MSGFLOCK_WEB_* variables are never resolved; others still are."""
    monkeypatch.setenv('MSGFLOCK_WEB_ADMIN_PASSWORD', 'hunter2hunter2')
    monkeypatch.setenv('MY_URL', 'json://localhost')
    ok = load_config(
        _logger, StringIO('configs:\n  a:\n    urls: [!env_var MY_URL]\n')
    )
    assert ok.router is not None
    with pytest.raises(SystemExit):
        load_config(
            _logger,
            StringIO(
                'configs:\n  a:\n    urls: [json://localhost]\n'
                '    msgflock:\n'
                '      title_template: !env_var MSGFLOCK_WEB_ADMIN_PASSWORD\n'
            ),
        )
    with pytest.raises(SystemExit):
        load_config(
            _logger,
            StringIO(
                'configs:\n  a:\n    urls: [json://localhost]\n'
                '    msgflock:\n'
                '      title_template: '
                '!env_var msgflock_web_admin_password x\n'
            ),
        )


def test_web_refuses_reserved_env_vars() -> None:
    """The web interface won't save or test-send them."""
    pytest.importorskip('fastapi')
    # pylint: disable=import-outside-toplevel
    from msgflock_web.app import _resolve_env
    from msgflock_web.configfile import EnvVar, validate_text

    result = validate_text(
        'configs:\n  a:\n    urls:\n      - json://x/:\n'
        '          - "+X-Leak": !env_var MSGFLOCK_WEB_OIDC_CLIENT_SECRET\n'
    )
    assert any('MSGFLOCK_WEB_OIDC_CLIENT_SECRET' in e for e in result.errors)
    with pytest.raises(PermissionError):
        _resolve_env({'a': [EnvVar('MSGFLOCK_WEB_ADMIN_PASSWORD')]})


# ---- HTTP API ----

API_CONFIG = """
smtp:
  enabled: false
http:
  auth:
    tokens: [tok123]
configs:
  alerts:
    urls: [json://localhost]
"""


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> typ.Any:
    pytest.importorskip('starlette')
    # pylint: disable=import-outside-toplevel
    from starlette.testclient import TestClient

    import msgflock.http_api as http_api

    async def fake_notify(_config: typ.Any, _data: typ.Any) -> None:
        return None

    monkeypatch.setattr(http_api, 'apprise_notify', fake_notify)
    monkeypatch.setattr(http_api, '_THROTTLE', Throttle())
    config = load_config(_logger, StringIO(API_CONFIG))
    return http_api, TestClient(http_api.create_api(lambda: config))


def test_api_body_limit_applies_to_chunked_requests(
    api: typ.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A body without Content-Length is still cut off at the limit."""
    http_api, client = api
    monkeypatch.setattr(http_api, 'MAX_BODY_BYTES', 1000)
    auth = {
        'Authorization': 'Bearer tok123',
        'Content-Type': 'application/json',
    }

    def chunks() -> typ.Iterator[bytes]:
        yield b'{"body": "'
        for _ in range(20):
            yield b'x' * 100
        yield b'"}'

    res = client.post('/notify/alerts', content=chunks(), headers=auth)
    assert res.status_code == 413
    res = client.post('/notify/alerts', json={'body': 'small'}, headers=auth)
    assert res.status_code == 200
    files = {'file': ('a.bin', b'x' * 2000)}
    res = client.post(
        '/notify/alerts',
        data={'body': 'f'},
        files=files,
        headers={'Authorization': 'Bearer tok123'},
    )
    assert res.status_code == 413


def test_api_throttles_failed_credentials(api: typ.Any) -> None:
    """Five wrong tokens lock the client out for a while."""
    _, client = api
    for _ in range(5):
        res = client.post(
            '/notify/alerts',
            json={'body': 'x'},
            headers={'Authorization': 'Bearer wrong'},
        )
        assert res.status_code == 401
    res = client.post(
        '/notify/alerts',
        json={'body': 'x'},
        headers={'Authorization': 'Bearer tok123'},
    )
    assert res.status_code == 429 and 'Retry-After' in res.headers


def test_api_rejects_control_characters_in_the_recipient(api: typ.Any) -> None:
    """A recipient with a control character can't forge log lines.

    A line break is such a character.
    """
    _, client = api
    res = client.post(
        '/notify/alerts%2509fake',
        json={'body': 'x'},
        headers={'Authorization': 'Bearer tok123'},
    )
    assert res.status_code == 400


# ---- message log ----


def test_log_fields_are_capped(tmp_path: Path) -> None:
    """Sender-controlled text is cut before it is stored."""
    log = activity.ActivityLog(tmp_path / 'activity.sqlite3')
    try:
        trace = activity.Trace(
            input='smtp',
            sender='s' * 5000,
            subject='t' * 5000,
            recipients=['r' * 5000] * 500,
            attachments=[('f' * 5000, 1)] * 500,
        )
        log.record(trace, '250 OK')
        (msg,) = log.messages()
        assert len(msg.subject) == activity.FIELD_CHARS
        assert len(msg.sender) == activity.FIELD_CHARS
        assert len(msg.recipients) == activity.MAX_LISTED
        assert all(len(r) == activity.FIELD_CHARS for r in msg.recipients)
        assert len(msg.attachments) == activity.MAX_LISTED
    finally:
        log.close()


# ---- SMTP AUTH ----


def test_smtp_auth_is_throttled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wrong SMTP passwords lock the client address out."""
    monkeypatch.setattr(basic, 'THROTTLE', Throttle())
    auth = basic.BasicAuthenticator({'alice': 'secret'})
    session = smtp.Session(loop=typ.cast(typ.Any, None))
    session.peer = typ.cast(typ.Any, ('192.0.2.1', 1234))

    def attempt(password: str) -> smtp.AuthResult:
        data = smtp.LoginPassword(b'alice', password.encode())
        return auth(
            typ.cast(typ.Any, None),
            session,
            typ.cast(typ.Any, None),
            'PLAIN',
            data,
        )

    assert attempt('secret').success
    for _ in range(5):
        assert not attempt('wrong').success
    locked = attempt('secret')
    assert not locked.success and str(locked.message).startswith('454')
    other = smtp.LoginPassword(b'bob', b'secret')
    assert not auth(
        typ.cast(typ.Any, None),
        session,
        typ.cast(typ.Any, None),
        'PLAIN',
        other,
    ).success


def test_throttle_evicts_oldest_keys() -> None:
    """A flood of new keys doesn't reset an attacked key's count."""
    throttle = Throttle(max_failures=3, max_keys=10)
    throttle.failure('victim')
    throttle.failure('victim')
    for i in range(5):
        throttle.failure(f'noise{i}')
    throttle.failure('victim')
    assert throttle.locked_for('victim') > 0
    for i in range(50):
        throttle.failure(f'flood{i}')
    assert len(throttle._failures) <= 10  # pylint: disable=protected-access


# ---- route tester, Apprise keys, backups ----


def test_route_tester_does_not_run_import_code(tmp_path: Path) -> None:
    """The routing tester never runs the configured custom code."""
    pytest.importorskip('fastapi')
    # pylint: disable=import-outside-toplevel
    from msgflock_web.configfile import explain_route

    marker = tmp_path / 'ran'
    code = tmp_path / 'custom.py'
    code.write_text(f'open({str(marker)!r}, "w").close()\n')
    data = {'import_code': str(code), 'configs': {'a': {'urls': ['json://x']}}}
    result = explain_route(data, 'a', 'smtp', '', 's@x', 'hi')
    assert 'custom router' in result.error
    assert not marker.exists()


def test_recipient_cannot_set_file_asset_keys() -> None:
    """Asset keys that point Apprise at local files are dropped.

    The include: key is not followed either.
    """
    config = load_config(
        _logger,
        StringIO(
            'configs:\n  a:\n    urls: [json://localhost]\n'
            '    include: [/data/users.json]\n'
            '    asset:\n      app_id: Mine\n'
            '      image_path_mask: /data/session.key\n'
        ),
    )
    router = typ.cast(typ.Any, config.router)
    sender = router.get_sender(_Key('a'))
    assert sender is not None
    assert 'image_path_mask' not in sender.config_yaml
    assert 'include' not in sender.config_yaml
    assert 'app_id: Mine' in sender.config_yaml


def test_backups_are_private(tmp_path: Path) -> None:
    """Backups are created readable by the owner only."""
    pytest.importorskip('fastapi')
    # pylint: disable=import-outside-toplevel
    from msgflock_web.configfile import ConfigStore

    old = os.umask(0o022)
    try:
        store = ConfigStore(tmp_path / 'msgflock.conf', tmp_path / 'backups')
        store.write_text('configs: {}\n')
        store.write_text('configs: {a: {urls: [json://x]}}\n')
    finally:
        os.umask(old)
    (backup,) = store.backups()
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(backup.parent.stat().st_mode) == 0o700
