"""Password login and revocable bearer keys for a single owner."""
import hashlib
import hmac
import secrets
import time
from fastapi import HTTPException


LOGIN_RATE_LIMIT_WINDOW = 300.0
LOGIN_RATE_LIMIT_MAX_FAILURES = 10


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ':' + hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()


class Auth:
    def __init__(self, db):
        self.db = db
        self.sessions = {}
        self._login_failures = {}

    def _prune_failures(self, client_ip, now):
        cutoff = now - LOGIN_RATE_LIMIT_WINDOW
        recent = [ts for ts in self._login_failures.get(client_ip, ()) if ts > cutoff]
        if recent:
            self._login_failures[client_ip] = recent
        else:
            self._login_failures.pop(client_ip, None)
        if len(self._login_failures) > 4096:
            for ip in list(self._login_failures.keys()):
                if not any(ts > cutoff for ts in self._login_failures[ip]):
                    self._login_failures.pop(ip, None)
        return recent

    def check_login_rate_limit(self, client_ip):
        ip = str(client_ip or '').strip() or 'unknown'
        recent = self._prune_failures(ip, time.time())
        if len(recent) >= LOGIN_RATE_LIMIT_MAX_FAILURES:
            raise HTTPException(429, '登录尝试过于频繁，请稍后再试')

    def issue_session(self, ttl=86400 * 30):
        now = time.time()
        for k, exp in list(self.sessions.items()):
            if exp <= now:
                self.sessions.pop(k, None)
        token = secrets.token_urlsafe(32)
        self.sessions[digest(token)] = now + ttl
        return token

    def invalidate_sessions(self):
        self.sessions.clear()

    def has_session_token(self, token):
        return bool(isinstance(token, str) and token and self.sessions.get(digest(token), 0) > time.time())

    def login(self, password, *, client_ip=None):
        ip = (str(client_ip).strip() or 'unknown') if client_ip is not None else None
        if ip is not None:
            self.check_login_rate_limit(ip)
        settings = self.db.get('settings', 'main') or {}
        saved = settings.get('password_hash', '')
        ok = bool(
            isinstance(password, str)
            and saved
            and ':' in saved
            and hmac.compare_digest(password_hash(password, saved.split(':', 1)[0]), saved)
        )
        if not ok:
            if ip is not None:
                now = time.time()
                self._prune_failures(ip, now)
                self._login_failures.setdefault(ip, []).append(now)
            raise HTTPException(401, '密码错误')
        if ip is not None:
            self._login_failures.pop(ip, None)
        return self.issue_session()

    def check(self, request):
        session = request.cookies.get('drawing_session', '')
        if session and self.sessions.get(digest(session), 0) > time.time():
            return 'session'
        header = request.headers.get('authorization', '')
        if header.startswith('Bearer '):
            token_hash = digest(header[7:])
            for key in self.db.list('keys'):
                if not key.get('revoked') and hmac.compare_digest(key.get('hash', ''), token_hash):
                    return key['id']
        raise HTTPException(401, '请先登录或提供有效 API Key')

    def key(self, name):
        token = 'ds-' + secrets.token_urlsafe(32)
        row = self.db.save('keys', {'name': name or 'API Key', 'hash': digest(token), 'prefix': token[:10], 'revoked': False})
        return {k: v for k, v in row.items() if k != 'hash'} | {'key': token}
