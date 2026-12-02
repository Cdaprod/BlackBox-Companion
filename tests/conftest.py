"""Never let regression credentials reach the persistent production store."""
import pytest

@pytest.fixture(autouse=True)
def isolated_operator_store(tmp_path, monkeypatch):
    monkeypatch.setenv('OPERATOR_AUTH_DB', str(tmp_path / 'operator.sqlite3'))
