"""Never let regression credentials reach the persistent production store."""
import pytest
import os
# Import-time application construction must never select the production vector service.
os.environ['VECTOR_INDEX']='sqlite'
os.environ['OLLAMA_QUERY_URL']='http://127.0.0.1:9'
os.environ['PHOTOS_VISION_PROFILE']='container'


@pytest.fixture(autouse=True)
def isolated_operator_store(tmp_path, monkeypatch):
    monkeypatch.setenv('OPERATOR_AUTH_DB', str(tmp_path / 'operator.sqlite3'))
