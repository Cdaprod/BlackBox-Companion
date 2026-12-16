"""Spatial explorer browser contract: all media is synthetic, no native or cloud access.
Set SPATIAL_TEST_REF to an exact Git commit to run against that snapshot without
changing the shared worktree. Optional COMPANION_BROWSER_CHANNEL selects Chrome.
"""
import base64
import io
import os
import subprocess
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image
from playwright.sync_api import sync_playwright

root=Path(__file__).resolve().parents[1]
ref=os.getenv('SPATIAL_TEST_REF')
html=subprocess.check_output(['git','show',ref+':blackbox-portable-dashboard.html'],cwd=root,text=True) if ref else (root/'blackbox-portable-dashboard.html').read_text()
# Optional photographic review uses local public/system posters only; never fetch originals.
photo_dir=os.getenv("SPATIAL_PHOTO_DIR")
def jpeg(color):
    if photo_dir:
        index=[(220,20,20),(20,220,20),(20,20,220)].index(color)
        return base64.b64encode(Path(photo_dir,f"{index}.jpg").read_bytes()).decode()
    buf=io.BytesIO()
    Image.new('RGB',(96,54),color).save(buf,'JPEG',quality=95)
    return base64.b64encode(buf.getvalue()).decode()
frames=[dict(seconds=t,jpeg=jpeg(color)) for t,color in [(2,(220,20,20)),(4,(20,220,20)),(8,(20,20,220))]]
assets=[dict(asset_id='fixture'+str(i),revision='r1',filename='fixture'+str(i)+'.mov',source='apple_photos',media_type='video',duration=10,context=dict(description='Synthetic scene '+str(i))) for i in range(3)]
suggestions=[dict(asset_id=a['asset_id'],clip_id='clip'+str(i),revision='r1',filename=a['filename'],start=2,end=9,duration=10,stale=False,review_topic='tools',context=a['context'],recommendation_basis=['Synthetic evidence']) for i,a in enumerate(assets)]
relationship=dict(relationship_id='fixture-group',shared_concepts=['tools'],assets=assets,sources=[dict(selection_id='clip'+str(i)) for i in range(3)])
payloads={'/auth/operator/check':{},'/auth/status':dict(state='disconnected',enabled=False,message='Synthetic'),'/api/media/interval-suggestions':dict(suggestions=suggestions),'/api/media/relationships':dict(relationships=[relationship]),'/api/media/narratives':dict(narratives=[dict(asset=assets[0],excerpt='Synthetic dialogue',basis='Speech evidence',segments=[dict(start_us=1000000,end_us=3000000,text='First words',provenance='machine_transcript'),dict(start_us=3000000,end_us=6000000,text='Second words',provenance='machine_transcript'),dict(start_us=6000000,end_us=9000000,text='Third words',provenance='machine_transcript'),dict(start_us=-1,end_us=9999999,text='Invalid span',provenance='machine_transcript')])]),'/api/media/production-opportunities':dict(opportunities=[]),'/api/media/compositions':dict(compositions=[]),'/api/media/discoveries':dict(discoveries=[]),'/api/media/index/status':dict(analyzed_assets=2,discovered_assets=2,progressive=dict(policy=dict(enabled=True))),'/api/media/card-context':dict(assets=assets),'/api/inventory':dict(total=0,sync_history=[],videos=[])}


