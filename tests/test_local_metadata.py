import base64
import io
import json
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bridge'))
import local_metadata
from inventory import Inventory

FRAME='data:image/jpeg;base64,'+base64.b64encode(b'\xff\xd8test-jpeg').decode()


def test_local_generation_persistence_exports_and_revision(tmp_path,monkeypatch):
    service=local_metadata.LocalMetadata(Inventory(tmp_path/'drafts.sqlite3'))
    seen=[]
    def respond(request,timeout):
        seen.append((request.full_url,json.loads(request.data)))
        return io.BytesIO(json.dumps({'message':{'content':json.dumps({'title':'Green leaves & branches',
            'description':'Green leaves surround a tree branch','keywords':['tree','leaves','tree'],
            'category':'Nature','editorial_review_recommended':False,'review_reason':''})}}).encode())
    monkeypatch.setattr(local_metadata,'urlopen',respond)
    monkeypatch.setenv('OLLAMA_URL','http://local-inference:11434')
    draft=service.infer('=source.mov',[FRAME],original={'id':'remote-1','title':'Old title'})
    assert draft['keywords']==['tree','leaves']
    assert draft['original']['id']=='remote-1' and draft['remote_modified'] is False
    assert seen[0][0]=='http://local-inference:11434/api/chat'
    assert seen[0][1]['format']['type']=='object'
    assert len(local_metadata.LocalMetadata(service.inventory).list())==1
    assert "'=source.mov" in service.export([draft['id']])
    xml=service.export([draft['id']],'xml')
    assert 'leaves &amp; branches' in xml
    assert 'not a verified BlackBox import schema' in xml
    with pytest.raises(ValueError): service.infer('clip.mov',['data:image/jpeg;base64,aW52YWxpZA=='])
    with pytest.raises(ValueError): service.export(['missing'])
    assert len(service.list())==1


def test_model_failure_never_falls_back_to_paid_provider(tmp_path,monkeypatch):
    service=local_metadata.LocalMetadata(Inventory(tmp_path/'drafts.sqlite3'))
    calls=[]
    def fail(request,timeout):
        calls.append(request.full_url)
        raise OSError('unavailable')
    monkeypatch.setattr(local_metadata,'urlopen',fail)
    with pytest.raises(ValueError,match='no paid fallback'): service.infer('clip.mov',[FRAME])
    assert len(calls)==1 and '/api/chat' in calls[0]
    assert service.list()==[]
