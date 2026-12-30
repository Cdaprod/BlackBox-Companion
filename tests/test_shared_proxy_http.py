"""A configured file uses the same authorized proxy through HTTP and MCP."""
import asyncio
import json
import os
import subprocess
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from bridge.browser_previews import install
from bridge.mcp_footage import FootageBrowser
from test_native_agents import native  # pytest fixture


def test_source_verification_is_shared_and_invalidated(native,tmp_path,monkeypatch):
    source=tmp_path/'clip.mp4';source.write_bytes(b'original')
    monkeypatch.setenv('MEDIA_SOURCE_ROOTS',json.dumps({'fixture':str(tmp_path)}))
    item=native.r.register('fixture','clip.mp4')
    from bridge.browser_previews import BrowserPreviews
    broker=BrowserPreviews(native.r,native)
    started=threading.Event();proceed=threading.Event();calls=[];resolve=native.r.resolve
    def slow(asset):
        calls.append(asset);started.set()
        assert proceed.wait(5)
        return resolve(asset)
    monkeypatch.setattr(native.r,'resolve',slow)
    with ThreadPoolExecutor(max_workers=4) as pool:
        first=pool.submit(broker.resolve_file,item,item['revision'])
        assert started.wait(5)
        rest=[pool.submit(broker.resolve_file,item,item['revision']) for _ in range(3)]
        proceed.set()
        assert all(f.result()[1]==source for f in [first,*rest])
    assert calls==[item['asset_id']]
    source.write_bytes(b'changed source')
    try:broker.resolve_file(item,item['revision'])
    except HTTPException as exc:assert exc.status_code==409
    else:raise AssertionError('Changed source was accepted')


def test_file_proxy_http_and_mcp_share_cache(native, tmp_path, monkeypatch):
    source=tmp_path/'clip.mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                    'testsrc2=size=320x180:rate=24','-t','2','-c:v','libx264',
                    '-pix_fmt','yuv420p',str(source)],check=True)
    monkeypatch.setenv('MEDIA_SOURCE_ROOTS',json.dumps({'fixture':str(tmp_path)}))
    item=native.r.register('fixture','clip.mp4')
    app=FastAPI()
    def auth(req):
        if req.headers.get('x-owner')!='yes':raise HTTPException(401)
    install(app,native,auth)
    broker=native.browser_previews
    browser=FootageBrowser(lambda:native.r)
    headers={'x-owner':'yes'}
    calls=[];encode=broker.encoder.encode
    def counted(*args):
        calls.append(args[1]);return encode(*args)
    monkeypatch.setattr(broker.encoder,'encode',counted)
    with TestClient(app) as client:
        body={'asset_id':item['asset_id'],'revision':item['revision'],'start':0.0,'profile':'standard'}
        assert client.post('/api/media/browser-previews',json=body).status_code==401
        assert client.post('/api/media/browser-previews',headers=headers,json={**body,'cache_only':True}).status_code==409
        assert not broker.sessions and not calls
        response=client.post('/api/media/browser-previews',headers=headers,json=body)
        assert response.status_code==200,response.text
        key=response.json()['session_id'];url='/api/media/browser-previews/'+key
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            state=client.get(url,headers=headers).json()
            if state['state']=='ready':break
            assert state['state']!='unavailable',state
            time.sleep(.05)
        assert state['state']=='ready'
        assert {'encoder_queue_ms','ffmpeg_start_ms','proxy_encoding_ms','proxy_validation_ms',
                'cache_publication_ms'} <= state['timings_ms'].keys()
        def no_source_resolution(*args):raise AssertionError('Cached playback resolved the original')
        monkeypatch.setattr(native.r,'resolve',no_source_resolution)
        warm=client.post('/api/media/browser-previews',headers=headers,json={**body,'cache_only':True}).json()
        assert warm['cache_state']=='server_cached' and warm['state']=='ready'
        warm_url='/api/media/browser-previews/'+warm['session_id']
        assert client.get(warm_url+'/video',headers=headers).status_code==200
        assert client.post(warm_url+'/timing',headers=headers,json={'event':'first_frame','elapsed_ms':42}).status_code==200
        assert client.get(warm_url,headers=headers).json()['timings_ms']['browser_first_frame_ms']==42
        assert client.post(warm_url+'/timing',json={'event':'first_frame','elapsed_ms':42}).status_code==401
        client.delete(warm_url,headers=headers)
        part=client.get(url+'/video',headers={**headers,'range':'bytes=0-31'})
        assert part.status_code==206 and len(part.content)==32
        assert part.headers['content-type']=='video/mp4'
        assert client.get(url+'/video').status_code==401
        async def check_mcp():
            result=await browser.open(item['asset_id'],item['revision'],0.0,'standard')
            assert result['state']=='ready' and result['cache_state']=='server_cached'
            browser.close(result['session_id'])
        asyncio.run(check_mcp())
        if os.environ.get('BLACKBOX_BROWSER_QUALIFY')=='1':
            from playwright.sync_api import sync_playwright
            html=(Path(__file__).resolve().parents[1]/'blackbox-portable-dashboard.html').read_text()
            ranges=[]
            with sync_playwright() as pw:
                chromium=pw.chromium.launch(args=['--no-sandbox'])
                page=chromium.new_page(viewport={'width':390,'height':844})
                def route(route):
                    req=route.request;path=urlparse(req.url).path
                    if path=='/':return route.fulfill(status=200,content_type='text/html',body=html)
                    if path.endswith('.js'):return route.fulfill(status=200,content_type='application/javascript',body='')
                    if path.startswith('/api/media/browser-previews'):
                        hdr=dict(headers)
                        if 'range' in req.headers:hdr['range']=req.headers['range'];ranges.append(hdr['range'])
                        args={'headers':hdr}
                        if req.method=='POST':args['json']=req.post_data_json
                        reply=client.request(req.method,path,**args)
                        return route.fulfill(status=reply.status_code,headers=dict(reply.headers),body=reply.content)
                    return route.fulfill(status=200,content_type='application/json',body='{}')
                page.route('**/*',route);page.goto('https://companion.test/')
                card={**item,'media_type':'video','duration':2,'context':{}}
                page.evaluate("a=>{const card=window.CompanionLibraryHost.mediaAssetCard(a);document.body.prepend(card)}",card)
                page.get_by_role('button',name='Play original video: clip.mp4').click()
                page.wait_for_function("()=>{const v=document.querySelector('article video');return v&&v.readyState>=2&&!v.paused&&v.currentTime>0.1}",timeout=15000)
                video=page.locator('article video').first
                video.evaluate('v=>{v.pause();v.currentTime=1}')
                page.wait_for_function("()=>{const v=document.querySelector('article video');return v&&!v.seeking&&Math.abs(v.currentTime-1)<0.15}")
                assert ranges,'Browser must request the authenticated HTTP video route'
                page.get_by_role('button',name='Play original video: clip.mp4').click()
                chromium.close()
            assert calls==['standard']
        assert calls==['standard']
        source.write_bytes(b'changed')
        assert client.get(url+'/video',headers=headers).status_code==410
        client.delete(url,headers=headers)
    broker.cache.close()
