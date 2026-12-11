"""Private operator cookie for the dashboard and noVNC; separate from MCP tokens."""
import hashlib
import hmac
import os
import secrets
import time
import sqlite3
from pathlib import Path
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

COOKIE = 'blackbox_operator'
SESSION_MAX_AGE = 365 * 86400
SESSION_RENEW_WINDOW = 30 * 86400


def session_digest(secret, value):
    return hmac.new(secret.encode(), ('session:' + value).encode(), hashlib.sha256).hexdigest()


def credential_generation(db, secret):
    row = db.execute('SELECT digest FROM credential WHERE id=1').fetchone()
    if row:
        return row[0].hex()
    return hmac.new(secret.encode(), ('configured:' + os.getenv('OPERATOR_PASSWORD', '')).encode(), hashlib.sha256).hexdigest()


def issue_session(secret, legacy=None):
    value = 'v2.' + secrets.token_urlsafe(40)
    stamp = int(time.time())
    db = database()
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM operator_sessions WHERE expires<=?', (stamp,))
            legacy_digest = session_digest(secret, legacy) if legacy else None
            if legacy_digest and db.execute('SELECT 1 FROM operator_legacy_revocations WHERE digest=? AND expires>?', (legacy_digest, stamp)).fetchone():
                raise HTTPException(401, 'Sign in to Companion first')
            db.execute('INSERT INTO operator_sessions VALUES(?,?,?,?)',
                       (session_digest(secret, value), credential_generation(db, secret), stamp + SESSION_MAX_AGE, legacy_digest))
    finally:
        db.close()
    return value


def session_expiry(secret, value, renew=False):
    if len(secret) < 24 or not value.startswith('v2.') or len(value) > 100:
        return None
    stamp = int(time.time())
    db = database()
    try:
        with db:
            if renew:
                db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT generation,expires FROM operator_sessions WHERE digest=?',
                             (session_digest(secret, value),)).fetchone()
            if not row or row[1] <= stamp or not hmac.compare_digest(row[0], credential_generation(db, secret)):
                return None
            expires = row[1]
            if renew and expires - stamp < SESSION_RENEW_WINDOW:
                expires = stamp + SESSION_MAX_AGE
                db.execute('UPDATE operator_sessions SET expires=? WHERE digest=?',
                           (expires, session_digest(secret, value)))
            return expires
    finally:
        db.close()


def revoke_session(secret, value):
    if len(secret) < 24 or not value or len(value) > 200:
        return
    db = database()
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            digest = session_digest(secret, value)
            row = db.execute('SELECT legacy_digest FROM operator_sessions WHERE digest=?', (digest,)).fetchone()
            legacy_digest = (row[0] if row else None) if value.startswith('v2.') else digest
            db.execute('DELETE FROM operator_sessions WHERE digest=?', (digest,))
            if legacy_digest:
                stamp = int(time.time())
                db.execute('DELETE FROM operator_legacy_revocations WHERE expires<=?', (stamp,))
                db.execute('INSERT OR REPLACE INTO operator_legacy_revocations VALUES(?,?)',
                           (legacy_digest, stamp + 43201))
                db.execute('DELETE FROM operator_sessions WHERE legacy_digest=?', (legacy_digest,))
    finally:
        db.close()


def signed_cookie(secret, expires):
    payload = str(expires)
    db = database()
    try:
        row = db.execute('SELECT digest FROM credential WHERE id=1').fetchone()
        generation = row[0].hex() if row else 'initial'
    finally:
        db.close()
    return payload + '.' + hmac.new(secret.encode(), ('operator:' + payload + ':' + generation).encode(), hashlib.sha256).hexdigest()


def authorized(req: Request, secret: str):
    value = req.cookies.get(COOKIE, '')
    if value.startswith('v2.'):
        return session_expiry(secret, value) is not None
    try:
        expires = int(value.split('.')[0])
    except ValueError:
        return False
    if not (len(secret) >= 24 and int(time.time()) < expires <= int(time.time()) + 43201 and hmac.compare_digest(value, signed_cookie(secret, expires))):
        return False
    db = database()
    try:
        return not db.execute('SELECT 1 FROM operator_legacy_revocations WHERE digest=? AND expires>?',
                              (session_digest(secret, value), int(time.time()))).fetchone()
    finally:
        db.close()


def same_origin(req):
    origin = req.headers.get('origin')
    expected = os.getenv('COMPANION_ORIGIN', '').rstrip('/')
    if origin and origin != (expected or str(req.base_url).rstrip('/')):
        raise HTTPException(403, 'Cross-origin operator action denied')


class Login(BaseModel):
    password: str = Field(min_length=1, max_length=512)


class Enrollment(BaseModel):
    token: str = Field(min_length=32, max_length=200)
    password: str = Field(min_length=12, max_length=512)


def database():
    path = Path(os.getenv('OPERATOR_AUTH_DB', str(Path(os.getenv('INVENTORY_DB', '.blackbox/inventory.sqlite3')).parent / 'operator.sqlite3')))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(path, timeout=15)
    db.execute('CREATE TABLE IF NOT EXISTS invitations (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS credential (id INTEGER PRIMARY KEY CHECK(id=1), salt BLOB, digest BLOB)')
    db.execute('CREATE TABLE IF NOT EXISTS operator_sessions (digest TEXT PRIMARY KEY, generation TEXT NOT NULL, expires INTEGER NOT NULL, legacy_digest TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS operator_legacy_revocations (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL)')
    path.chmod(0o600)
    return db


