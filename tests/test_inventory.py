"""Inventory reconciliation and actual MCP protocol tests; no BlackBox traffic."""
import json
import sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bridge'))
from inventory import Inventory, Snapshot
import companion
import server


def snapshot(count=59, **changes):
    return Snapshot.model_validate(dict(source='test capture', observed_at='2026-11-30T00:00:00Z',
        collection='submitted', expected_total=count,
        videos=[{'id': str(i), 'filename': f'clip-{i}.mov', 'collection': 'submitted',
                 'description': 'Trees & sky', 'keywords': ['nature']} for i in range(count)], **changes))


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = Inventory(tmp_path / 'inventory.sqlite3')
    monkeypatch.setattr(companion, 'portal', companion.PortalService(db))
    return db


def test_persistence_search_export_match(store):
    store.sync(snapshot())
    restored = Inventory(store.path)
    assert restored.list(offset=50, limit=10)['total'] == 59
    assert len(restored.list(offset=50, limit=10)['videos']) == 9
    assert restored.list(query='NATURE')['total'] == 59
    assert len(json.loads(restored.export())['videos']) == 59
    assert restored.match(['/archive/clip-2.mov'])['matches'][2]['id']
    matches = {x['id']: x['candidates'] for x in restored.match(['/archive/clip-2.mov'])['matches']}
    assert matches['2'] == ['/archive/clip-2.mov']
    assert restored.earnings()['available'] is False


def test_failed_capture_is_atomic_and_removed_assets_retained(store):
    store.sync(snapshot())
    broken = snapshot().model_copy(update={'expected_total': 60})
    with pytest.raises(ValueError): store.sync(broken)
    duplicate = snapshot().model_copy(update={'videos': [snapshot().videos[0]] * 59})
    with pytest.raises(ValueError): store.sync(duplicate)
    assert store.list()['total'] == 59
    store.sync(snapshot(1))
    assert store.list()['total'] == 1
    assert store.get('58')['present'] is False
    with pytest.raises(ValueError): store.sync(snapshot().model_copy(update={'observed_at': __import__('datetime').datetime(2020, 1, 1, tzinfo=__import__('datetime').timezone.utc)}))
    assert store.list()['total'] == 1


def test_csv_formula_escaping(store):
    s = snapshot(1)
    s.videos[0].filename = '=HYPERLINK("bad")'
    store.sync(s)
    assert "'=HYPERLINK" in store.export(format='csv')


