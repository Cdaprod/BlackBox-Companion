"""Measured preview-frame evidence and provisional source interval suggestions."""
import base64,hashlib,io,json,time,uuid,math,re
from PIL import Image,ImageFilter,ImageStat,ImageChops
from fastapi import Request,HTTPException

VERSION='preview-frame-signals-v2'

def motion_cue(previous,current,seconds):
    # A bounded translation cue, not optical-flow tracking or a camera-shake verdict.
    if seconds<=0 or seconds>.6:return {'state':'unknown','reason':'sample_gap','gap_seconds':seconds}
    a=previous.resize((64,48));b=current.resize((64,48))
    if ImageStat.Stat(a).stddev[0]<5:return {'state':'unknown','reason':'insufficient_texture','gap_seconds':seconds}
    scores=[]
    for dy in range(-3,4):
        for dx in range(-3,4):
            delta=ImageChops.difference(a.crop((4,4,60,44)),b.crop((4+dx,4+dy,60+dx,44+dy)))
            scores.append((ImageStat.Stat(delta).mean[0]/255,dx*dx+dy*dy,dx,dy))
    error,_,dx,dy=min(scores)
    return {'state':'measured_proxy','gap_seconds':seconds,'translation_x_fraction':dx/64,'translation_y_fraction':dy/48,'residual_luma':error,'search_boundary':abs(dx)==3 or abs(dy)==3,'camera_stability':'unknown','intentional_motion':'unknown'}

def measure_frames(frames):
    evidence=[];previous=None;previous_image=None;previous_time=None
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
            evidence.append({'actual_seconds':frame.actual_seconds,'requested_seconds':frame.requested_seconds,'jpeg_sha256':hashlib.sha256(raw).hexdigest(),'delivered_width':image.width,'delivered_height':image.height,'measurement_width':gray.width,'measurement_height':gray.height,'edge_variance':edge_variance,'dark_clipping_fraction':sum(histogram[:5])/pixels,'bright_clipping_fraction':sum(histogram[251:])/pixels,'histogram_change':change,'histogram_bins':bins,'mean_luma':ImageStat.Stat(gray).mean[0]/255,'motion':motion_cue(previous_image,gray,frame.actual_seconds-previous_time) if previous_time is not None else None})
            previous=bins;previous_image=gray.copy();previous_time=frame.actual_seconds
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

def rank_review_candidates(items,matched_assets=None):
    ranked=[]
    for item in items:
        if item['stale']:continue
        context=item.get('context',{});concepts=context.get('concept_candidates',[])
        if not context.get('description') and not concepts:continue
        if matched_assets is not None and item['asset_id'] not in matched_assets:continue
        score=(3 if context.get('description') else 0)+min(len(concepts),3)*.3+min(item.get('sample_count',3),21)/21
        if matched_assets is not None:score+=10/(1+matched_assets[item['asset_id']])
        item={**item,'review_rank':round(score,4),'recommendation_basis':['Asset-level semantic context; not a verified interval caption','Temporal preview evidence; quality between samples unverified']+(['Matches current search'] if matched_assets is not None else ['Content-diverse review feed']),'context_scope':'sampled asset context'}
        ranked.append(item)
    selected=[];assets=set();topics={}
    for item in sorted(ranked,key=lambda x:(-x['review_rank'],x['asset_id'],x['start'])):
        topic=next(iter(item['context'].get('concept_candidates',[])),'described footage')
        if item['asset_id'] in assets or (matched_assets is None and topics.get(topic,0)>=3):continue
        item['review_topic']=topic
        selected.append(item);assets.add(item['asset_id']);topics[topic]=topics.get(topic,0)+1
        if len(selected)==12:break
    return selected

class Quality:
    def __init__(self,runtime):
        self.r=runtime;self.version=VERSION
        with self.r.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS quality_reports(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,payload TEXT);
