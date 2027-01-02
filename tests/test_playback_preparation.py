"""Playback preparation never acquires a source on a cache-only miss."""
import asyncio
from pathlib import Path

import pytest

from bridge.mcp_footage import FootageBrowser
from test_mcp_footage import shared_asset
from test_native_agents import native


def preparation_fixture(native, tmp_path, monkeypatch):
    from bridge.browser_previews import BrowserPreviews
    from bridge.durable_representations import DurableRepresentations
    from bridge.playback_preparation import PlaybackPreparation
    from test_acquisition_policy import setup
    _, owner, asset = setup(native)
    monkeypatch.setenv('BLACKBOX_LOCAL_MATERIALIZATION', '1')
    root = tmp_path / 'durable'
    root.mkdir(mode=0o700)
    native.durable = DurableRepresentations(native.r, root)
    native.browser_previews = BrowserPreviews(native.r, native)
    native.browser_previews.durable = native.durable
    return PlaybackPreparation(native, native.browser_previews), owner, asset


def test_readiness_batch_distinguishes_reachable_desktop_and_never_acquires(native,tmp_path,monkeypatch):
    import io
    from fastapi import HTTPException
    from bridge.desktop_representations import DesktopRepresentation
    service,_,asset=preparation_fixture(native,tmp_path,monkeypatch)
    class Store:
        offline=False
        def playback_range(self,*args):
            if self.offline:raise HTTPException(503,'Unavailable')
            return io.BytesIO(b'x')
    store=Store()
    found=(DesktopRepresentation(store,'a'*64,100),{'digest':'a'*64,'size':100})
    monkeypatch.setattr(native.durable,'lookup',lambda *args:found)
    assert service.readiness_batch([asset])[0]['state']=='full_ready'
    store.offline=True
    assert service.readiness(asset)['state']=='delivery_unavailable'
    native.retrieval.set_scope(asset,'private')
    assert service.readiness(asset)['state']=='unavailable'
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0]==0


def test_explicit_intent_persists_and_uses_existing_local_worker(native, tmp_path, monkeypatch):
    from bridge.playback_preparation import PlaybackPreparation, PreparationRequest
    service, owner, asset = preparation_fixture(native, tmp_path, monkeypatch)
    body = PreparationRequest(asset_id=asset, revision='r1')
    assert service.status(asset, 'r1')['state'] == 'awaiting_authorization'
    assert service.request(body)['state'] == 'queued'
    assert service.request(body)['state'] == 'queued'
    restarted = PlaybackPreparation(native, native.browser_previews)
    assert restarted.status(asset, 'r1')['requested']
    job = native.durable.claim(owner, scan_local=False)
    assert job and job['network_allowed'] is False
    assert restarted.status(asset, 'r1')['state'] == 'preparing'
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM playback_preparation_intents').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0] == 0
    native.retrieval.set_scope(asset, 'private')
    with pytest.raises(Exception):
        restarted.status(asset, 'r1')


def test_failed_cloud_attempt_never_retries_without_separate_authority(native, tmp_path, monkeypatch):
    import time
    from bridge.playback_preparation import PreparationRequest
    service, owner, asset = preparation_fixture(native, tmp_path, monkeypatch)
    with native.r.db() as db:
        db.execute("INSERT INTO durable_pilot(asset,revision,state,agent,kind) VALUES(?,'r1','failed',?,'cloud_queue')", (asset, owner))
        db.execute("INSERT INTO cloud_materialization_jobs VALUES(?,'r1',?,'token','lease',1,'failed',?,?)",
                   (asset, owner, time.time(), time.time()))
    body = PreparationRequest(asset_id=asset, revision='r1')
    assert service.request(body)['state'] == 'failed'
    assert native.durable.claim(owner, scan_local=False) is None
    checked = service.request(body.model_copy(update={'check_local': True}))
    assert checked['state'] == 'queued'
    job = native.durable.claim(owner, scan_local=False)
    assert job and job['network_allowed'] is False
    with native.r.db() as db:
        assert db.execute('SELECT state FROM cloud_materialization_jobs WHERE asset=?', (asset,)).fetchone()[0] == 'failed'
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0] == 0


