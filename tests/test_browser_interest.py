"""Browsing/rendering is passive; explicit card interactions produce bounded hints."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
ROOT=Path(__file__).resolve().parents[1]

def test_web_card_interest_is_explicit_and_deduplicated():
    calls=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page()
        def route(r):
            if r.request.url.endswith('/api/media/interest'):
                calls.append(r.request.post_data_json);return r.fulfill(json={'priority_recorded':True})
            if '/auth/operator/check' in r.request.url:return r.fulfill(status=401,json={'detail':'Sign in'})
            if '/api/media/library/grid.js' in r.request.url:return r.fulfill(body=(ROOT/'bridge/library_grid.js').read_text(),content_type='application/javascript')
            return r.fulfill(body=Path(os.getenv('INTEREST_DASHBOARD',str(ROOT/'blackbox-portable-dashboard.html'))).read_text(),content_type='text/html')
        page.route('https://companion.test/**',route)
        page.goto('https://companion.test/')
        page.evaluate('''() => {
          const asset={asset_id:'a'.repeat(64),revision:'r1',source:'apple_photos',media_type:'video',filename:'fixture.mov',duration:10,context:{}};
          const card=window.CompanionLibraryHost.mediaAssetCard(asset);card.id='interest-fixture';document.body.append(card);
        }''')
        assert not calls
        # Dispatch events to the actual existing card, without source acquisition.
        page.evaluate("document.getElementById('interest-fixture').click()")
        page.wait_for_function("true")
        page.evaluate("document.getElementById('interest-fixture').click()")
        page.evaluate("document.getElementById('interest-fixture').dispatchEvent(new Event('play'))")
        page.wait_for_timeout(200)
        assert [c['action'] for c in calls]==['select','play']
        assert all(c['revision']=='r1' for c in calls)
        browser.close()


def test_seed_review_grid_is_explicit_and_revision_bound():
    calls=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page()
        page.set_content('<div id="view-library"><div id="library-grid-host"></div></div><div id="library-grid-status"></div>')
        page.evaluate("""() => {
          const asset={asset_id:'a'.repeat(64),revision:'r1',source:'apple_photos',media_type:'video',filename:'fixture.mov'};
          window.seedCalls=[];
          window.CompanionLibraryHost={
            bridgeConfig:()=>({url:'https://companion.test'}),
            requestBridge:async(path,opts={})=>{
              if(path.includes('/library/index'))return {items:[asset],total:1};
              if(path.includes('/card-context'))return {assets:[asset]};
              window.seedCalls.push({path,method:opts.method||'GET',body:opts.body?JSON.parse(opts.body):null});
              if(path.endsWith('/chapters'))return {chapter_count:1,scene_count:6};
              if(opts.method==='POST')return {relationship_id:'d'.repeat(64)};
              return {seed_asset_id:asset.asset_id,seed_revision:'r1',candidate_id:'b'.repeat(64),
                sources:Array.from({length:6},()=>({scene_intervals:[{}],evidence:[{excerpt:'Observed scene'}]})),scene_intervals:Array(6).fill({})};
            },
            resetMediaCollection:node=>node.replaceChildren(),
            mediaAssetCard:()=>{const node=document.createElement('article');node.mediaBody=document.createElement('section');node.append(node.mediaBody);return node},
            assetContextEditor:async()=>{}
          };
        }""")
        page.add_script_tag(content=(ROOT/'bridge/library_grid.js').read_text())
        page.evaluate("window.CompanionLibraryGrid.show()")
        expect(page.locator('#library-overview')).to_contain_text('1 references')
        page.get_by_label('Media library viewport').press('Enter')
        expect(page.get_by_role('button',name='Find related footage')).to_be_visible()
        assert page.evaluate('window.seedCalls')==[]
        page.get_by_role('button',name='Find related footage').click()
        expect(page.get_by_text('6 related recordings',exact=False)).to_be_visible()
        assert [c['method'] for c in page.evaluate('window.seedCalls')]==['GET']
        page.get_by_role('button',name='Save reviewed group').click()
        expect(page.get_by_text('Saved to Projects',exact=False)).to_contain_text('6 review scenes')
        calls=page.evaluate('window.seedCalls')
        assert [c['method'] for c in calls]==['GET','POST','GET']
        assert calls[1]['body']=={'revision':'r1','candidate_id':'b'*64,'confirmed':True}
        browser.close()