CREATE TABLE IF NOT EXISTS quality_refinements(id TEXT PRIMARY KEY,asset_id TEXT,revision TEXT,state TEXT,payload TEXT,updated REAL);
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
            db.execute('UPDATE quality_reports SET payload=? WHERE id=?',(json.dumps(report),key))
        return report
    def complete(self,key,p,body):
        began=time.perf_counter();evidence=measure_frames(body.frames)
        with self.r.db() as db:
            db.execute('BEGIN IMMEDIATE')
            valid=db.execute('SELECT 1 FROM media_analysis m JOIN media_assets a ON a.id=m.asset_id AND a.revision=m.revision JOIN native_jobs j ON j.key=m.key JOIN media_agents agent ON agent.id=j.agent_id AND agent.revoked=0 WHERE m.key=? AND m.state="running"',(key,)).fetchone()
            if not valid:raise ValueError('Quality job no longer authorized')
            if p['sampling'].get('motion_probe')=='v1':
                pairs=[x['motion'] for x in evidence if (x.get('motion') or {}).get('state')=='measured_proxy']
                report={'asset_id':p['asset_id'],'revision':p['revision'],'sampling':p['sampling'],'evidence':evidence,
                    'assessment':'sampled_motion_proxy','measured_pairs':len(pairs),
                    'limitations':['Three local samples only; no continuous motion, scene or action claim.']}
                db.execute('INSERT OR REPLACE INTO quality_reports VALUES(?,?,?,?)',(key,p['asset_id'],p['revision'],json.dumps(report)))
            else:report=self.persist(db,key,p,evidence)
            report.update(purpose='quality',qwen_invoked=False,metrics={'quality_ms':(time.perf_counter()-began)*1000,'persistent_media_bytes':0})
            db.execute('UPDATE media_analysis SET state="completed",result=?,error=NULL,updated=? WHERE key=?',(json.dumps(report),time.time(),key))
        if not p['sampling'].get('motion_probe'):self.r.native.perception.previews.put(p['asset_id'],p['revision'],body.frames)
        return report
    def refine(self,clip_id):
        with self.r.db() as db:row=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(clip_id,)).fetchone()
        if not row:raise ValueError('Selection not found')
        clip=json.loads(row[0]);asset=self.r.get(clip['asset_id'])
        if asset['revision']!=clip['revision']:raise ValueError('Selection source changed')
        span=clip['end']-clip['start']
        if span<=0 or span>20:raise ValueError('Select at most 20 seconds for dense inspection')
        count=math.ceil(span);width=span/count
        payload={'clip_id':clip_id,'start':clip['start'],'end':clip['end'],'windows':[[clip['start']+i*width,clip['start']+(i+1)*width] for i in range(count)],'jobs':[],'next_window':0,'attempts':0,'next_attempt':0,'version':VERSION,'review_required':True}
        key=hashlib.sha256((clip_id+':dense:'+VERSION).encode()).hexdigest()
        with self.r.db() as db:
            db.execute('''UPDATE quality_refinements SET state="queued",payload=json_set(payload,'$.attempts',0,'$.next_attempt',0),updated=? WHERE id=? AND state IN ("failed","stopped")''',(time.time(),key))
            db.execute('INSERT OR IGNORE INTO quality_refinements VALUES(?,?,?,?,?,?)',(key,clip['asset_id'],clip['revision'],'queued',json.dumps(payload),time.time()))
        return self.refinement(key)
    def refinement(self,key):
        with self.r.db() as db:row=db.execute('SELECT asset_id,revision,state,payload FROM quality_refinements WHERE id=?',(key,)).fetchone()
        if not row:raise ValueError('Inspection not found')
        return {'id':key,'asset_id':row[0],'revision':row[1],'state':row[2],**json.loads(row[3])}
    async def advance(self):
        # Called by the existing scheduler: at most one three-frame unit per admission.
        with self.r.db() as db:
            db.execute('UPDATE quality_refinements SET state="stale" WHERE NOT EXISTS(SELECT 1 FROM media_assets a WHERE a.id=quality_refinements.asset_id AND a.revision=quality_refinements.revision)')
            row=db.execute('SELECT id,asset_id,revision,payload FROM quality_refinements WHERE state IN ("queued","processing","retry_pending") AND updated<? ORDER BY updated LIMIT 1',(time.time()-4,)).fetchone()
        if not row:return False
        key,asset,revision,raw=row;p=json.loads(raw)
        if p.get('next_attempt',0)>time.time():return False
        if p.get('active_job'):
            job=self.r.job(p['active_job'])
            if job['state'] not in ('completed','error','cancelled'):return False
            if job['state']=='completed':
                p['jobs'].append(p.pop('active_job'));p['next_window']+=1;p['attempts']=0
            elif job['state']=='cancelled':
                p.pop('active_job')
                self.save_refinement(key,'stopped',p);return True
            else:
                p.pop('active_job');p['attempts']+=1;p['next_attempt']=time.time()+60
                p['error']='Source sampling failed; retry the inspection after checking the native agent'
                self.save_refinement(key,'failed' if p['attempts']>=3 else 'retry_pending',p);return True
        if p['next_window']==len(p['windows']):
            with self.r.db() as db:
                if not db.execute('SELECT 1 FROM media_assets WHERE id=? AND revision=?',(asset,revision)).fetchone():
                    db.execute('UPDATE quality_refinements SET state="stale" WHERE id=?',(key,));return True
                reports=[json.loads(db.execute('SELECT payload FROM quality_reports WHERE id=?',(job,)).fetchone()[0]) for job in p['jobs']]
                points=sorted({point['actual_seconds']:point for report in reports for point in report['evidence'] if p['start']<=point['actual_seconds']<=p['end']}.values(),key=lambda point:point['actual_seconds'])
                if not points:
                    p['error']='No sampled frames fell inside the pinned interval';self.save_refinement(key,'failed',p);return True
                for a,b in zip(points,points[1:]):
                    if a.get('histogram_bins') and b.get('histogram_bins'):b['histogram_change']=sum(abs(x-y) for x,y in zip(a['histogram_bins'],b['histogram_bins']))/2
                p['summary']={'samples':len(points),'max_sample_gap_seconds':max((b['actual_seconds']-a['actual_seconds'] for a,b in zip(points,points[1:])),default=None),'sharpness_min':min(x['edge_variance'] for x in points),'sharpness_max':max(x['edge_variance'] for x in points),'luma_range':max(x['mean_luma'] for x in points)-min(x['mean_luma'] for x in points),'motion_pairs':sum((x.get('motion') or {}).get('state')=='measured_proxy' for x in points),'continuity':'unverified_between_samples','camera_stability':'unknown','original_quality_validated':False,'rights_clearance':'unknown'}
                report=self.persist(db,key,{'asset_id':asset,'revision':revision,'duration':p['end'],'sampling':{'policy':'selective_one_second_windows','parent_clip_id':p['clip_id'],'window_start':p['start'],'window_end':p['end']}},points)
                p['quality_report_id']=key;p['refined_suggestion_id']=report.get('suggestion_id')
            self.save_refinement(key,'completed',p);return True
        try:
            start,end=p['windows'][p['next_window']]
            job=await self.r.native.analyze(asset,purpose='quality',quality_start=start,quality_end=end)
            p['active_job']=job['key'];p.pop('error',None)
            self.save_refinement(key,'processing',p)
        except (ValueError,OSError):
            p['attempts']+=1;p['next_attempt']=time.time()+60;p['error']='Source unavailable for bounded quality sampling'
            self.save_refinement(key,'failed' if p['attempts']>=3 else 'retry_pending',p)
        return True
    def save_refinement(self,key,state,payload):
        with self.r.db() as db:db.execute('UPDATE quality_refinements SET state=?,payload=?,updated=? WHERE id=?',(state,json.dumps(payload),time.time(),key))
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
    def suggestions(self,curated=False,query=''):
        with self.r.db() as db:
            rows=db.execute("""SELECT s.id,s.payload,a.revision,a.filename,coalesce(json_array_length(q.payload,'$.evidence'),0) FROM interval_suggestions s JOIN media_assets a ON a.id=s.asset_id LEFT JOIN quality_reports q ON q.id=json_extract(s.payload,'$.quality_report_id') ORDER BY s.asset_id,s.id LIMIT 1000""").fetchall()
        items=[{'suggestion_id':row[0],'filename':row[3],'sample_count':row[4],**json.loads(row[1]),'stale':json.loads(row[1])['revision']!=row[2]} for row in rows]
        ids=list({x['asset_id'] for x in items})
        contexts={}
        if ids:
            with self.r.db() as db:
                records=db.execute('SELECT r.asset_id,r.payload FROM retrieval_records r JOIN media_assets a ON a.id=r.asset_id AND a.revision=r.revision LEFT JOIN context_nodes c ON c.node_id=r.id WHERE coalesce(c.active,1)=1 AND r.asset_id IN ('+','.join('?' for _ in ids)+') AND (r.level="L0" OR r.id LIKE "concepts:%") ORDER BY r.rowid DESC LIMIT 4000',ids).fetchall()
            for asset,payload in records:
                value=json.loads(payload);context=contexts.setdefault(asset,{'description':None,'concept_candidates':[]})
                if value.get('level')=='L0' and value.get('coverage')!='metadata_only' and not context['description']:context['description']=value.get('value')
                for candidate in value.get('candidates',[])[:3]:
                    if candidate['label'] not in context['concept_candidates']:context['concept_candidates'].append(candidate['label'])
        for item in items:item['context']=contexts.get(item['asset_id'],{'description':None,'concept_candidates':[]})
        if curated:
            matches=None
            if query:
                named=[item for item in items if query.casefold() in item['filename'].casefold()]
                if named:
                    matches={item['asset_id']:0 for item in named}
                else:
                    response=self.r.native.search(query)
                    matches={}
                    for i,m in enumerate(response['matches']):matches.setdefault(m['asset_id'],i)
                    # Dense top-K always has neighbors. Require actual context support
                    # before turning a neighbor into a query-focused review suggestion.
                    stop={'the','and','with','that','this','show','find','video','videos','footage','clip','clips','some','where','what','about','from','have','are','for','was'}
                    terms={t.rstrip('s') for t in re.findall(r'[a-z0-9]+',query.lower()) if len(t)>2 and t not in stop}
                    supported=[]
                    for item in items:
                        context=item['context'];text=(context.get('description') or '')+' '+' '.join(context.get('concept_candidates',[]))
                        words={t.rstrip('s') for t in re.findall(r'[a-z0-9]+',text.lower())}
                        if terms & words:supported.append(item)
                    items=supported
            items=rank_review_candidates(items,matches)
            # Only hydrate the bounded display page; never use historical text for ranking.
            if hasattr(self.r,'native'):
                for item in items:
                    try:
                        enriched=self.r.native.perception.enrich_cards([self.r.get(item['asset_id'])])[0]
                        if enriched['revision']==item['revision']:item['context']=enriched['context']
                    except ValueError:continue
        return {'suggestions':items,'selection_mode':'content_review' if curated else 'technical_intervals','query':query}