def test_preparation_rejects_stale_revision(native, tmp_path, monkeypatch):
    from fastapi import HTTPException
    from bridge.playback_preparation import PreparationRequest
    service, _, asset = preparation_fixture(native, tmp_path, monkeypatch)
    with pytest.raises(HTTPException) as error:
        service.request(PreparationRequest(asset_id=asset, revision='old'))
    assert error.value.status_code == 409


def test_cached_prefix_is_not_reported_as_complete(native, tmp_path, monkeypatch):
    from bridge.media_representations import representation_key, PROXY_WINDOW
    service, _, asset = preparation_fixture(native, tmp_path, monkeypatch)
    with native.r.db() as db:
        db.execute("UPDATE native_assets SET payload=json_set(payload,'$.duration',100) WHERE asset_id=?", (asset,))
    end = min(100, PROXY_WINDOW)
    key = representation_key(asset, 'r1', 0, end, 'standard')
    assert service.broker.cache.put(key, b'synthetic prefix', 100, end)
    assert service.status(asset, 'r1')['state'] != 'ready'
    with native.r.db() as db:
        assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0] == 0


def test_old_preview_approval_cannot_retry_failed_cloud_job(native, tmp_path, monkeypatch):
    import time
    from fastapi import HTTPException
    from bridge.browser_previews import OpenPreview
    service, owner, asset = preparation_fixture(native, tmp_path, monkeypatch)
    with native.r.db() as db:
        db.execute("INSERT INTO cloud_materialization_jobs VALUES(?,'r1',?,'token','lease',1,'failed',?,?)",
                   (asset, owner, time.time(), time.time()))
    broker = service.broker
    broker.workers[owner] = time.monotonic()
    view = broker.open(OpenPreview(asset_id=asset, revision='r1', start=0, profile='standard'), web_approval=True)
    key = view['session_id']
    try:
        job = broker.claim(owner)['job']
        assert job
        assert broker.network_required(owner, key)['state'] == 'network_required'
        with pytest.raises(HTTPException) as error:
            broker.approve_network(key)
        assert error.value.status_code == 409
        with native.r.db() as db:
            assert db.execute('SELECT count(*) FROM acquisition_leases').fetchone()[0] == 0
    finally:
        broker.remove(key)


def test_web_preparation_requires_action_and_resumes_when_ready():
    import os
    from playwright.sync_api import sync_playwright, expect
    html = (Path(__file__).resolve().parents[1] / 'blackbox-portable-dashboard.html').read_text()
    helper = html.split('function mountPlaybackPreparation(', 1)[1].split('function openPreparedWeb(', 1)[0]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
        try:
            page = browser.new_page()
            page.set_content('<main id="host"></main>')
            page.add_script_tag(content="""
              window.calls=[];window.resumed=false;
              const BlackBoxPlayback={withDeadline:fn=>fn(new AbortController().signal)};
              const originalTimeout=window.setTimeout;
              window.setTimeout=(fn,ms)=>originalTimeout(fn,ms===10000?25:ms);
              async function requestBridge(path,opts={}){
                calls.push(opts.method||'GET');
                if(opts.method==='POST')return {state:'queued',requested:true};
                return calls.includes('POST')?{state:'ready',complete:true}:
                  {state:'awaiting_authorization',requested:false};
              }
            """ + 'function mountPlaybackPreparation(' + helper + """
              mountPlaybackPreparation(document.querySelector('#host'),
                {asset_id:'a'.repeat(64),revision:'r1'},()=>window.resumed=true);
            """)
            expect(page.get_by_role('button', name='Prepare for playback')).to_be_visible()
            assert page.evaluate('calls') == ['GET']
            page.get_by_role('button', name='Prepare for playback').click()
            page.wait_for_function('window.resumed === true')
            assert page.evaluate('calls') == ['GET', 'POST', 'GET']
        finally:
            browser.close()


