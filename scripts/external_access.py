"""Verify Telegram Mini App identity and keep bounded, process-local sessions."""

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from urllib.parse import parse_qsl

if __package__:
    from .telegram_config import read_config
else:
    from telegram_config import read_config

COOKIE = '__Host-liska_session'
INIT_DATA_TTL = 300
SESSION_TTL = 24 * 60 * 60
MAX_SESSIONS = 16
MAX_INIT_DATA = 16 * 1024
FUTURE_SKEW = 30


def verify_init_data(raw, bot_token, now):
    """Return a signed user ID and auth_date, or None. Freshness is checked by the caller."""
    try:
        if not isinstance(raw, str) or not 0 < len(raw.encode('utf-8')) <= MAX_INIT_DATA:
            return None
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True,
                          encoding='utf-8', errors='strict', max_num_fields=32)
        fields = dict(pairs)
        if len(fields) != len(pairs) or any(
            not re.fullmatch(r'[A-Za-z0-9_]+', key) or '\n' in value or '\r' in value
            for key, value in pairs
        ):
            return None
        digest = fields.pop('hash', '')
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            return None
        check = '\n'.join(f'{key}={value}' for key, value in sorted(fields.items()))
        key = hmac.new(b'WebAppData', bot_token.encode('utf-8'), hashlib.sha256).digest()
        expected = hmac.new(key, check.encode('utf-8'), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(digest, expected):
            return None
        date = fields.get('auth_date', '')
        if not re.fullmatch(r'[0-9]{1,12}', date):
            return None
        issued = int(date)
        if issued <= 0 or issued > now + FUTURE_SKEW:
            return None
        user = json.loads(fields['user'])
        uid = user.get('id') if isinstance(user, dict) else None
        if type(uid) is not int or not 0 < uid < 2**52:
            return None
        return uid, issued
    except (ValueError, KeyError, TypeError, RecursionError):
        return None


def cookie_token(headers):
    """Accept exactly one well-formed session cookie, without trusting other cookies."""
    matches = []
    for header in headers:
        for part in header.split(';'):
            name, sep, value = part.strip().partition('=')
            if name == COOKIE:
                matches.append(value if sep else '')
    if len(matches) == 1 and re.fullmatch(r'[A-Za-z0-9_-]{43}', matches[0]):
        return matches[0]
    return None


class ExternalAccess:
    def __init__(self, host, bot_token, allowed_ids, *, wall_clock=time.time, clock=time.monotonic):
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com', host):
            raise ValueError('Expected a Quick Tunnel hostname without scheme or path')
        if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', bot_token):
            raise ValueError('External mode requires a valid bot token in .env')
        ids = frozenset(allowed_ids)
        if len(ids) != 2 or any(type(uid) is not int or not 0 < uid < 2**52 for uid in ids):
            raise ValueError('External mode requires exactly two distinct Telegram user IDs')
        self.host = host
        self.origin = f'https://{host}'
        self._bot_token = bot_token
        self._allowed_ids = ids
        self._wall_clock = wall_clock
        self._clock = clock
        self._sessions = {}
        self._lock = threading.Lock()

    @classmethod
    def from_config(cls, root, host):
        values = read_config(root)
        text = (values.get('TELEGRAM_ALLOWED_USER_IDS') or '').strip()
        if not re.fullmatch(r'[0-9]{1,16}\s*,\s*[0-9]{1,16}', text):
            raise ValueError('Set two Telegram user IDs in .env')
        return cls(host, (values.get('TELEGRAM_BOT_TOKEN') or '').strip(),
                   [int(value) for value in text.split(',')])

    def _prune(self, now):
        for token, (_, expiry) in list(self._sessions.items()):
            if expiry <= now:
                del self._sessions[token]

    def authorize(self, raw, cookies):
        """Return None on denial, empty string for reuse, or a new opaque token."""
        now = self._wall_clock()
        identity = verify_init_data(raw, self._bot_token, now)
        previous = cookie_token(cookies)
        with self._lock:
            current = self._clock()
            self._prune(current)
            if identity is None or identity[0] not in self._allowed_ids:
                self._sessions.pop(previous, None)
                return None
            uid, issued = identity
            existing = self._sessions.get(previous)
            if existing is not None and existing[0] == uid:
                # A reload can reuse an existing session for the same signed user.
                # Old launch data cannot create or extend a session.
                return ''
            self._sessions.pop(previous, None)
            if now - issued > INIT_DATA_TTL:
                return None
            if len(self._sessions) >= MAX_SESSIONS:
                oldest = min(self._sessions, key=lambda token: self._sessions[token][1])
                del self._sessions[oldest]
            token = secrets.token_urlsafe(32)
            self._sessions[token] = (uid, current + SESSION_TTL)
            return token

    def session_valid(self, cookies):
        token = cookie_token(cookies)
        with self._lock:
            self._prune(self._clock())
            return token in self._sessions

    @staticmethod
    def set_cookie(token):
        return (f'{COOKIE}={token}; Path=/; Max-Age={SESSION_TTL}; '
                'Secure; HttpOnly; SameSite=Lax')

    @staticmethod
    def clear_cookie():
        return f'{COOKIE}=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax'
