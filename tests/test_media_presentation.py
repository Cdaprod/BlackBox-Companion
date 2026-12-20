"""Provider-neutral gallery contract; no personal Photos or network access."""
import base64
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from bridge.assets import Runtime,install as install_assets
from bridge.inventory import Inventory
from bridge.native_agents import NativeAgents,install as install_native

class MediaPresentationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.env=patch.dict(os.environ,{'VECTOR_INDEX':'sqlite','MEDIA_SOURCE_ROOTS':json.dumps({'share':str(self.root)}),'MEDIA_THUMBNAIL_DISK_BUDGET_BYTES':'1000000'})
        self.env.start();self.addCleanup(self.env.stop)
        self.r=Runtime(Inventory(self.root/'catalog.sqlite3'))
        self.n=NativeAgents(self.r);self.r.native=self.n
        app=FastAPI()
        def owner(req):
            if req.headers.get('x-owner')!='yes':raise HTTPException(401)
        install_assets(app,self.r,owner);install_native(app,self.n,owner)
        self.c=TestClient(app);self.c.__enter__();self.addCleanup(self.c.__exit__,None,None,None)
        self.h={'x-owner':'yes'}
    def photo(self):
        p=self.c.post('/api/media/agents/pair',headers=self.h,json={'name':'Fixture'}).json()
        auth={'authorization':'Bearer '+p['token']}
        r=self.c.post('/api/media/agent/discover',headers=auth,json={'assets':[{'local_identifier':'fixture','revision':'r1','filename':'fixture.mov','duration':12,'width':1920,'height':1080}]})
        self.assertEqual(r.status_code,200,r.text)
        return r.json()['assets'][0]['asset_id'],p['agent_id'],auth
    def poster_url(self,aid,rev):
        return '/api/media/library/thumbnail/'+aid+'?revision='+rev
    def test_photo_binary_atlas_revision_and_revocation(self):
        aid,agent,auth=self.photo();url=self.poster_url(aid,'r1')
        self.assertEqual(self.c.get(url).status_code,401)
        self.assertEqual(self.c.get(url,headers=self.h).status_code,202)
        jobs=self.c.post('/api/media/agent/thumbnails/claim',headers=auth).json()['items']
        self.assertEqual(len(jobs),1)
        image=io.BytesIO();Image.new('RGB',(768,432),(200,50,40)).save(image,'JPEG')
        raw=image.getvalue()
        result=self.c.post('/api/media/agent/thumbnails/result',headers=auth,json={'items':[{'key':jobs[0]['key'],'asset_id':aid,'revision':'r1','jpeg':base64.b64encode(raw).decode()}]})
        self.assertEqual(result.status_code,200,result.text)
        response=self.c.get(url,headers=self.h)
        self.assertEqual(response.status_code,200);self.assertEqual(response.content,raw)
        self.assertEqual(response.headers["x-thumbnail-width"],"768")
        self.assertEqual(response.headers['cache-control'],'private, no-store')
        self.assertEqual(self.c.get(self.poster_url(aid,'wrong'),headers=self.h).status_code,409)
        body={'size':16,'items':[{'asset_id':aid,'revision':'r1'},{'asset_id':aid,'revision':'wrong'}]}
        atlas=self.c.post('/api/media/library/atlas',headers=self.h,json=body)
        self.assertEqual(atlas.status_code,200,atlas.text if atlas.status_code!=200 else '')
        self.assertEqual(atlas.headers['x-atlas-ready'],'10')
        with Image.open(io.BytesIO(atlas.content)) as im:self.assertEqual(im.size,(128,128))
        index=self.c.get('/api/media/library/index?limit=512',headers=self.h).json()
        self.assertEqual(index['total'],1);self.assertEqual(index['items'][0]['asset_id'],aid)
        self.assertNotIn('locator',index['items'][0]);self.assertNotIn('context',index['items'][0])
        self.assertEqual(self.c.get('/api/media/library/index?limit=10000',headers=self.h).status_code,422)
        with self.r.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM media_analysis').fetchone()[0],0)
        self.assertTrue(self.r.presentation.disk.read(agent,{'asset_id':aid,'revision':'r1'}))
        self.assertEqual(self.c.delete('/api/media/agents/'+agent,headers=self.h).status_code,200)
        self.assertEqual(self.c.get(url,headers=self.h).status_code,409)
        self.assertIsNone(self.r.presentation.disk.read(agent,{'asset_id':aid,'revision':'r1'}))
        self.assertEqual(self.c.get('/api/media/library/index',headers=self.h).json()['total'],0)
    def test_legacy_low_resolution_poster_is_not_persisted_as_retina(self):
        aid,agent,auth=self.photo()
        url=self.poster_url(aid,'r1')
        self.assertEqual(self.c.get(url,headers=self.h).status_code,202)
        job=self.c.post('/api/media/agent/thumbnails/claim',headers=auth).json()['items'][0]
        image=io.BytesIO();Image.new('RGB',(64,32),(20,80,110)).save(image,'JPEG')
        reply=self.c.post('/api/media/agent/thumbnails/result',headers=auth,json={'items':[{'key':job['key'],'asset_id':aid,'revision':'r1','jpeg':base64.b64encode(image.getvalue()).decode()}]})
        self.assertEqual(reply.status_code,200)
        result=self.c.get('/api/assets/'+aid+'/thumbnail?revision=r1',headers=self.h).json()
        self.assertEqual(result['quality'],'limited')
        self.assertEqual((result['width'],result['height']),(64,32))
        response=self.c.get(url,headers=self.h)
        self.assertEqual(response.headers['x-thumbnail-width'],'64')
        self.assertIsNone(self.r.presentation.disk.read(agent,{'asset_id':aid,'revision':'r1'}))
        atlas=self.c.post('/api/media/library/atlas',headers=self.h,json={'size':128,'items':[{'asset_id':aid,'revision':'r1'}]})
        self.assertEqual(atlas.status_code,200)
        with Image.open(io.BytesIO(atlas.content)) as im:self.assertEqual(im.size,(1024,1024))

    def test_mounted_filesystem_provider(self):
        source=self.root/'fixture.mp4'
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','color=c=blue:s=64x48:d=1','-c:v','mpeg4',str(source)],check=True,timeout=12)
        asset=self.r.register('share','fixture.mp4')
        url=self.poster_url(asset['asset_id'],asset['revision'])
        self.assertEqual(self.c.get(url,headers=self.h).status_code,202)
        for _ in range(30):
            response=self.c.get(url,headers=self.h)
            if response.status_code==200:break
            time.sleep(.1)
        self.assertEqual(response.status_code,200)
        with Image.open(io.BytesIO(response.content)) as im:self.assertLessEqual(max(im.size),320)
        self.assertEqual(self.r.presentation.open(asset['asset_id'])[1].resolve(),source.resolve())
        self.assertEqual(self.c.get('/api/media/library/index',headers=self.h).json()['total'],1)
        with self.r.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM media_analysis').fetchone()[0],0)
    def test_atlas_bounds_and_script(self):
        self.assertEqual(self.c.post('/api/media/library/atlas',headers=self.h,json={'size':32,'items':[{'asset_id':'a','revision':'r'}]*65}).status_code,422)
        response=self.c.get('/api/media/library/grid.js')
        self.assertEqual(response.status_code,200)
        self.assertIn('MAX_REQUESTS=4',response.text)
        self.assertNotIn('BRIDGE_TOKEN',response.text)
