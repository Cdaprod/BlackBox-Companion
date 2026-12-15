"""MCP chapter-plan parity against an isolated registry, without external traffic."""
import json
from contextlib import asynccontextmanager
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from test_native_agents import native
from test_editorial_chapters import seed


def test_mcp_expanded_chapter_plan_save_and_recall(native,monkeypatch):
    from bridge import companion
    key,_=seed(native,count=13,speech=True)
    production=native.production
    chapter=production.contextual_chapters(key)['chapters'][0]['chapter_id']
    legacy=production.contextual_tracks(key,chapter_id=chapter)
    expanded=production.contextual_tracks(key,chapter_id=chapter,expanded_broll=True)
    assert expanded['track_plan_id']!=legacy['track_plan_id']
    monkeypatch.setattr(companion,'native',native)
    @asynccontextmanager
    async def lifespan(app):
        async with companion.mcp.session_manager.run(),companion.read_mcp.session_manager.run():
            yield
    app=FastAPI(lifespan=lifespan)
    def require(role):
        def check(req):
            if req.headers.get('x-test-role')!=role:raise HTTPException(401)
        return check
    app.mount('/mcp',companion.AuthenticatedMCP(companion.mcp.streamable_http_app(),require('owner')))
    app.mount('/mcp-read',companion.AuthenticatedMCP(companion.read_mcp.streamable_http_app(),require('shared')))
    headers={'x-test-role':'owner','Accept':'application/json, text/event-stream'}
    shared={**headers,'x-test-role':'shared'}
    selector={'relationship_id':key,'chapter_id':chapter}
    with TestClient(app,base_url='http://localhost:8795') as client:
        for name in ('plan_editorial_tracks','save_editorial_track_draft'):
            response=client.post('/mcp/',headers=headers,json={'jsonrpc':'2.0','id':2,'method':'tools/list'})
            tools={t['name']:t for t in response.json()['result']['tools']}
            assert tools[name]['inputSchema']['properties']['expanded_broll']['default'] is False
        assert client.post('/mcp/',headers=shared,json={'jsonrpc':'2.0','id':3,'method':'tools/list'}).status_code==401
        response=client.post('/mcp-read/',headers=shared,json={'jsonrpc':'2.0','id':4,'method':'tools/list'})
        assert not {'plan_editorial_tracks','save_editorial_track_draft'} & {t['name'] for t in response.json()['result']['tools']}
        def call(name,args,*,auth=headers,path='/mcp/',error=False):
            response=client.post(path,headers=auth,json={'jsonrpc':'2.0','id':1,'method':'tools/call',
                'params':{'name':name,'arguments':args}})
            assert response.status_code==200,response.text
            result=response.json()['result']
            assert bool(result.get('isError'))==error,result
            return None if error else json.loads(result['content'][0]['text'])
        assert call('plan_editorial_tracks',selector)==legacy
        assert call('plan_editorial_tracks',{**selector,'expanded_broll':True})==expanded
        call('plan_editorial_tracks',{'relationship_id':key,'expanded_broll':True},error=True)
        call('plan_editorial_tracks',selector,auth=shared,path='/mcp-read/',error=True)
        args={**selector,'track_plan_id':expanded['track_plan_id'],'expanded_broll':True}
        call('save_editorial_track_draft',args,error=True)
        call('save_editorial_track_draft',{**args,'expanded_broll':False,'confirmed':True},error=True)
        call('save_editorial_track_draft',{**args,'confirmed':True},auth=shared,path='/mcp-read/',error=True)
        saved=call('save_editorial_track_draft',{**args,'confirmed':True})
        assert saved['content']['expanded_broll'] is True
        assert not saved['execution_authorized'] and not saved['media_written']
        assert call('save_editorial_track_draft',{**args,'confirmed':True})==saved
        assert production.get_track_draft(saved['draft_id'],saved['revision_id'])==saved
        assert call('recall_editorial_track_drafts',{'relationship_id':key})==production.list_track_drafts(key)
        with native.r.db() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='acquisition_leases'").fetchone():
                assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0
