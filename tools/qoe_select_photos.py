"""Select at most 12 locally observed owner assets for an offline benchmark."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

# The signed probe independently checks locality and revision. No media is read
# by this read-only inventory query. Labels are unverified metadata hints.
QUERY = """
import json,os,sqlite3
db=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True)
db.row_factory=sqlite3.Row
base='''SELECT DISTINCT a.id,n.local_id,a.revision,n.payload
FROM media_assets a JOIN native_assets n ON n.asset_id=a.id
JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
JOIN source_local_observations o ON o.asset_id=a.id AND o.agent_id=n.agent_id AND o.revision=a.revision
LEFT JOIN asset_scopes z ON z.asset_id=a.id
WHERE a.source='apple_photos' AND json_extract(n.payload,'$.revision')=a.revision
AND (z.visibility IS NULL OR z.visibility IN ('personal','commercial_candidate'))
AND cast(json_extract(n.payload,'$.duration') as real) BETWEEN 3 AND 90'''
terms={'cnc':['cnc','machining'],'electronics':['electronics','circuit'],
       'screen':['screen'],'motion':['handheld','running'],'low_light':['night','low light'],
       'nature':['forest','tree','landscape'],'speech':['speech','speaking','talking'],
       'portrait':[],'landscape':[],'workshop':['workshop','tools'],'text':['text','writing'],
       'hdr':['hdr']}
used=set();out=[]
for key,words in terms.items():
    conditions=[];args=[]
    if key=='portrait':conditions=["json_extract(n.payload,'$.height')>json_extract(n.payload,'$.width')"]
    elif key=='landscape':conditions=["json_extract(n.payload,'$.width')>json_extract(n.payload,'$.height')"]
    else:
        for word in words:
            conditions.append("EXISTS (SELECT 1 FROM semantic_observations s WHERE s.asset_id=a.id AND json_extract(s.payload,'$.content_revision')=a.revision AND lower(cast(json_extract(s.payload,'$.value') as text)) LIKE ?)")
            args.append('%'+word+'%')
        if key=='screen':
            conditions.append("json_extract(n.payload,'$.capture_kind')='screen_recording'")
    rows=db.execute(base+' AND ('+' OR '.join(conditions)+') ORDER BY a.id LIMIT 100',args)
    count=0
    for r in rows:
        if r['id'] in used:continue
        used.add(r['id'])
        out.append(dict(key=key+':'+str(count),local_id=r['local_id'],revision=r['revision']))
        count+=1
        if count>=__PER_CATEGORY__:break
print(json.dumps(out))
"""


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--container',required=True)
    p.add_argument('--output',type=Path,required=True,help='New file in a private directory')
    p.add_argument('--per-category',type=int,choices=range(1,6),default=1)
    a=p.parse_args()
    parent=a.output.parent
    if not parent.is_dir() or parent.stat().st_mode & 0o077:
        raise SystemExit('Output directory must be private')
    docker=shutil.which('docker') or '/Applications/Docker.app/Contents/Resources/bin/docker'
    data=subprocess.check_output([docker,'exec',a.container,'python','-c',QUERY.replace('__PER_CATEGORY__',str(a.per_category))],timeout=45)
    rows=json.loads(data)
    if len(rows)>60:raise SystemExit('Candidate limit exceeded')
    fd=os.open(a.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:json.dump(rows,f)
    print(json.dumps({'candidates':len(rows),'classification':'unverified metadata hints'}))


if __name__=='__main__':main()
