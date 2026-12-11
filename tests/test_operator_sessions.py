"""Persistent Companion sessions, using isolated credentials and databases."""
import sqlite3
import time
import sys
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bridge'))
import operator_auth as auth


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('OPERATOR_AUTH_DB', str(tmp_path / 'auth.sqlite3'))
    monkeypatch.setenv('COOKIE_SECURE', 'true')
    key = 'k' * 32
    def client():
        app = FastAPI()
        auth.install(app, lambda: key)
        return TestClient(app, base_url='https://companion.test')
    return key, client, tmp_path / 'auth.sqlite3'


def test_session_survives_process_reconstruction_and_logout_revokes_replay(isolated):
    key, client, db = isolated
    value = auth.issue_session(key)
    first = client()
    first.cookies.set(auth.COOKIE, value)
    assert first.get('/auth/operator/check').status_code == 200
    second = client()
    second.cookies.set(auth.COOKIE, value)
    assert second.get('/auth/operator/check').status_code == 200
    assert first.post('/auth/operator/logout').status_code == 200
    assert second.get('/auth/operator/check').status_code == 401
    assert value.encode() not in db.read_bytes()


def test_legacy_migration_and_logout_revoke_related_sessions(isolated):
    key, client, _ = isolated
    value = auth.signed_cookie(key, int(time.time()) + 300)
    first = client()
    first.cookies.set(auth.COOKIE, value)
    response = first.get('/auth/operator/check')
    assert response.status_code == 200
    assert 'Max-Age=31536000' in response.headers['set-cookie']
    assert 'HttpOnly' in response.headers['set-cookie']
    assert 'Secure' in response.headers['set-cookie']
    upgraded = response.cookies.get(auth.COOKIE)
    assert upgraded.startswith('v2.')
    second = client()
    second.cookies.set(auth.COOKIE, upgraded)
    assert second.post('/auth/operator/logout').status_code == 200
    replay = client()
    replay.cookies.set(auth.COOKIE, value)
    assert replay.get('/auth/operator/check').status_code == 401


def test_session_renewal_and_expiration(isolated):
    key, client, path = isolated
    value = auth.issue_session(key)
    now = int(time.time())
    with sqlite3.connect(path) as db:
        db.execute('UPDATE operator_sessions SET expires=?', (now + 60,))
    c = client()
    c.cookies.set(auth.COOKIE, value)
    response = c.get('/auth/operator/check')
    assert response.status_code == 200
    assert 'set-cookie' in response.headers
    assert auth.session_expiry(key, value) >= now + auth.SESSION_MAX_AGE
    with sqlite3.connect(path) as db:
        db.execute('UPDATE operator_sessions SET expires=?', (now - 1,))
    assert c.get('/auth/operator/check').status_code == 401


def test_credential_rotation_and_key_change_invalidate_session(isolated, monkeypatch):
    key, _, _ = isolated
    value = auth.issue_session(key)
    assert auth.session_expiry(key, value)
    assert auth.session_expiry('z' * 32, value) is None
    monkeypatch.setenv('OPERATOR_PASSWORD', 'changed-fixture-value')
    assert auth.session_expiry(key, value) is None


def test_invalid_logout_cookie_does_not_persist_revocations(isolated):
    _, client, path = isolated
    c = client()
    c.cookies.set(auth.COOKIE, 'unsigned-visitor-input')
    assert c.post('/auth/operator/logout').status_code == 200
    with auth.database() as db:
        assert db.execute('SELECT count(*) FROM operator_legacy_revocations').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM operator_sessions').fetchone()[0] == 0
