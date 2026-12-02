"""Private operator cookie for the dashboard and noVNC; separate from MCP tokens."""
import hashlib
import hmac
import os
import secrets
import time
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

COOKIE = 'blackbox_operator'


def signed_cookie(secret, expires):
    payload = str(expires)
    return payload + '.' + hmac.new(secret.encode(), ('operator:' + payload).encode(), hashlib.sha256).hexdigest()


def authorized(req: Request, secret: str):
    value = req.cookies.get(COOKIE, '')
    try:
        expires = int(value.split('.')[0])
    except ValueError:
        return False
    return len(secret) >= 24 and int(time.time()) < expires <= int(time.time()) + 43201 and hmac.compare_digest(value, signed_cookie(secret, expires))


def same_origin(req):
    origin = req.headers.get('origin')
    expected = os.getenv('COMPANION_ORIGIN', '').rstrip('/')
    if origin and origin != (expected or str(req.base_url).rstrip('/')):
        raise HTTPException(403, 'Cross-origin operator action denied')


class Login(BaseModel):
    password: str = Field(min_length=1, max_length=512)


def install(app, get_secret):
    # Bound the login-rate map; no credential contents enter logs or errors.
    attempts = {}

    @app.post('/auth/operator/login')
    async def login(req: Request, body: Login):
        same_origin(req)
        secret = get_secret()
        password = os.getenv('OPERATOR_PASSWORD', '')
        if len(secret) < 24 or len(password) < 24:
            raise HTTPException(503, 'Operator access is not configured')
        host = req.client.host if req.client else 'unknown'
        stamp = time.monotonic()
        if len(attempts) > 1000:
            attempts.clear()
        recent = [x for x in attempts.get(host, []) if stamp-x < 300]
        if len(recent) >= 10:
            raise HTTPException(429, 'Too many attempts; wait five minutes')
        attempts[host] = recent + [stamp]
        if not hmac.compare_digest(body.password.encode(), password.encode()):
            raise HTTPException(401, 'Invalid operator password')
        response = JSONResponse({'authenticated': True})
        response.set_cookie(COOKIE, signed_cookie(secret, int(time.time()) + 43200), httponly=True,
                            secure=os.getenv('COOKIE_SECURE', 'true').lower() == 'true', samesite='strict', max_age=43200, path='/')
        return response

    @app.get('/auth/operator/check')
    async def check(req: Request):
        if not authorized(req, get_secret()):
            raise HTTPException(401, 'Sign in to Companion first')
        return {'authenticated': True}

    @app.post('/auth/operator/logout')
    async def logout(req: Request):
        same_origin(req)
        response = JSONResponse({'authenticated': False})
        response.delete_cookie(COOKIE, path='/')
        return response
