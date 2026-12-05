"""Measured preview-frame evidence and provisional source interval suggestions."""
import base64,hashlib,io,json,time,uuid
from PIL import Image,ImageFilter,ImageStat
from fastapi import Request,HTTPException

VERSION='preview-frame-signals-v1'

def measure_frames(frames):
    evidence=[];previous=None
    for frame in frames:
        raw=base64.b64decode(frame.jpeg,validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            if max(image.size)>768:raise ValueError('Unbounded frame')
            gray=image.convert('L');gray.thumbnail((256,256))
            if min(gray.size)<3:raise ValueError('Frame too small for quality evidence')
            histogram=gray.histogram();pixels=sum(histogram)
            edges=gray.filter(ImageFilter.FIND_EDGES).crop((1,1,gray.width-1,gray.height-1))
            edge_variance=ImageStat.Stat(edges).var[0]
            bins=[sum(histogram[i:i+8])/pixels for i in range(0,256,8)]
            change=sum(abs(a-b) for a,b in zip(previous,bins))/2 if previous is not None else None
            evidence.append({'actual_seconds':frame.actual_seconds,'requested_seconds':frame.requested_seconds,'jpeg_sha256':hashlib.sha256(raw).hexdigest(),'delivered_width':image.width,'delivered_height':image.height,'measurement_width':gray.width,'measurement_height':gray.height,'edge_variance':edge_variance,'dark_clipping_fraction':sum(histogram[:5])/pixels,'bright_clipping_fraction':sum(histogram[251:])/pixels,'histogram_change':change})
            previous=bins
    return evidence

def proposed_interval(evidence,duration):
    # Provisional preview policy, deliberately separate from destination acceptance.
    groups=[];group=[]
    for point in evidence:
        usable=point['edge_variance']>=12 and point['dark_clipping_fraction']<.3 and point['bright_clipping_fraction']<.3
        if not usable or ((point['histogram_change'] is not None and point['histogram_change']>.4) or (group and point['actual_seconds']-group[-1]['actual_seconds']>10)):
            if group:groups.append(group)
            group=[]
        if usable:group.append(point)
    if group:groups.append(group)
    groups=[g for g in groups if g[-1]['actual_seconds']-g[0]['actual_seconds']>=5]
    if not groups:return None
    best=max(groups,key=lambda g:(g[-1]['actual_seconds']-g[0]['actual_seconds'],sum(p['edge_variance'] for p in g)/len(g)))
    return max(0,best[0]['actual_seconds']),min(duration,best[-1]['actual_seconds'])

class Quality:
    def __init__(self,runtime):
        self.r=runtime
        with self.r.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS quality_reports(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS source_previews(id TEXT PRIMARY KEY,agent_id TEXT,asset_id TEXT,revision TEXT,payload TEXT,state TEXT,updated REAL);
CREATE TABLE IF NOT EXISTS interval_suggestions(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,clip_id TEXT,payload TEXT);''')
    def persist(self,db,key,p,evidence):
        report={'version':VERSION,'asset_id':p['asset_id'],'revision':p['revision'],'representation':'fast','sampling':p['sampling'],'evidence':evidence,'policy':{'edge_variance_min':12,'clipping_fraction_max':.3,'histogram_change_boundary_cue':.4,'minimum_suggested_span_seconds':5},'assessment':'provisional_preview','unknown':['continuous_shot_integrity','subject_focus','camera_stability','intentional_motion','noise','compression_artifacts','original_stream_quality','rights_clearance'],'limitations':['Sparse samples cannot establish quality between timestamps.','Histogram change is a boundary cue, not a verified scene cut.','Edge variance is a sharpness proxy, not subject-focus validation.','Thresholds are provisional curation preferences, not BlackBox requirements.']}
        db.execute('INSERT OR REPLACE INTO quality_reports VALUES(?,?,?,?)',(key,p['asset_id'],p['revision'],json.dumps(report)))
        interval=proposed_interval(evidence,p['duration'])
        if interval:
            clip={'asset_id':p['asset_id'],'revision':p['revision'],'start':interval[0],'end':interval[1],'name':'Suggested interval · preview review required'}
            clip_id=hashlib.sha256(json.dumps(clip,sort_keys=True).encode()).hexdigest()
            suggestion_id=hashlib.sha256((key+':'+VERSION).encode()).hexdigest()
            db.execute('INSERT OR IGNORE INTO virtual_clips VALUES(?,?)',(clip_id,json.dumps(clip)))
            suggestion={**clip,'clip_id':clip_id,'quality_report_id':key,'state':'review_required','continuity':'unknown','technical_validation':'original_required','rights_clearance':'unknown','submission_ready':False,'media_written':False,'evidence_timestamps':[point['actual_seconds'] for point in evidence]}
            db.execute('INSERT OR REPLACE INTO interval_suggestions VALUES(?,?,?,?,?)',(suggestion_id,p['asset_id'],p['revision'],clip_id,json.dumps(suggestion)))
            report['suggestion_id']=suggestion_id
        return report
    def complete(self,key,p,body):
        began=time.perf_counter();evidence=measure_frames(body.frames)
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            valid=db.execute('SELECT 1 FROM media_analysis m JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision JOIN native_jobs j ON j.key=m.key JOIN media_agents agent ON agent.id=j.agent_id AND agent.revoked=0 WHERE m.key=? AND m.state="running"',(key,)).fetchone()
            if not valid:raise ValueError('Quality job no longer authorized')
            report=self.persist(db,key,p,evidence)
            report.update(purpose='quality',qwen_invoked=False,metrics={'quality_ms':(time.perf_counter()-began)*1000,'persistent_media_bytes':0})
            db.execute('UPDATE media_analysis SET state="completed",result=?,error=NULL,updated=? WHERE key=?',(json.dumps(report),time.time(),key))
        return report
    def preview(self,clip_id):
        with self.r.db() as db:row=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(clip_id,)).fetchone()
        if not row:raise ValueError('Selection not found')
        clip=json.loads(row[0]);asset=self.r.get(clip['asset_id'])
        if asset['revision']!=clip['revision']:raise ValueError('Selection source changed')
        with self.r.db() as db:
            agent=db.execute('SELECT n.agent_id,n.local_id FROM native_assets n JOIN media_agents a ON a.id=n.agent_id WHERE n.asset_id=? AND a.revoked=0 AND a.last_seen>? ORDER BY a.last_seen DESC LIMIT 1',(clip['asset_id'],time.time()-45)).fetchone()
            if not agent:raise ValueError('Authorized native agent is offline')
            key=uuid.uuid4().hex;payload={**clip,'local_identifier':agent[1],'purpose':'preview','key':key}
            db.execute('UPDATE source_previews SET state="superseded" WHERE agent_id=? AND state IN ("queued","claimed")',(agent[0],))
            db.execute('INSERT INTO source_previews VALUES(?,?,?,?,?,?,?)',(key,agent[0],clip['asset_id'],clip['revision'],json.dumps(payload),'queued',time.time()))
        return {'preview_id':key,'state':'queued','surface':'native_apple_agent','browser_streaming':False,'start_seconds':clip['start'],'end_seconds':clip['end']}
    def claim_preview(self,agent):
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT id,payload FROM source_previews WHERE agent_id=? AND state="queued" AND updated>? ORDER BY updated DESC LIMIT 1',(agent,time.time()-60)).fetchone()
            if not row:return None
            db.execute('UPDATE source_previews SET state="claimed",updated=? WHERE id=?',(time.time(),row[0]))
            return json.loads(row[1])
    def finish_preview(self,agent,key,ready):
        with self.r.db() as db:
            row=db.execute('SELECT 1 FROM source_previews p JOIN media_assets a ON a.id=p.asset_id AND a.revision=p.revision WHERE p.id=? AND p.agent_id=? AND p.state="claimed" AND p.updated>?',(key,agent,time.time()-60)).fetchone()
            if not row:raise ValueError('Preview no longer authorized or source changed')
            state='ready' if ready else 'error'
            db.execute('UPDATE source_previews SET state=?,updated=? WHERE id=?',(state,time.time(),key))
        return {'state':state}
    def suggestions(self):
        with self.r.db() as db:
            rows=db.execute('SELECT s.id,s.payload,a.revision,a.filename FROM interval_suggestions s JOIN media_assets a ON a.id=s.asset_id ORDER BY s.rowid DESC LIMIT 100').fetchall()
        return {'suggestions':[{'suggestion_id':row[0],'filename':row[3],**json.loads(row[1]),'stale':json.loads(row[1])['revision']!=row[2]} for row in rows]}

def install(app,quality,require_auth):
    @app.post('/api/assets/{asset_id}/assess-intervals')
    async def assess(req:Request,asset_id:str,start:float=0,end:float|None=None):
        require_auth(req)
        try:return await quality.r.native.analyze(asset_id,purpose='quality',quality_start=start,quality_end=end)
        except (ValueError,OSError):raise HTTPException(422,'Source unavailable for interval assessment')
    @app.post('/api/media/clips/{clip_id}/preview')
    def preview(req:Request,clip_id:str):
        require_auth(req)
        try:return quality.preview(clip_id)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/previews/{key}')
    def preview_state(req:Request,key:str):
        require_auth(req)
        with quality.r.db() as db:row=db.execute('SELECT state,updated FROM source_previews WHERE id=?',(key,)).fetchone()
        if not row:raise HTTPException(404,'Preview not found')
        return {'state':row[0] if time.time()-row[1]<60 else 'expired','surface':'native_apple_agent'}
    @app.get('/api/media/interval-suggestions')
    def suggestions(req:Request):require_auth(req);return quality.suggestions()
