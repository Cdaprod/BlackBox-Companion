"""Authenticated preview transfer against actual Runtime, NativeAgents and SQLite."""
import base64
import subprocess
import time
from test_media_presentation import MediaPresentationTests

# Transport fixture only; the real MP4 is exercised separately in browser acceptance.
DATA=bytes([0,0,0,24])+b'ftypisom'+b'0'*124

class BrowserPreviewTests(MediaPresentationTests):
    def test_native_shared_preview_is_agent_scoped_and_reused(self):
        aid,agent,auth=self.photo()
        other=self.c.post('/api/media/agents/pair',headers=self.h,json={'name':'Other'}).json()
        wrong={'authorization':'Bearer '+other['token']}
        self.c.post('/api/media/agent/browser-previews/claim',headers=auth)
        base='/api/media/agent/shared-previews'
        body={'local_identifier':'fixture','revision':'r1'}
        self.assertEqual(self.c.post(base+'/open',json=body).status_code,401)
        self.assertEqual(self.c.post(base+'/open',headers=wrong,json=body).status_code,404)
        reply=self.c.post(base+'/open',headers=auth,json=body)
        self.assertEqual(reply.status_code,200,reply.text)
        key=reply.json()['session_id'];route=base+'/'+key
        self.addCleanup(self.n.browser_previews.remove,key)
        self.assertEqual(self.c.post(route+'/status',headers=wrong).status_code,404)
        self.assertEqual(self.c.get(route+'/video',headers=wrong).status_code,404)
        self.assertEqual(self.c.post('/api/media/agent/browser-previews/claim',headers=auth).json()['job']['session_id'],key)
        source=self.root/'fixture.mp4'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','color=c=blue:s=160x90:r=24:d=12',
                        '-c:v','libx264','-pix_fmt','yuv420p',str(source)],check=True,timeout=15)
        data=source.read_bytes()
        chunk='/api/media/agent/browser-previews/'+key+'/chunk'
        self.assertEqual(self.c.post(chunk,headers=auth,json={'offset':0,'data':base64.b64encode(data).decode(),'final':True}).status_code,200)
        for _ in range(200):
            state=self.c.post(route+'/status',headers=auth).json()
            if state['state'] in ('ready','unavailable'):break
            time.sleep(.05)
        self.assertEqual(state['state'],'ready',state)
        self.assertEqual(self.c.get(route+'/video',headers=auth).status_code,200)
        # A valid derivative needs no running Photos worker or original access.
        self.n.browser_previews.workers.clear()
        web=self.c.post('/api/media/browser-previews',headers=self.h,json={'asset_id':aid,'revision':'r1','profile':'standard'}).json()
        self.addCleanup(self.n.browser_previews.remove,web['session_id'])
        self.assertEqual(web['cache_state'],'server_cached')
        self.assertEqual(self.c.get('/api/media/browser-previews/'+web['session_id']+'/video',headers=self.h).status_code,200)
        self.assertEqual(self.c.post(route+'/close',headers=wrong).status_code,404)
        self.assertEqual(self.c.post(route+'/close',headers=auth).status_code,200)
        self.assertEqual(self.c.get(route+'/video',headers=auth).status_code,404)

    def test_browser_preview_access_range_and_close(self):
        aid,agent,auth=self.photo()
        endpoint='/api/media/browser-previews'
        body=dict(asset_id=aid,revision='r1',start=2,end=9)
        self.assertEqual(self.c.post(endpoint,json=body).status_code,401)
        self.assertEqual(self.c.post(endpoint,headers=self.h,json=body).status_code,409)
        self.assertIsNone(self.c.post('/api/media/agent/browser-previews/claim',headers=auth).json()['job'])
        opened=self.c.post(endpoint,headers=self.h,json=body)
        self.assertEqual(opened.status_code,200,opened.text)
        s=opened.json();key=s['session_id'];url=endpoint+'/'+key
        self.addCleanup(self.n.browser_previews.remove,key)
        self.assertEqual(s['state'],'queued')
        self.assertEqual(s['start'],2);self.assertEqual(s['end'],9)
        other=self.c.post('/api/media/agents/pair',headers=self.h,json={'name':'Other'}).json()
        wrong={'authorization':'Bearer '+other['token']}
        claim='/api/media/agent/browser-previews/claim'
        self.assertIsNone(self.c.post(claim,headers=wrong).json()['job'])
        job=self.c.post(claim,headers=auth).json()['job']
        self.assertEqual(job['session_id'],key);self.assertFalse(job['network_allowed'])
        route='/api/media/agent/browser-previews/'+key
        chunk=lambda offset,data,final:dict(offset=offset,data=base64.b64encode(data).decode(),final=final)
        self.assertEqual(self.c.post(route+'/chunk',headers=wrong,json=chunk(0,DATA,True)).status_code,404)
        self.assertEqual(self.c.post(route+'/chunk',headers=auth,json=chunk(1,DATA,True)).status_code,409)
        self.assertEqual(self.c.post(route+'/chunk',headers=auth,json=chunk(0,DATA[:32],False)).json()['offset'],32)
        self.assertEqual(self.c.get(url+'/video',headers=self.h).status_code,409)
        self.assertEqual(self.c.post(route+'/chunk',headers=auth,json=chunk(32,DATA[32:],True)).json()['state'],'ready')
        self.assertEqual(self.c.get(url+'/video').status_code,401)
        self.assertEqual(self.c.get(url+'/video',headers=self.h).content,DATA)
        response=self.c.get(url+'/video',headers={**self.h,'range':'bytes=2-9'})
        self.assertEqual(response.status_code,206);self.assertEqual(response.content,DATA[2:10])
        self.assertEqual(response.headers['content-range'],f'bytes 2-9/{len(DATA)}')
        self.assertEqual(response.headers['cache-control'],'private, no-store')
        self.assertEqual(self.c.get(url+'/video',headers={**self.h,'range':'bytes=-7'}).content,DATA[-7:])
        self.assertEqual(self.c.get(url+'/video',headers={**self.h,'range':'bytes=999999-'}).status_code,416)
        head=self.c.head(url+'/video',headers=self.h)
        self.assertEqual(head.headers['content-length'],str(len(DATA)));self.assertEqual(head.content,b'')
        self.assertEqual(self.c.delete(url,headers=self.h).status_code,200)
        self.assertEqual(self.c.get(url+'/video',headers=self.h).status_code,404)
        self.assertEqual(self.c.post(route+'/active',headers=auth).status_code,404)

    def test_browser_preview_revision_expiration_and_revocation(self):
        aid,agent,auth=self.photo()
        endpoint='/api/media/browser-previews'
        body=dict(asset_id=aid,revision='r1',start=0,end=12)
        self.assertIsNone(self.c.post('/api/media/agent/browser-previews/claim',headers=auth).json()['job'])
        self.assertEqual(self.c.post(endpoint,headers=self.h,json={**body,'revision':'stale'}).status_code,409)
        self.assertEqual(self.c.post(endpoint,headers=self.h,json={**body,'end':13}).status_code,422)
        key=self.c.post(endpoint,headers=self.h,json=body).json()['session_id']
        self.n.browser_previews.sessions[key].expiry=time.monotonic()-1
        self.assertEqual(self.c.get(endpoint+'/'+key,headers=self.h).status_code,410)
        key=self.c.post(endpoint,headers=self.h,json=body).json()['session_id']
        self.addCleanup(self.n.browser_previews.remove,key)
        self.c.delete('/api/media/agents/'+agent,headers=self.h)
        self.assertEqual(self.c.get(endpoint+'/'+key,headers=self.h).status_code,404)
        self.assertNotIn(key,self.n.browser_previews.sessions)

    def test_browser_preview_network_approval(self):
        aid,agent,auth=self.photo()
        base='/api/media/browser-previews'
        native='/api/media/agent/browser-previews'
        self.c.post(native+'/claim',headers=auth)
        body=dict(asset_id=aid,revision='r1',start=2,end=6)
        key=self.c.post(base,headers=self.h,json=body).json()['session_id']
        self.addCleanup(self.n.browser_previews.remove,key)
        self.assertEqual(self.c.post(base+'/'+key+'/allow-network',headers=self.h).status_code,409)
        self.assertFalse(self.c.post(native+'/claim',headers=auth).json()['job']['network_allowed'])
        self.assertEqual(self.c.post(native+'/'+key+'/network-required',headers=auth).json()['state'],'network_required')
        self.assertIsNone(self.c.post(native+'/claim',headers=auth).json()['job'])
        self.assertEqual(self.c.post(base+'/'+key+'/allow-network').status_code,401)
        self.assertEqual(self.c.post(base+'/'+key+'/allow-network',headers=auth).status_code,401)
        grant=self.c.post(base+'/'+key+'/allow-network',headers=self.h).json()
        self.assertTrue(grant['network_allowed'])
        self.assertFalse(grant['original_export'])
        self.assertEqual(self.c.post(base+'/'+key+'/allow-network',headers=self.h).status_code,409)
        job=self.c.post(native+'/claim',headers=auth).json()['job']
        self.assertTrue(job['network_allowed'])
        self.assertEqual((job['asset_id'],job['revision'],job['start'],job['end']),(aid,'r1',2,6))
        self.assertEqual(self.c.post(native+'/'+key+'/network-required',headers=auth).status_code,409)
        self.c.delete(base+'/'+key,headers=self.h)
        self.assertEqual(self.c.post(native+'/'+key+'/active',headers=auth).status_code,404)
        other=self.c.post(base,headers=self.h,json=body).json()
        self.addCleanup(self.n.browser_previews.remove,other['session_id'])
        self.assertFalse(other['network_allowed'])