def test_explicit_full_play_saves_intent_but_browsing_does_not():
    import os
    from playwright.sync_api import sync_playwright, expect
    root = Path(__file__).resolve().parents[1]
    html = (root / 'blackbox-portable-dashboard.html').read_text()
    preparation = html[html.index('function mountPlaybackPreparation('):html.index('let activeInlineMedia=null')]
    immersive = html[html.index('function attachImmersiveMedia('):html.index('// END immersive media surface')]
    core = (root / 'bridge/playback_core.js').read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
        try:
            page = browser.new_page()
            page.route('http://blackbox.test/**', lambda route: route.fulfill(
                status=200 if route.request.url == 'http://blackbox.test/' else 404,
                content_type='text/html', body='<article id="card"><div><img></div></article>'))
            page.goto('http://blackbox.test/')
            page.add_script_tag(content=core + """
              window.BLACKBOX_PREDICTIVE_PLAYBACK=false;
              let activeInlineMedia=null,sharedSampleOwner=null;
              function spatialSceneState(){} function mediaViewportActive(){return false}
              const calls=[];
              async function requestBridge(path,opts={}){
                calls.push({path,method:opts.method||'GET'});
                return {state:'awaiting_authorization',requested:true,reason:'Authorization required.'};
              }
              function nativeBrowserPreview(){return {ready:Promise.resolve(null),close(){}}}
            """ + preparation + immersive + """
              const card=document.querySelector('#card'),visual=card.firstElementChild;
              const asset={asset_id:'a'.repeat(64),revision:'r1',source:'apple_photos',duration:40};
              attachImmersiveMedia(card,visual,visual.querySelector('img'),{
                source:asset,openStream:ask=>openPreparedWeb(asset,0,null,ask)
              });
            """)
            assert page.evaluate('calls.length') == 0
            page.get_by_role('button', name='Play original video:').click()
            expect(page.get_by_text('Authorization required.')).to_be_visible()
            assert page.evaluate("calls.filter(c=>c.method==='POST').length") == 1
            assert page.evaluate("calls[0].path") == '/api/media/playback-preparation'
        finally:
            browser.close()


def test_mcp_preparation_action_does_not_retry_cloud():
    import os
    from playwright.sync_api import sync_playwright, expect
    html = (Path(__file__).resolve().parents[1] / 'bridge/footage_browser.html').read_text()
    helper = html.split('async function preparePlayback(', 1)[1].split('async function play(', 1)[0]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
        try:
            page = browser.new_page()
            page.set_content('<main id="host"></main>')
            page.add_script_tag(content="""
              const item={asset_id:'a'.repeat(64),revision:'r1'};
              const selected=item,playback=1,disposed=false;
              window.calls=[];window.resumed=false;
              async function call(name,args){calls.push({name,args});
                if(name==='footage_prepare')return {state:'failed',can_check_local:true};
                return {state:'failed',requested:false};}
              function state(name,message,action){const h=document.querySelector('#host');h.textContent=message;
                if(action){const b=document.createElement('button');b.textContent=action.label;b.onclick=action.run;h.append(b)}}
              function play(){window.resumed=true}
            """ + 'async function preparePlayback(' + helper + """
              void watchPreparation(item,0,playback);
            """)
            expect(page.get_by_role('button', name='Prepare for playback')).to_be_visible()
            assert page.evaluate('calls.map(x=>x.name)') == ['footage_preparation_status']
            page.get_by_role('button', name='Prepare for playback').click()
            expect(page.get_by_role('button', name='Check for local copy')).to_be_visible()
            assert page.evaluate('calls[1].args.check_local') is False
            page.get_by_role('button', name='Check for local copy').click()
            page.wait_for_function('calls.length === 3')
            assert page.evaluate('calls[2].args.check_local') is True
            assert page.evaluate('calls.map(x=>x.name)') == ['footage_preparation_status','footage_prepare','footage_prepare']
        finally:
            browser.close()


