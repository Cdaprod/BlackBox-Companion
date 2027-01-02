"""UX-01: category evidence must support the displayed category."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]

def test_visual_category_evidence():
    html = (ROOT / 'blackbox-portable-dashboard.html').read_text()
    helper = html.split('/* UX01_EVIDENCE_BEGIN */', 1)[1].split('/* UX01_EVIDENCE_END */', 1)[0]
    concepts = 'const railConcepts=' + html.split('const railConcepts=', 1)[1].split(' const railDefaults=', 1)[0]
    script = helper + concepts + r"""
const assert=require('node:assert/strict');
assert.equal(matchesVisualConcept('A river between mountains',railConcepts.nature),true);
assert.equal(matchesVisualConcept('A person in an indoor room with a mountain painting',railConcepts.nature),false);
assert.equal(matchesVisualConcept('A person at a desk',railConcepts.nature),false);
assert.equal(matchesVisualConcept('A view of mountains through a doorway',railConcepts.nature),false);
assert.equal(matchesVisualConcept('A window overlooking a meadow',railConcepts.nature),false);
assert.equal(matchesVisualConcept('A printed circuit board with soldering',railConcepts.engineering),true);
assert.equal(matchesVisualConcept('A person holding a game controller',railConcepts.engineering),false);
assert.equal(matchesVisualConcept(null,railConcepts.nature),false);
"""
    subprocess.run(['node', '-e', script], check=True)

def test_canonical_poster_uses_only_verified_derivative(tmp_path):
    import shutil
    from types import SimpleNamespace
    import pytest
    from bridge.photo_thumbnails import canonical_poster, poster_dimensions
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg not installed')
    video = tmp_path / 'derivative.mp4'
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'color=c=blue:s=320x180:d=1', '-c:v', 'mpeg4', str(video)], check=True)
    class Store:
        valid = True
        def lookup(self, asset, revision):
            return (video, {}) if self.valid and (asset, revision)==('asset','r1') else None
        def current(self, asset, revision):
            return self.valid
    store = Store()
    runtime = SimpleNamespace(native=SimpleNamespace(durable=store))
    jpeg = canonical_poster(runtime, 'asset', 'r1')
    assert jpeg and poster_dimensions(jpeg)==(320,180)
    assert canonical_poster(runtime, 'asset', 'r2') is None
    store.valid=False
    assert canonical_poster(runtime, 'asset', 'r1') is None

def test_library_capture_order_is_explicit(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from bridge.assets import Runtime, install as install_assets
    from bridge.inventory import Inventory
    from bridge.native_agents import NativeAgents, Discovery, install as install_native
    runtime=Runtime(Inventory(tmp_path/'catalog.sqlite3'))
    native=NativeAgents(runtime);runtime.native=native
    app=FastAPI()
    def owner(req):return None
    install_assets(app,runtime,owner);install_native(app,native,owner)
    with TestClient(app) as client:
        agent=native.pair('Fixture')['agent_id']
        native.discover(agent,Discovery.model_validate({'assets':[
            {'local_identifier':'old','revision':'r1','filename':'z.mov','duration':2,'width':1920,'height':1080,'creation_date_ms':1000},
            {'local_identifier':'new','revision':'r1','filename':'a.mov','duration':2,'width':1920,'height':1080,'creation_date_ms':2000}]}))
        rows=client.get('/api/media/library/index?media_type=video&sort=captured_desc').json()['items']
        assert [r['filename'] for r in rows]==['a.mov','z.mov']
        assert client.get('/api/media/library/index?sort=invalid').status_code==422


def test_dashboard_shell_cannot_be_cached():
    html=(ROOT / 'blackbox-portable-dashboard.html').read_text()
    caddy=(ROOT / 'bridge/Caddyfile').read_text()
    assert '<meta name="blackbox-ui-build" content="ux01-shell-5">' in html
    assert 'header X-BlackBox-UI-Build "ux01-shell-5"' in caddy
    assert 'header Cache-Control "no-store, max-age=0"' in caddy
    assert "method:'HEAD',cache:'no-store'" in html


def test_home_paints_before_optional_intelligence():
    html=(ROOT / 'blackbox-portable-dashboard.html').read_text()
    start="  void assetCatalog('/api/media/library/index?media_type=video&limit=8&sort=captured_desc').then(index=>{"
    body=html.split(start,1)[1].split("\n  })\n   .catch",1)[0]
    script=r"""
const assert=require('node:assert/strict');
const run=new Function('index','assetId','assetRevision','sourceObject','current',
  'reconcileHome','hydrateCardContexts',BODY);
const events=[];
run({items:[{asset_id:'a',revision:'r'}]},()=>true,()=>true,x=>x,()=>true,
  ()=>events.push(['paint',global.mediaRows.length]),
  ()=>{events.push(['hydrate']);return new Promise(()=>{})});
