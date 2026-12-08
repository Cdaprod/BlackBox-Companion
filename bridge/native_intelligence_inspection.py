"""Bounded, current-revision inspection of one agent's own completed visual jobs.
No inference, writes, cross-agent evidence, global metrics or original media."""
from array import array
import hashlib
import json
import math

MAX_RECORDS = 24

def selected_evidence(db, agent, local_identifier, revision):
    source = db.execute("""SELECT a.id,n.payload FROM native_assets n
        JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        JOIN media_assets a ON a.id=n.asset_id AND a.source='apple_photos'
        WHERE n.agent_id=? AND n.local_id=? AND a.revision=?
        AND json_extract(n.payload,'$.revision')=? LIMIT 1""",
        (agent,local_identifier,revision,revision)).fetchone()
    if source is None:
        return None
    # Restrict to direct visual records from completed jobs owned by this agent.
    rows = db.execute("""SELECT r.id,r.space,r.vector,r.payload
        FROM retrieval_records r
        JOIN media_analysis m ON m.key=substr(r.id,1,instr(r.id,':')-1)
            AND m.asset_id=r.asset_id AND m.revision=r.revision AND m.state='completed'
        JOIN native_jobs j ON j.key=m.key AND j.agent_id=?
        LEFT JOIN context_nodes c ON c.node_id=r.id
        WHERE r.asset_id=? AND r.revision=? AND r.provider='apple_photos'
        AND r.level='L3' AND r.id LIKE j.key||':visual:%'
        AND json_extract(j.payload,'$.local_identifier')=?
        AND r.vector IS NOT NULL AND length(r.vector) BETWEEN 4 AND 16384
        AND coalesce(c.active,1)=1 ORDER BY r.id LIMIT ?""",
        (agent,source[0],revision,local_identifier,MAX_RECORDS)).fetchall()
    result = {'schemaVersion':1,'localIdentifier':local_identifier,'revision':revision,
              'embedding':None,'temporal':None}
    try:
        duration=json.loads(source[1]).get('duration')
    except (ValueError,TypeError,AttributeError):
        duration=None
    duration=duration if type(duration) in (int,float) and math.isfinite(duration) and duration>0 else None
    observations=[]
    for identity,space_raw,blob,payload_raw in rows:
        try:
            space=json.loads(space_raw); payload=json.loads(payload_raw)
            if not isinstance(space,dict) or not isinstance(payload,dict):continue
            dim=space.get('dimensions'); model=space.get('model'); version=space.get('revision') or space.get('digest')
            if type(dim) is not int or not 1<=dim<=4096 or len(blob)!=4*dim:continue
            if not isinstance(model,str) or not model or not isinstance(version,str) or not version:continue
            values=array('f');values.frombytes(blob)
            if len(values)!=dim or not all(math.isfinite(v) for v in values):continue
            if payload.get('coverage')!='sampled_frames' or payload.get('epistemic_state')!='observed':continue
            if result['embedding'] is None:
                signature=hashlib.sha256(json.dumps(space,sort_keys=True,separators=(',',':')).encode()).hexdigest()
                result['embedding']={'recordID':identity,'assetRevision':revision,'space':{
                    'model':model,'revision':version,'signature':signature,'dimensions':dim},
                    'coordinates':list(values)}
            stamp=payload.get('start_seconds')
            if duration is not None and type(stamp) in (int,float) and math.isfinite(stamp) and 0<=stamp<=duration:
                observations.append({'id':identity,'revision':revision,'start':stamp,'end':stamp,
                                     'kind':'sampledFrame','label':'Persisted direct visual evidence'})
        except (ValueError,TypeError,OverflowError):
            continue
    if duration is not None and observations:
        result['temporal']={'revision':revision,'duration':duration,'observations':observations}
    return result
