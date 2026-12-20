"""Browser acceptance of saved multitrack and waveform splice review.
Controlled audiovisual media verifies browser playback, not Photos commissioning.
"""
import os
import subprocess
import io
import zipfile
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

ROOT=Path(__file__).resolve().parents[1]


def test_large_track_candidate_pages_preserve_edits():
    helper=(ROOT/'blackbox-portable-dashboard.html').read_text().split('function editorialTrackEditor(')[1].split('function initContextualDiscoveries(')[0]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        page=browser.new_page()
        page.set_content('<main></main>')
        page.add_script_tag(content="""let fixture,submitted;
          async function requestBridge(path,opts={}){
            if(path.endsWith('/track-drafts')){submitted=JSON.parse(opts.body);
              return {revision_id:'a'.repeat(64),content:{tracks:{broll:[]}}}}
            return fixture
          }
          function savedTrackReview(){return document.createElement('div')}
          function openCutReview(){}
          function editorialTrackEditor("""+helper)
        for count in (8,16,32,64):
            page.evaluate("""async count=>{
              const dialogue=Array.from({length:count},(_,i)=>({evidence_id:'d'+i,
                timeline_start_us:i*2000000,duration_us:2000000,start_us:0,end_us:2000000}));
              const broll_candidates=dialogue.map((d,i)=>({evidence_id:'b'+i,supports_evidence_id:d.evidence_id,
                timeline_start_us:d.timeline_start_us,duration_us:1000000,start_us:0,end_us:1000000}));
              fixture={track_plan_id:'p',profile:'personal_story',tracks:{picture:dialogue,dialogue,broll_candidates}};
              const main=document.querySelector('main');main.replaceChildren();
              const panel=editorialTrackEditor({relationship_id:'test'},'personal_story');main.append(panel);await panel.load()
            }""",count)
            overlay=page.locator('.editorial-track-editor section').filter(has_text='B-roll — muted overlay candidates')
            assert overlay.locator('input[type=checkbox]').count()==min(12,count)
            overlay.get_by_label('Include B-roll b0').uncheck()
            if count>12:
                overlay.get_by_role('button',name='Next',exact=True).click()
                overlay.get_by_label('B-roll start seconds b12').fill('24.5')
                overlay.get_by_role('button',name='Previous',exact=True).click()
                expect(overlay.get_by_label('Include B-roll b0')).not_to_be_checked()
            page.get_by_label('I reviewed this multitrack edit').check()
            page.get_by_role('button',name='Save multitrack revision').click()
            body=page.evaluate('submitted')
            assert len(body['overlays'])==count-1
            assert all(x['evidence_id']!='b0' for x in body['overlays'])
            if count>12:assert next(x for x in body['overlays'] if x['evidence_id']=='b12')['timeline_start_us']==24500000
        browser.close()