def test_cache_only_miss_cannot_acquire(native, monkeypatch):
    asset, _ = shared_asset(native)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    monkeypatch.setattr(native.browser_previews, "cached_window", lambda *args: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("cache-only request attempted source acquisition")

    monkeypatch.setattr(native.browser_previews, "source", forbidden)
    browser = FootageBrowser(lambda: native.r)
    with pytest.raises(ValueError, match="not cached"):
        asyncio.run(browser.open(asset, "r1", profile="standard", cache_only=True))
    assert not browser.sessions
    assert browser.opening == 0


def test_widget_resource_revision_identifies_template():
    import hashlib
    from bridge.mcp_footage import render_footage_widget

    template = (Path(__file__).resolve().parents[1] / "bridge/footage_browser.html").read_text()
    revision = hashlib.sha256(template.encode()).hexdigest()[:12]
    rendered = render_footage_widget()
    assert "__BLACKBOX_WIDGET_REVISION__" not in rendered
    assert revision in rendered


def test_embedded_playback_core_matches_shared_source():
    root = Path(__file__).resolve().parents[1]
    core = (root / "bridge/playback_core.js").read_text().strip()
    for name in ("blackbox-portable-dashboard.html", "bridge/footage_browser.html"):
        html = (root / name).read_text()
        embedded = html.split("/* PLAYBACK_CORE_BEGIN */\n", 1)[1].split("\n/* PLAYBACK_CORE_END */", 1)[0]
        assert embedded == core


def test_cached_mcp_open_rechecks_access_without_acquisition(native, monkeypatch):
    from bridge.media_representations import representation_key

    asset, _ = shared_asset(native)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    broker = native.browser_previews
    duration = broker.source(asset, "r1", online=False)[2]
    end = min(duration, 20)
    key = representation_key(asset, "r1", 0, end, "standard")
    assert broker.cache.put(key, b"derived fixture", duration, end)

    def forbidden(*args, **kwargs):
        raise AssertionError("cache-only open attempted source acquisition")

    monkeypatch.setattr(broker, "open", forbidden)
    browser = FootageBrowser(lambda: native.r)

    async def run():
        opened = await browser.open(asset, "r1", profile="standard", cache_only=True)
        assert opened["state"] == "ready"
        assert browser.chunk(opened["session_id"], 0)[1] == b"derived fixture"
        native.retrieval.set_scope(asset, "private")
        with pytest.raises(ValueError, match="unavailable"):
            browser.chunk(opened["session_id"], 0)
        browser.close(opened["session_id"])

    asyncio.run(run())


def test_readiness_does_not_probe_source(native, monkeypatch):
    asset, _ = shared_asset(native)
    broker = native.browser_previews

    def forbidden(*args, **kwargs):
        raise AssertionError("readiness must not probe a source")

    monkeypatch.setattr(broker, "source", forbidden)
    revision = native.r.get(asset)["revision"]
    readiness = broker.availability(asset, revision)["readiness"]
    assert readiness["schema_version"] == 1
    assert readiness["source_revision"] == revision
    assert readiness["playback"] == "UNKNOWN"
    assert readiness["representation"] is None


def test_prefetch_metrics_are_validated_and_aggregated():
    from bridge.qoe import Event, aggregate, reduce_events

    event = Event.model_validate({
        "session_id": "a" * 32, "trace_id": "a" * 32, "span_id": "b" * 16,
        "sequence": 0, "platform": "web", "asset_id": "c" * 64,
        "kind": "resources", "monotonic_ms": 1,
        "prefetch_hit": True, "prefetch_bytes": 100, "prefetch_waste_bytes": 25,
    })
    event.validate_semantics()
    row = reduce_events([event.model_dump()])
    metrics = aggregate([row])
    assert metrics["prefetch_samples"] == 1
    assert metrics["prefetch_hit_rate"] == 1
    assert metrics["prefetch_bytes"] == 100
    assert metrics["prefetch_waste_bytes"] == 25
    assert aggregate([{}])["prefetch_hit_rate"] is None


def test_mcp_widget_reuses_prefetch_without_second_transfer(tmp_path):
    import base64
    import os
    import shutil
    import subprocess
    from playwright.sync_api import sync_playwright

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    path = tmp_path / "fixture.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=160x90:r=15:d=2", "-c:v", "libx264", "-pix_fmt",
                    "yuv420p", "-movflags", "+faststart", str(path)], check=True)
    media = base64.b64encode(path.read_bytes()).decode()
    root = Path(__file__).resolve().parents[1]
    html = (root / "bridge/footage_browser.html").read_text()
    html = html.replace("<head>", """<head><meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; media-src data:">""")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
        try:
            page = browser.new_page(viewport={"width": 900, "height": 760})
            page.set_content("<html><body></body></html>")
            page.evaluate("""({html,media})=>{
              const frame=document.createElement('iframe');
              frame.sandbox='allow-scripts';frame.style='width:700px;height:700px;border:0';
              window.calls=[];
              window.addEventListener('message',e=>{
                if(e.source!==frame.contentWindow||e.data?.jsonrpc!=='2.0')return;
                const m=e.data,reply=result=>e.source.postMessage({jsonrpc:'2.0',id:m.id,result},'*');
                if(m.method==='ui/initialize')reply({hostContext:{displayMode:'inline',theme:'dark',availableDisplayModes:['inline','fullscreen']}});
                else if(m.method==='ui/notifications/initialized')e.source.postMessage({jsonrpc:'2.0',
                  method:'ui/notifications/tool-result',params:{structuredContent:{query:'fixture',
                    results:[{asset_id:'a'.repeat(64),revision:'r1',filename:'Fixture',
                      start_seconds:0,duration_seconds:2,availability:{preview:'server_cached'}}]}}},'*');
                else if(m.method==='tools/call'){
                  const n=m.params.name,a=m.params.arguments;window.calls.push({name:n,args:a});
                  if(n==='footage_preview_chunk'){
                    reply({structuredContent:{offset:a.offset,size:atob(media).length},content:[],
                      _meta:{'blackbox/media':{kind:'video/mp4',data:media}}});return
                  }
                  const data=n==='footage_preview_open'?{session_id:'fixture',state:'ready',
                    size:atob(media).length,start_seconds:0,end_seconds:2,duration_seconds:2}:
                    n==='footage_poster'?{state:'missing'}:{};
                  reply({structuredContent:data,content:[]})
                }
              });
              frame.srcdoc=html;document.body.append(frame)
            }""", {"html": html, "media": media})
            page.wait_for_function("window.calls.some(c=>c.name==='footage_preview_close')", timeout=10000)
            frame = page.frame_locator("iframe")
            frame.get_by_role("button", name="▶ Play").click()
            video = frame.locator("video")
            video.wait_for()
            video.evaluate("""v=>new Promise((resolve,reject)=>{
              const t=setTimeout(()=>reject(Error('no presented frame')),10000);
              v.requestVideoFrameCallback(()=>{clearTimeout(t);resolve(true)});
              v.play().catch(()=>{});
            })""")
            calls = page.evaluate("window.calls")
            opens = [c for c in calls if c["name"] == "footage_preview_open"]
            assert len(opens) == 1 and opens[0]["args"]["cache_only"] is True
            assert sum(c["name"] == "footage_preview_chunk" for c in calls) == 1
            assert any(c["name"] == "footage_availability" for c in calls)
        finally:
            browser.close()