def install(app,quality,require_auth):
    @app.post('/api/assets/{asset_id}/assess-intervals')
    async def assess(req:Request,asset_id:str,start:float=0,end:float|None=None):
        require_auth(req)
        try:return await quality.r.native.analyze(asset_id,purpose='quality',quality_start=start,quality_end=end)
        except (ValueError,OSError):raise HTTPException(422,'Source unavailable for interval assessment')
    @app.get('/api/media/clips/{clip_id}/storyboard')
    def storyboard(req:Request,clip_id:str):
        require_auth(req)
        try:
            with quality.r.db() as db:row=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(clip_id,)).fetchone()
            if not row:raise ValueError('Selection unavailable')
            clip=json.loads(row[0]);asset=quality.r.get(clip['asset_id'])
            if asset['revision']!=clip['revision']:raise ValueError('Source changed')
            with quality.r.db() as db:
                if not db.execute('SELECT 1 FROM native_assets n JOIN media_agents a ON a.id=n.agent_id AND a.revoked=0 WHERE n.asset_id=?',(clip['asset_id'],)).fetchone():raise ValueError('Source authorization unavailable')
            frames=quality.r.native.perception.previews.get(clip['asset_id'],clip['revision'],clip['start'],clip['end'])
            from fastapi.responses import JSONResponse
            return JSONResponse({'frames':[{'seconds':f['seconds'],'jpeg':base64.b64encode(f['jpeg']).decode()} for f in frames],'kind':'sampled_storyboard','continuous_video':False},headers={'Cache-Control':'no-store'})
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/clips/{clip_id}/storyboard')
    async def acquire_storyboard(req:Request,clip_id:str):
        require_auth(req)
        with quality.r.db() as db:row=db.execute('SELECT payload FROM virtual_clips WHERE id=?',(clip_id,)).fetchone()
        if not row:raise HTTPException(404,'Selection unavailable')
        clip=json.loads(row[0])
        if quality.r.get(clip['asset_id'])['revision']!=clip['revision']:raise HTTPException(409,'Source changed')
        if quality.r.native.prepared.managed(clip['asset_id'],clip['revision']):raise HTTPException(409,'Storyboard is managed by background preparation')
        try:return await quality.r.native.analyze(clip['asset_id'],purpose='quality',quality_start=clip['start'],quality_end=clip['end'],preview_refresh=True,browser_only=True)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.post('/api/media/clips/{clip_id}/refine')
    def refine(req:Request,clip_id:str):
        require_auth(req)
        try:return quality.refine(clip_id)
        except ValueError as error:raise HTTPException(409,str(error))
    @app.get('/api/media/quality-refinements/{key}')
    def refinement(req:Request,key:str):
        require_auth(req)
        try:return quality.refinement(key)
        except ValueError as error:raise HTTPException(404,str(error))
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
    def suggestions(req:Request,query:str=''):
        require_auth(req)
        return quality.suggestions(curated=True,query=query[:500])