def test_splice_preview_save_grant_play_release(tmp_path):
    media=tmp_path/'track.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=160x90:r=30:d=3',
                    '-f','lavfi','-i','sine=frequency=440:sample_rate=48000:duration=3',
                    '-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac','-movflags','+faststart',str(media)],check=True)
    package=io.BytesIO()
    with zipfile.ZipFile(package,'w') as archive:
        archive.writestr('video.mp4',media.read_bytes())
        archive.writestr('review.json','{}')
    helper=(ROOT/'blackbox-portable-dashboard.html').read_text().split('// BEGIN saved multitrack playback')[1].split('// END saved multitrack playback')[0]
    draft_id,revision,plan,job,grant='a'*64,'b'*64,'c'*64,'d'*32,'e'*48
    receipt={'job_id':'f'*32,'audio_alignment':{'state':'matched','waveform_correspondence_verified':True,
      'lag_samples':0,'sources':[{'interval':{'start':0,'end':4000000}},{'interval':{'start':0,'end':4000000}}]}}
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),headless=True)
        for width in (390,1440):
            page=browser.new_page(viewport={'width':width,'height':844})
            calls=[];errors=[];released=False
            page.on('pageerror',lambda e:errors.append(str(e)))
            def route(r):
                nonlocal released
                path=r.request.url.split('?',1)[0].removeprefix('https://companion.test')
                if path=='/':return r.fulfill(body='<main></main>',content_type='text/html')
                if path.endswith('/files/video'):return r.fulfill(body=media.read_bytes(),content_type='video/mp4')
                body=r.request.post_data_json if r.request.method=='POST' else None
                calls.append((path,body))
                if path.endswith('/splice-review'):
                    result=dict(draft_id=draft_id,revision_id=revision,state='review_only' if body['confirmed'] else 'proposed',execution_authorized=False,
                        content=dict(splice_review=dict(receipt_id=receipt['job_id'],cut_us=body['cut_us']),tracks=dict(picture=[dict(start_us=0,end_us=body['cut_us']),dict(start_us=body['cut_us'],end_us=4000000)])))
                elif path.endswith('/render-plan'):
                    result=dict(plan_id=plan,plan=dict(composition_revision=revision,draft_id=draft_id),execution_authorized=False)
                elif path.endswith('/render-grant'):
                    result=dict(revision=revision,plan_id=plan,grant_id=grant,expires_in=120)
                elif path.endswith('/release'):
                    released=True;result=dict(job_id=job,recipe_retained=True)
                elif path.endswith('/renders') and r.request.method=='GET':
                    result=dict(revision=revision,jobs=[],executor_available=True,source_transfer_grant_required=True)
                elif path.endswith('/destination-review'):
                    result=dict(job_id=job,revision=revision,plan_id=plan,profile='cdaprod_youtube_shorts',artifact={'sha256':'8'*64},
                        artifact_verified=True,publication_authorized=False,rights_cleared=False,review_id='9'*64,
                        checks={'aspect_preference_met':False,'duration_preference_met':False,'independent_stock_interval':True},local_review_ready=False)
                elif path.endswith('/destination-export'):
                    assert body==dict(profile='cdaprod_youtube_shorts',review_id='9'*64,confirmed=True)
                    import hashlib
                    raw=media.read_bytes()
                    return r.fulfill(body=raw,content_type='video/mp4',headers={'X-Review-Id':'9'*64,'X-Video-SHA256':hashlib.sha256(raw).hexdigest(),'X-Video-Size':'720x1280','Content-Length':str(len(raw))})
                elif path.endswith('/destination-bundle'):
                    assert body==dict(profile='cdaprod_youtube_shorts',review_id='9'*64,confirmed=True)
                    return r.fulfill(body=package.getvalue(),content_type='application/zip',headers={'X-Review-Id':'9'*64})
                elif path.endswith('/renders') or path.endswith('/'+job):
                    result=dict(job_id=job,revision=revision,plan_id=plan,state='completed',temporary=True,artifact_present=not released,playback_url='/api/media/renders/'+job+'/files/video',artifact={'sha256':'8'*64})
                else:result={}
                return r.fulfill(json=result)
            page.route('https://companion.test/**',route)
            page.goto('https://companion.test/')
            page.add_script_tag(content="""const playbackPanelCleanups=new Set();function bridgeConfig(){return {url:location.origin}} async function requestBridge(path,opts={}){const r=await fetch(path,opts);if(!r.ok)throw Error('Request failed');return r.json()}"""+helper)
            page.evaluate('(receipt)=>document.querySelector("main").append(waveformSpliceEditor(receipt))',receipt)
            expect(page.get_by_role('button',name='Save waveform splice')).to_be_disabled()
            page.get_by_role('button',name='Preview waveform splice').click()
            expect(page.get_by_text('Review the exact cut before saving.')).to_be_visible()
            assert calls[-1][1]==dict(cut_us=2000000,confirmed=False)
            page.get_by_label('Save this reviewed splice draft').check()
            page.get_by_label('Splice cut in first source seconds').fill('1.5')
            expect(page.get_by_role('button',name='Save waveform splice')).to_be_disabled()
            page.get_by_role('button',name='Preview waveform splice').click()
            expect(page.get_by_text('Review the exact cut before saving.')).to_be_visible()
            page.get_by_label('Save this reviewed splice draft').check()
            page.get_by_role('button',name='Save waveform splice').click()
            page.get_by_text('Render & play saved tracks',exact=True).click()
            expect(page.get_by_text('Saved tracks ready · no execution authorized')).to_be_visible()
            page.get_by_label('Confirm rendering this saved track revision').check()
            expect(page.get_by_role('button',name='Render saved tracks')).to_be_disabled()
            page.get_by_label('Permit temporary transfer of exact current Photos sources').check()
            page.get_by_role('button',name='Authorize track source transfer').click()
            expect(page.get_by_text('Source transfer authorized · confirm render separately')).to_be_visible()
            page.get_by_role('button',name='Render saved tracks').click()
            expect(page.get_by_text('Temporary track render · Picture/dialogue fidelity not verified')).to_be_visible()
            expect(page.get_by_label('Local delivery destination')).to_be_hidden()
            page.get_by_text('Optional destination formats').click()
            page.get_by_label('Local delivery destination').select_option('cdaprod_youtube_shorts')
            page.get_by_role('button',name='Validate destination preparation').click()
            expect(page.get_by_text('Fit to 720×1280 with padding',exact=False)).to_be_visible()
            with page.expect_download() as download:
                page.get_by_role('button',name='Prepare and download MP4').click()
            assert download.value.path().read_bytes()==media.read_bytes()
            with page.expect_download() as bundle:
                page.get_by_role('button',name='Download local review bundle').click()
            assert bundle.value.path().read_bytes()==package.getvalue()
            expect(page.get_by_role('button',name='Download destination review')).to_be_enabled()
            page.locator('video').evaluate('(v)=>{v.muted=true;return v.play()}')
            page.wait_for_function('document.querySelector("video").currentTime>0.25')
            assert page.locator('video').evaluate('(v)=>v.videoWidth')==160
            page.get_by_role('button',name='Discard temporary track video').click()
            expect(page.get_by_text('Temporary copy released · saved tracks can be rendered again')).to_be_visible()
            assert page.locator('video').get_attribute('src') is None
            assert [b for path,b in calls if path.endswith('/render-grant') or path.endswith('/renders') and b] == [dict(revision=revision,plan_id=plan,confirmed=True)]*2
            assert not errors,errors
            page.close()
        browser.close()