def test_web_full_durable_uses_persistent_range_route():
    import os
    from playwright.sync_api import sync_playwright
    html = (Path(__file__).resolve().parents[1] / 'blackbox-portable-dashboard.html').read_text()
    fn = 'function nativeBrowserPreview(' + html.split('function nativeBrowserPreview(', 1)[1].split(
        '// Preparation only reads', 1)[0]
    core = (Path(__file__).resolve().parents[1] / 'bridge/playback_core.js').read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
        try:
            page = browser.new_page()
            page.set_content('<main></main>')
            page.add_script_tag(content=core + """
              const id='a'.repeat(64),revision='r1',session='b'.repeat(48);
              let complete=true;
              async function requestBridge(path,options){
                if(options?.method==='DELETE')return {};
                return {session_id:session,asset_id:id,revision,network_allowed:false,
                  original_export:false,start:0,end:20,source_duration:430,
                  durable_full:complete,durable_duration:complete?430:null,
                  preview_bytes:100,state:'ready',url:'/api/media/browser-previews/'+session+'/video'}
              }
            """ + fn + """
              window.check=async full=>{
                complete=full;const t=nativeBrowserPreview(id,revision);
                const s=await t.ready;t.close();return s
              };
            """)
            full = page.evaluate('check(true)')
            partial = page.evaluate('check(false)')
            assert full['complete'] and not full['temporary'] and full['end'] == 430
            assert full['url'] == '/api/media/durable/' + 'a' * 64 + '/video?revision=r1'
            assert not partial['complete'] and partial['temporary'] and partial['end'] == 20
            assert '/browser-previews/' in partial['url']
        finally:
            browser.close()