def test_api_and_mcp_protocol(store, monkeypatch):
    monkeypatch.setattr(companion, 'store', store)
    monkeypatch.setattr(server, 'TOKEN', 'x' * 32)
    auth = {'Authorization': 'Bearer ' + 'x' * 32}
    headers = {**auth, 'Accept': 'application/json, text/event-stream'}
    with TestClient(server.app, base_url='http://localhost:8795') as client:
        assert client.get('/api/inventory').status_code == 401
        assert client.get('/auth/status', headers=auth).json()['portal_connected'] is False
        assert client.post('/mcp/', json={'jsonrpc':'2.0','id':1,'method':'tools/list'}).status_code == 401
        result = client.post('/api/inventory/sync', headers=auth, json=snapshot().model_dump(mode='json'))
        assert result.status_code == 200, result.text
        r = client.post('/mcp/', headers=headers, json={'jsonrpc':'2.0','id':1,'method':'initialize',
            'params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'test','version':'1'}}})
        assert r.status_code == 200, r.text
        headers['MCP-Protocol-Version'] = r.json()['result']['protocolVersion']
        r = client.post('/mcp/', headers=headers, json={'jsonrpc':'2.0','id':2,'method':'tools/list'})
        assert r.status_code == 200, r.text
        tools = {t['name']:t for t in r.json()['result']['tools']}
        assert {'get_destination_policy','get_categories','inspect_segment'}.issubset(tools)
        assert {'list_editorial_projects','recall_editorial_productions','plan_editorial_project','save_editorial_draft','get_creator_memory','plan_editorial_tracks','save_editorial_track_draft','recall_editorial_track_drafts','prioritize_editorial_project'}<=tools.keys()
        monkeypatch.setenv('MCP_READ_TOKEN','y'*32)
        shared_headers={'Authorization':'Bearer '+'y'*32,'Accept':'application/json, text/event-stream'}
        shared=client.post('/mcp-read/',headers=shared_headers,json={'jsonrpc':'2.0','id':10,'method':'tools/list'})
        assert shared.status_code==200,shared.text
        shared_tools={t['name']:t for t in shared.json()['result']['tools']}
        assert {'list_editorial_projects','plan_editorial_project'}<=shared_tools.keys()
        assert not {'save_editorial_draft','recall_editorial_productions','get_creator_memory','plan_editorial_tracks','save_editorial_track_draft','recall_editorial_track_drafts','prioritize_editorial_project'} & shared_tools.keys()
        assert client.get('/api/media/editorial/creator-memory').status_code==401
        memory=client.get('/api/media/editorial/creator-memory',headers=auth).json()
        assert memory['blackbox_history']['collections'][0]['count']==59
        assert memory['youtube_history']['state']=='not_connected'
        assert not memory['publication_authorized'] and not memory['network_accessed']
        assert memory['creator_profiles']
        blocked=client.post('/mcp/',headers=headers,json={'jsonrpc':'2.0','id':11,'method':'tools/call','params':{'name':'save_editorial_draft','arguments':{'relationship_id':'fixture','plan_id':'fixture'}}})
        assert blocked.status_code==200 and blocked.json()['result']['isError']
        assert 'confirmation required' in str(blocked.json()['result']['content'])
        hidden=client.post('/mcp-read/',headers=shared_headers,json={'jsonrpc':'2.0','id':12,'method':'tools/call','params':{'name':'plan_editorial_project','arguments':{'relationship_id':'private'}}})
        assert hidden.status_code==200 and hidden.json()['result']['isError']
        assert tools['sync_inventory']['annotations']['readOnlyHint'] is False
        r = client.post('/mcp/', headers=headers, json={'jsonrpc':'2.0','id':3,'method':'tools/call',
             'params':{'name':'list_submitted_videos','arguments':{'offset':50,'limit':10}}})
        assert r.status_code == 200, r.text
        assert not r.json()['result'].get('isError'), r.text
        assert json.loads(r.json()['result']['content'][0]['text'])['total'] == 59
        assert client.get('/api/inventory?limit=0', headers=auth).status_code == 422
        assert len(client.get('/api/inventory/export', headers=auth).json()['videos']) == 59
        s = snapshot().model_dump(mode='json');s['expected_total'] = 60
        assert client.post('/api/inventory/sync', headers=auth, json=s).status_code == 422


def test_export_does_not_truncate_at_thousand(store):
    store.sync(snapshot(1001))
    assert len(json.loads(store.export())['videos']) == 1001


def test_cross_collection_stale_asset_is_rejected(store):
    store.sync(snapshot(1))
    s = snapshot(1)
    s.collection = 'workspace'
    s.videos[0].collection = 'workspace'
    from datetime import datetime, timezone
    s.observed_at = datetime(2026, 11, 29, tzinfo=timezone.utc)
    with pytest.raises(ValueError): store.sync(s)
    assert store.get('0')['collection'] == 'submitted'


def test_creator_history_preserves_observed_portfolio_and_unknown_publication(store):
    store.sync(snapshot(3))
    store.sync(snapshot(1))
    history=store.creator_history(limit=2)
    assert history['collections'][0]['count']==1
    assert history['collections'][0]['snapshot_available']
    assert not history['collections'][1]['snapshot_available']
    assert history['next_offset']==2
    assert len(history['items'])==2
    assert not history['network_accessed'] and not history['publication_history_verified']
    assert all(not item['publication_verified'] and not item['local_source_lineage_verified'] for item in history['items'])
    assert not any('thumbnail_url' in item for item in history['items'])
    assert len(store.creator_history(limit=2,offset=2)['items'])==1
    with pytest.raises(ValueError):store.creator_history(limit=51)