assert.deepEqual(events,[['paint',1],['hydrate']]);
""".replace('BODY', __import__('json').dumps(body))
    subprocess.run(['node','-e',script],check=True)


def test_atlas_resolves_missing_artwork_without_eager_photokit_requests():
    import asyncio
    from collections import OrderedDict
    from bridge.photo_thumbnails import MediaPresentation
    presentation=MediaPresentation.__new__(MediaPresentation)
    assets={str(i):{'asset_id':str(i),'source':'apple_photos','revision':'r',
                    '_photo_source':('agent','local',0)} for i in range(11)}
    reads=[];resolved=[]
    class Photos:
        def read(self,asset,runtime,admit):
            reads.append(admit)
            return (b'poster','ready') if asset['asset_id']=='0' else (None,'missing')
    presentation.runtime=None
    presentation.providers={'apple_photos':Photos()}
    presentation.cache=OrderedDict([(('apple_photos','1','r'),b'canonical')])
    presentation.asset_refs=lambda ids:{i:assets[i] for i in ids}
    async def resolve(asset_id,revision,asset):
        resolved.append(asset_id)
        return b'frame','ready'
    presentation.get=resolve
    refs=[{'asset_id':str(i),'revision':'r'} for i in range(11)]
    refs.append({'asset_id':'0','revision':'old'})
    tiles=asyncio.run(presentation.atlas_tiles(refs))
    assert not any(reads)
    assert tiles[:2]==[b'poster',b'canonical']
    assert resolved==[str(i) for i in range(2,10)]
    assert tiles[10:]==[None,None]


def test_catalog_search_includes_unindexed_filesystem_and_photos(tmp_path,monkeypatch):
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from bridge.assets import Runtime, install as install_assets
    from bridge.inventory import Inventory
    from bridge.native_agents import NativeAgents, Discovery, install as install_native
    monkeypatch.setenv('MEDIA_SOURCE_ROOTS',json.dumps({'share':str(tmp_path)}))
    runtime=Runtime(Inventory(tmp_path/'catalog.sqlite3'))
    native=NativeAgents(runtime);runtime.native=native
    app=FastAPI()
    def owner(req):pass
    install_assets(app,runtime,owner);install_native(app,native,owner)
    (tmp_path/'Workshop desktop.mp4').write_bytes(b'catalog-only')
    file=runtime.register('share','Workshop desktop.mp4')
    with TestClient(app) as client:
        agent=native.pair('Fixture')['agent_id']
        found=native.discover(agent,Discovery.model_validate({'assets':[
            {'local_identifier':'photo','revision':'r1','filename':'Workshop phone.mov',
             'duration':12,'width':1920,'height':1080}]}))
        photo=found['assets'][0]['asset_id']
        route='/api/media/library/index'
        page=client.get(route,params={'query':'Workshop','media_type':'video','limit':1}).json()
        assert page['total']==2 and len(page['items'])==1
        rest=client.get(route,params={'query':'Workshop','media_type':'video','exclude':photo}).json()
        assert [(a['asset_id'],a['revision'],a['source']) for a in rest['items']]==[
            (file['asset_id'],file['revision'],'share')]
        assert client.get(route,params={'exclude':'bad'}).status_code==422
        assert client.get(route,params={'orientation':'invalid'}).status_code==422
        assert client.get(route,params={'query':'%'}).json()['total']==0


def test_mixed_source_selection_and_composition_without_embeddings(tmp_path,monkeypatch):
    import json
    import shutil
    import pytest
    from bridge.assets import Runtime
    from bridge.inventory import Inventory
    from bridge.native_agents import NativeAgents, Discovery, VirtualClip
    from bridge.production import Composition
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg tools unavailable')
    monkeypatch.setenv('MEDIA_SOURCE_ROOTS',json.dumps({'share':str(tmp_path)}))
    video=tmp_path/'local.mp4'
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
                    'color=c=blue:s=160x90:d=3','-c:v','mpeg4',str(video)],check=True)
    runtime=Runtime(Inventory(tmp_path/'catalog.sqlite3'))
    native=NativeAgents(runtime);runtime.native=native
    file=runtime.register('share','local.mp4')
    agent=native.pair('Fixture')['agent_id']
    photo=native.discover(agent,Discovery.model_validate({'assets':[
        {'local_identifier':'photo','revision':'r1','filename':'phone.mov',
         'duration':3,'width':160,'height':90}]}))['assets'][0]['asset_id']
    selections=[native.clip(VirtualClip(asset_id=a,revision=r,start=0,end=2,name='Selection'))['clip_id']
                for a,r in ((photo,'r1'),(file['asset_id'],file['revision']))]
    result=native.production.compose(Composition(name='Mixed sources',selection_ids=selections,
        source_trims=[None,{'start':500000,'end':1500000}]))
    assert [x['source']['asset_id'] for x in result['content']['timeline']]==[photo,file['asset_id']]
    assert result['content']['timeline'][1]['duration']==1000000
    video.write_bytes(b'changed')
    with pytest.raises(ValueError):
        native.clip(VirtualClip(asset_id=file['asset_id'],revision=file['revision'],
                                start=0,end=1,name='Stale'))