def test_dashboard_full_playback_and_scrub_beyond_preview_window(tmp_path):
    import os
    import shutil
    import subprocess
    from playwright.sync_api import sync_playwright

    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg required')
    movie = tmp_path / 'playback.mp4'
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
        'testsrc2=size=160x90:rate=8:duration=40', '-an', '-c:v', 'libx264',
        '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(movie),
    ], check=True)
    data = movie.read_bytes()
    root = Path(__file__).resolve().parents[1]
    html = (root / 'blackbox-portable-dashboard.html').read_text()
    core = (root / 'bridge/playback_core.js').read_text()
    full = html[html.index('function openPreparedWeb('):html.index('let activeInlineMedia=null')]
    immersive = html[html.index('function attachImmersiveMedia('):html.index('// END immersive media surface')]
    transport = html[html.index('function companionMediaSurface('):html.index('const MediaFirst=')]
    requests = []
    offline = False

    def route_request(route):
        url = route.request.url
        requests.append(url)
        if '/api/media/durable/' in url:
            if offline:
                route.fulfill(status=503, body='Unavailable')
                return
            value = route.request.headers.get('range')
            start, end = 0, len(data) - 1
            if value:
                left, right = value.removeprefix('bytes=').split('-')
                start = int(left or 0)
                end = min(int(right) if right else end, end)
            headers = {'Accept-Ranges': 'bytes', 'Content-Type': 'video/mp4',
                       'Content-Length': str(end - start + 1)}
            if value:
                headers['Content-Range'] = f'bytes {start}-{end}/{len(data)}'
            route.fulfill(status=206 if value else 200, headers=headers, body=data[start:end + 1])
        elif url == 'http://blackbox.test/':
            route.fulfill(status=200, content_type='text/html',
                          body='<article id="card"><div class="media-visual"><img></div></article>')
        else:
            route.fulfill(status=404, body='Unavailable')

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
        try:
            page = browser.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('http://blackbox.test/**', route_request)
            page.goto('http://blackbox.test/')
            page.add_script_tag(content=core + """
              window.BLACKBOX_PREDICTIVE_PLAYBACK=false;
              let activeInlineMedia=null,sharedSampleOwner=null;
              function spatialSceneState(){}
              function mediaViewportActive(){return false}
            """ + full + immersive + transport + """
              const card=document.querySelector('#card'),visual=card.firstElementChild;
              const asset={asset_id:'a'.repeat(64),revision:'r1',source:'apple_photos',duration:40};
              attachImmersiveMedia(card,visual,visual.querySelector('img'),{
                source:asset,bounds:{start:5,end:10},
                openStream:(ask,at,end)=>{
                  window.lastOpen={at:at??null,end:end??null};
                  return openPreparedWeb(asset,0,null,ask)
                }
              });
              companionMediaSurface(card,{always:true,bounds:()=>card.spatialBounds(),
                start:()=>card.playFullImmersive(),seek:t=>card.seekImmersive(t)});
              window.framesShown=0;
              card.addEventListener('companion:playback',e=>{
                if(e.detail.state==='playing')window.framesShown++
              });
              window.start=()=>card.playFullImmersive();
            """)
            page.evaluate('start()')
            try:
                page.wait_for_function('window.framesShown > 0', timeout=7000)
            except Exception:
                state = page.evaluate("""() => ({text:document.body.innerText,
                  video:document.querySelector('video') && {src:document.querySelector('video').currentSrc,
                  error:document.querySelector('video').error?.message,
                  ready:document.querySelector('video').readyState,
                  paused:document.querySelector('video').paused}})""")
                raise AssertionError((state, errors, requests))
            assert page.evaluate('window.lastOpen') == {'at': None, 'end': None}
            assert page.locator('input[aria-label="Playback position"]').get_attribute('max') == '40'
            page.locator('input[aria-label="Playback position"]').evaluate(
                "(s)=>{s.value='35';s.dispatchEvent(new Event('input',{bubbles:true}))}")
            page.wait_for_function("document.querySelector('video').currentTime >= 35", timeout=10000)
            page.get_by_role('button', name='Pause video').click()
            page.wait_for_function("document.querySelector('video').paused")
            page.get_by_role('button', name='Play video').click()
            page.wait_for_function("!document.querySelector('video').paused")
            assert not any('browser-previews' in url for url in requests)
            offline = True
            page.evaluate("card.stopImmersive(); start()")
            page.get_by_role('button', name='Inspect or prepare video').click()
            assert page.get_by_role('button', name='Retry playback').is_visible()
            assert page.get_by_role('dialog').get_by_text('Desktop media storage is unavailable.', exact=False).is_visible()
        finally:
            browser.close()
