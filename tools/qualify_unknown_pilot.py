"""Bounded ACQUISITION-02 desktop playback qualification.

Host mode invokes this file inside the bridge; no source grants are issued here.
The managed runner stops on failure or completion. Frame timings are decode probes,
not client presentation measurements.
"""
import os,sqlite3,json,urllib.request,urllib.parse,time,hashlib,tempfile,subprocess,shutil
from pathlib import Path
import sys

# The host mode runs only the fixed container probe. It never grants a source.
if "--host" in sys.argv:
    managed = "--managed" in sys.argv
    state_dir = Path(sys.argv[2]).resolve() if len(sys.argv)>2 and not sys.argv[2].startswith("--") else Path(__file__).resolve().parent
    if not state_dir.is_dir() or state_dir.stat().st_mode & 0o077:
        raise SystemExit("A private state directory is required")
    result = {"state":"probe_failed"}
    try:
        run = subprocess.run(
            ["/Applications/Docker.app/Contents/Resources/bin/docker","exec","-i",
             "blackbox-companion-blackbox-bridge-1","python"],
            input=Path(__file__).read_bytes(),capture_output=True,timeout=3600)
        data = json.loads(run.stdout)
        if run.returncode == 0 and "pilot" in data:
            pilot = data["pilot"]
            result = {"state":"waiting" if data.get("action")=="waiting" else "qualified",
                      "stage":data.get("qualified_stage"),
                      "enabled":bool(pilot["enabled"]),
                      "stop_reason":pilot.get("stop_reason"),
                      "gates":pilot.get("qualified_gates",[])}
        else:
            result = {"state":"probe_failed","step":data.get("step","unknown"),
                      "error_type":data.get("error_type","unknown")}
    except (OSError,ValueError,KeyError,subprocess.TimeoutExpired):
        result = {"state":"probe_failed"}
    tmp=state_dir/"qualifier-state.tmp"
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w") as f:json.dump(result,f)
    tmp.replace(state_dir/"qualifier-state.json")
    print(json.dumps(result))
    if managed and (result["state"]=="probe_failed" or not result.get("enabled",False)):
        label="gui/"+str(os.getuid())+"/com.blackbox.unknown-pilot-qualification"
        subprocess.run(["/bin/launchctl","disable",label],capture_output=True)
        subprocess.run(["/bin/launchctl","bootout",label],capture_output=True)
    raise SystemExit(1 if result["state"]=="probe_failed" else 0)

from durable_representations import identity,MAX_ITEM
from urllib.error import HTTPError
def api(path,body=None,headers=None):
 h=dict(headers or {})
 data=None
 if body is not None:
  h['Content-Type']='application/json';data=json.dumps(body).encode()
 req=urllib.request.Request('http://127.0.0.1:8795'+path,data=data,headers=h)
 req.add_unredirected_header('Authorization','Bearer '+os.environ['BRIDGE_TOKEN'])
 return urllib.request.urlopen(req,timeout=90)
def db():
 return sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=10)
def count(asset,rev):
 with db() as d:return d.execute('SELECT count(*) FROM acquisition_leases WHERE asset=? AND revision=?',(asset,rev)).fetchone()[0]
def frame(path,offset=None):
 cmd=['ffmpeg','-nostdin','-v','error','-threads','2']
 if offset is not None:cmd+=['-ss',str(offset)]
 cmd+=['-i',str(path),'-map','0:v:0','-frames:v','1','-threads','2','-f','framemd5','-']
 start=time.monotonic()
 r=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60,check=True)
 lines=[s for s in r.stdout.decode().splitlines() if s and not s.startswith('#')]
 if len(lines)!=1:raise ValueError('No decoded frame')
 return lines[0].split(',')[-1].strip(),round((time.monotonic()-start)*1000,2)
step="initial"
def main():
 global step
 step='status'
 with api('/api/media/durable/cloud-status') as r:status=json.load(r)['unknown_size_pilot']
 if not status['enabled'] and status.get('stop_reason')!='awaiting_final_qualification':
  print(json.dumps({'action':'waiting','pilot':status}));return
 stage=next((n for n in (1,3,10) if n not in status['qualified_gates'] and status['verified']>=n),None)
 if not stage:print(json.dumps({'action':'waiting','pilot':status}));return
 with db() as d:
  rows=d.execute("SELECT j.asset,j.revision,j.token FROM unknown_size_pilot_jobs u JOIN cloud_materialization_jobs j ON j.lease=u.lease WHERE j.state='verified' ORDER BY j.updated,j.token LIMIT ?",(stage,)).fetchall()
 if len(rows)!=stage:raise ValueError('Insufficient verified publications')
 receipts=[];sizes=[]
 for asset,rev,token in rows:
  step='manifest'
  folder=Path(os.environ['BLACKBOX_DURABLE_DIR'])/identity(asset,rev)
  m=json.loads((folder/'manifest.json').read_bytes())
  marker=json.loads((folder/'desktop.json').read_bytes())
  assert m['asset']==asset and m['revision']==rev and m['cloud_job']==token
  assert marker['digest']==m['digest'] and marker['size']==m['size'] and not (folder/'video.mp4').exists()
  size=m['size'];assert 24<size<=MAX_ITEM
  assert shutil.disk_usage('/tmp').free>MAX_ITEM+512*1024**2
  step='range'
  before=count(asset,rev)
  route='/api/media/durable/'+asset+'/video?'+urllib.parse.urlencode({'revision':rev})
  length=min(size,1024)
  with api(route,headers={'Range':f'bytes=0-{length-1}'}) as r:
   assert r.status==206 and r.headers['Content-Range']==f'bytes 0-{length-1}/{size}'
   prefix=r.read(length+1);assert len(prefix)==length
  step='download'
  with tempfile.TemporaryDirectory(prefix='blackbox-acq02-',dir='/tmp') as tmp:
   path=Path(tmp)/'video.mp4';h=hashlib.sha256();total=0
   with api(route) as r,path.open('xb') as f:
    assert r.status==200
    while block:=r.read(1024*1024):
     total+=len(block)
     if total>size:raise ValueError('Oversized response')
     h.update(block);f.write(block)
   assert total==size and h.hexdigest()==m['digest']
   step='continuous_decode'
   subprocess.run(['ffmpeg','-nostdin','-v','error','-xerror','-threads','2','-i',str(path),
                   '-map','0:v:0','-map','0:a?','-threads','2','-f','null','-'],
                  stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=300,check=True)
   step='first_decode'
   first,ft=frame(path)
   step='seek_decode'
   seek,st=frame(path,max(0.001,m['duration']/2))
   step='replay_decode'
   replay,rt=frame(path)
   assert first==replay and seek
  step='lease_check'
  after=count(asset,rev);assert before==after
  receipts.append(dict(digest=m['digest'],first_ms=ft,seek_ms=st,replay_ms=rt,source_leases_before=before,source_leases_after=after))
  sizes.append(size)
 step='record_gate'
 with api('/api/media/durable/cloud-unknown-qualify',dict(stage=stage,evidence=receipts)) as r:
  result=json.load(r)['unknown_size_pilot']
 print(json.dumps({'qualified_stage':stage,'verified_bytes':sum(sizes),'first_decode_ms':[e['first_ms'] for e in receipts], 'seek_decode_ms':[e['seek_ms'] for e in receipts], 'replay_decode_ms':[e['replay_ms'] for e in receipts], 'source_leases_unchanged':True,'pilot':result}))
try:main()
except Exception as e:
 print(json.dumps({'action':'qualification_failed','error_type':type(e).__name__,'step':step}));raise SystemExit(1)