def password_valid(password):
    db = database()
    try:
        saved = db.execute('SELECT salt,digest FROM credential WHERE id=1').fetchone()
    finally:
        db.close()
    if saved:
        candidate = hashlib.scrypt(password.encode(), salt=saved[0], n=16384, r=8, p=1)
        return hmac.compare_digest(candidate, saved[1])
    configured = os.getenv('OPERATOR_PASSWORD', '')
    return len(configured) >= 24 and hmac.compare_digest(password.encode(), configured.encode())


def session_response(value, max_age=SESSION_MAX_AGE):
    response = JSONResponse({'authenticated': True}, headers={'Cache-Control': 'no-store'})
    response.set_cookie(COOKIE, value, httponly=True,
                        secure=os.getenv('COOKIE_SECURE', 'true').lower() == 'true', samesite='strict', max_age=max_age, path='/')
    return response


def login_response(secret, legacy=None):
    return session_response(issue_session(secret, legacy))


def install(app, get_secret):
    attempts = {}

    def rate_limit(req):
        host = req.client.host if req.client else 'unknown'
        stamp = time.monotonic()
        if len(attempts) > 1000:
            # Do not reset existing clients' limits when the map fills.
            for key in list(attempts):
                if not any(stamp-x < 300 for x in attempts[key]): attempts.pop(key)
            if len(attempts) > 1000: raise HTTPException(429, 'Please try again later')
        recent = [x for x in attempts.get(host, []) if stamp-x < 300]
        if len(recent) >= 10: raise HTTPException(429, 'Too many attempts; wait five minutes')
        attempts[host] = recent + [stamp]

    @app.post('/auth/operator/login')
    async def login(req: Request, body: Login):
        same_origin(req)
        rate_limit(req)
        secret = get_secret()
        if len(secret) < 24: raise HTTPException(503, 'Companion sign-in is not configured')
        if not password_valid(body.password):
            raise HTTPException(401, 'Incorrect Companion password. Your BlackBox password is entered after connecting your account.')
        return login_response(secret)

    @app.post('/auth/operator/invitations')
    async def invite(req: Request):
        same_origin(req)
        secret = get_secret()
        bearer = req.headers.get('Authorization', '')
        if len(secret) < 24 or not (authorized(req, secret) or hmac.compare_digest(bearer, 'Bearer ' + secret)):
            raise HTTPException(401, 'An authenticated owner must issue a setup invitation')
        token = secrets.token_urlsafe(40)
        expires = int(time.time()) + 1800
        db = database()
        try:
            with db:
                db.execute('DELETE FROM invitations WHERE expires<?', (int(time.time()),))
                db.execute('INSERT INTO invitations VALUES(?,?)', (hashlib.sha256(token.encode()).hexdigest(), expires))
        finally: db.close()
        return {'token': token, 'expires_at': expires, 'single_use': True}

    @app.post('/auth/operator/enroll')
    async def enroll(req: Request, body: Enrollment):
        same_origin(req)
        rate_limit(req)
        secret = get_secret()
        if len(secret) < 24: raise HTTPException(503, 'Companion sign-in is not configured')
        salt = secrets.token_bytes(32)
        digest = hashlib.scrypt(body.password.encode(), salt=salt, n=16384, r=8, p=1)
        db = database()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                invitation = db.execute('SELECT expires FROM invitations WHERE digest=?',
                    (hashlib.sha256(body.token.encode()).hexdigest(),)).fetchone()
                if not invitation or invitation[0] <= int(time.time()):
                    raise HTTPException(401, 'This setup invitation has expired or was already used. Request a new invitation from the owner.')
                db.execute('INSERT OR REPLACE INTO credential VALUES(1,?,?)', (salt, digest))
                db.execute('DELETE FROM invitations')
        finally: db.close()
        return login_response(secret)

    @app.get('/auth/operator/check')
    async def check(req: Request):
        key = get_secret()
        if not authorized(req, key): raise HTTPException(401, 'Sign in to Companion first')
        value = req.cookies.get(COOKIE, '')
        if not value.startswith('v2.'):
            return login_response(key, legacy=value)
        expires = session_expiry(key, value)
        if expires is None: raise HTTPException(401, 'Sign in to Companion first')
        if expires - int(time.time()) < SESSION_RENEW_WINDOW:
            renewed = session_expiry(key, value, renew=True)
            if renewed is None: raise HTTPException(401, 'Sign in to Companion first')
            return session_response(value, renewed - int(time.time()))
        return JSONResponse({'authenticated': True}, headers={'Cache-Control': 'no-store'})

    @app.post('/auth/operator/logout')
    async def logout(req: Request):
        same_origin(req)
        key = get_secret()
        if authorized(req, key):
            revoke_session(key, req.cookies.get(COOKIE, ''))
        response = JSONResponse({'authenticated': False}, headers={'Cache-Control': 'no-store'})
        response.delete_cookie(COOKIE, path='/', httponly=True,
                               secure=os.getenv('COOKIE_SECURE', 'true').lower() == 'true', samesite='strict')
        return response