# Browser-only acceptance: fixtures never resolve original media.
with sync_playwright() as pw:
 browser=pw.chromium.launch(channel=os.getenv('COMPANION_BROWSER_CHANNEL') or None,args=['--no-sandbox'])
 for width in (320,390,430,768,1440):
  page=browser.new_page(viewport={'width':width,'height':900},has_touch=width<500)
  errors=[];requests=[]
  page.on('pageerror',lambda e:errors.append(str(e)))
  def route(r):
   path=urlparse(r.request.url).path;requests.append((r.request.method,path))
   if path=='/':return r.fulfill(content_type='text/html',body=html)
   if path.endswith('.js'):return r.fulfill(content_type='application/javascript',body='')
   if path.endswith('/preview-frames') or path.endswith('/storyboard'):
    i=next((i for i in range(3) if 'fixture'+str(i) in path),0)
    data={'frames':[dict(seconds=f['seconds'],jpeg=frames[(j+i)%3]['jpeg']) for j,f in enumerate(frames)]}
   else:data=payloads.get(path,dict(state='pending',frames=[]))
   return r.fulfill(json=data)
  page.route('**/*',route)
  page.goto('https://companion.test/')
  page.locator('#open-media-library').click()
  strip=page.locator('#assets-related .scene-strip').first
  strip.scroll_into_view_if_needed()
  cards=strip.locator('.immersive-card')
  cards.first.wait_for()
  for i in range(cards.count()):
   cards.nth(i).evaluate('(el,frames)=>el.setPreviewFrames(frames)',[{**f,'jpeg':frames[(j+i)%len(frames)]['jpeg']} for j,f in enumerate(frames)])
  chooser=page.locator('#assets-related .scene-chooser').first
  if cards.count()>1:
   chooser.get_by_role('button',name='Emphasize scene 2').click()
   assert cards.nth(1).get_attribute('aria-current')=='true'
   assert cards.nth(1).get_attribute('data-preview-motion')=='idle'
  review=page.locator('#assets-related .spatial-sequence-tools').first.get_by_role('button',name='Review sampled scenes')
  def pacing(active=False):
   return page.evaluate('''active=>new Promise(resolve=>{
    let intervals=[],previous=performance.now(),last='',transitions=0;
    function tick(t){
     intervals.push(t-previous);previous=t;
     if(active){
      const strip=document.querySelector('#assets-related .scene-strip');
      const panel=strip?.querySelector('[data-spatial-state=active]');
      const key=panel?String([...strip.children].indexOf(panel)):'';
      if(key&&key!==last){transitions++;last=key}
      const button=document.querySelector('#assets-related .spatial-sequence-tools button');
      if(button?.textContent==='Review sampled scenes')button.click();
     }
     if(intervals.length< (active?480:300))requestAnimationFrame(tick);
     else resolve({intervals:intervals.slice(1).sort((x,y)=>x-y),transitions})
    }
    requestAnimationFrame(tick)
   })''',active)
  idle=pacing()['intervals'] if width in (390,1440) else None
  before=len(requests);review.click()
  if idle:
   measured=pacing(True);active=measured['intervals']
   assert measured['transitions']>=4,measured['transitions']
   print(f'{width}px: idle p95 {idle[int(.95*(len(idle)-1))]:.1f}ms; active p95 {active[int(.95*(len(active)-1))]:.1f}ms; {measured["transitions"]} scene transitions',flush=True)
  page.wait_for_function("document.querySelector('#assets-related .scene-panel[data-spatial-state=active]')")
  anchors=cards.evaluate_all("els=>els.map(el=>el.offsetLeft)")
  dest=Path(os.environ['SPATIAL_SCREENSHOT_DIR']) if os.getenv('SPATIAL_SCREENSHOT_DIR') else None
  if dest and width in (390,1440):
   dest.mkdir(parents=True,exist_ok=True)
   page.screenshot(path=str(dest/f'spatial-active-{width}.png'))
  status=page.locator('#assets-related .spatial-sequence-tools small').first
  status.wait_for()
  page.wait_for_function("document.querySelector('#assets-related .spatial-sequence-tools small').textContent.includes('Sample review complete')",timeout=10000)
  if dest:
   if cards.count()>1:
    chooser.get_by_role('button',name='Emphasize scene 2').click()
    page.wait_for_timeout(450)
   dest.mkdir(parents=True,exist_ok=True)
   images=cards.locator('.media-visual img')
   for img in images.all():
    img.evaluate('el=>el.decode().catch(()=>{})')
   if width in (390,1440):
    print('image state',width,images.evaluate_all('els=>els.map(e=>[e.hidden,e.naturalWidth,e.getAttribute("src")?.length])'),flush=True)
   strip.screenshot(path=str(dest/f'spatial-stage-{width}.png'))
   page.screenshot(path=str(dest/f'spatial-{width}.png'),full_page=True)
  assert cards.evaluate_all("els=>els.map(el=>el.offsetLeft)")==anchors
  assert not any(method=='POST' or '/video' in path or '/streams' in path for method,path in requests[before:])
  assert not page.evaluate('document.documentElement.scrollWidth>innerWidth')
  assert not errors,errors
  print(f'{width}px: stable scene anchors, sampled review, no media acquisition',flush=True)
  page.close()
 browser.close()
