#!/usr/bin/env python3
"""Compare bounded local Proxy 2 encodes to authorized references. Never fetches media."""
import argparse
import hashlib
import json
import os
import platform
import re
import resource
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bridge.media_representations import ProxyEncoder, PROFILES

CATEGORIES={'portrait','landscape','workshop','cnc','electronics','text','motion','low_light',
            'nature','speech','hdr','codec_diversity'}

def probe(path):
    raw=subprocess.check_output(['ffprobe','-v','error','-protocol_whitelist','file,pipe',
        '-show_streams','-show_format','-of','json',str(path)],timeout=15)
    return json.loads(raw)

def compare(source,dist,start,duration,folder):
    info=probe(dist);v=next(s for s in info['streams'] if s['codec_type']=='video')
    w,h=int(v['width']),int(v['height'])
    rate=v['avg_frame_rate']
    if not re.fullmatch(r'\d+/\d+',rate):raise ValueError('invalid frame rate')
    logfile=Path(folder)/'vmaf.json'
    def measure(metric,offset):
        # Account for encoder frame selection at rate conversion. Select a
        # bounded global offset using SSIM, then use it for every metric.
        rtrim=max(0,offset);dtrim=max(0,-offset)
        ref=f"[0:v]scale={w}:{h}:flags=bicubic:out_range=tv,format=yuv420p,fps={rate},trim=start_frame={rtrim},setpts=PTS-STARTPTS[ref]"
        dis=f"[1:v]format=yuv420p,trim=start_frame={dtrim},setpts=PTS-STARTPTS[dist]"
        filt=('libvmaf=model=version=vmaf_v0.6.1:log_fmt=json:log_path='+str(logfile)
              if metric=='vmaf' else metric+'=shortest=1')
        graph=ref+';'+dis+';[dist][ref]'+filt
        cmd=['ffmpeg','-nostdin','-v','info','-threads','1','-ss',str(start),
             '-protocol_whitelist','file,pipe','-i',str(source),'-protocol_whitelist','file,pipe',
             '-i',str(dist),'-t',str(duration),'-filter_complex_threads','1',
             '-filter_complex',graph,'-an','-f','null','-']
        p=subprocess.run(cmd,capture_output=True,text=True,timeout=120)
        if p.returncode:return None
        if metric=='vmaf':
            try:return json.loads(logfile.read_text())['pooled_metrics']['vmaf']['mean']
            except (OSError,KeyError,ValueError):return None
        match=re.search(r'All:([0-9.]+)',p.stderr) if metric=='ssim' else re.search(r'average:([0-9.]+|inf)',p.stderr)
        return float(match.group(1)) if match and match.group(1)!='inf' else None
    offsets=[(measure('ssim',offset),offset) for offset in (0,-1,1,-2,2)]
    valid=[(score,offset) for score,offset in offsets if score is not None]
    if not valid:return {'ssim':None,'psnr':None,'vmaf':None},{'width':w,'height':h,'fps':rate,'codec':v['codec_name']}
    ssim,offset=max(valid,key=lambda x:x[0])
    results={'ssim':ssim,'psnr':measure('psnr',offset),'vmaf':measure('vmaf',offset)}
    return results,{'width':w,'height':h,'fps':rate,'codec':v['codec_name'],'alignment_offset_frames':offset}

def run(manifest, sources=None):
    cases=json.loads(Path(manifest).read_text())
    if not isinstance(cases,list) or len(cases)>20:raise ValueError('at most 20 local cases')
    bindings=json.loads(Path(sources).read_text()) if sources else {}
    report=[];missing=[]
    for case in cases:
        binding=bindings.get(case['id'],{})
        if isinstance(binding,str):binding={'path':binding}
        locator=case.get('path') or binding.get('path')
        if not locator:
            missing.append(case['id']);continue
        reference=binding.get('reference',case.get('reference','unspecified'))
        if reference not in ('original','derived_expanded','synthetic','unspecified'):
            raise ValueError('invalid reference kind')
        path=Path(locator).expanduser().resolve(strict=True)
        if not path.is_file():raise ValueError('local regular file required')
        categories=case.get('categories',[])
        if not set(categories)<=CATEGORIES:raise ValueError('unknown category')
        case_id=hashlib.sha256(str(case['id']).encode()).hexdigest()[:16]
        start=float(case.get('start',0));duration=float(case.get('duration',3))
        if not 0<=start<=86400 or not .5<=duration<=20:raise ValueError('invalid interval')
        source_info=probe(path)
        video=next(s for s in source_info['streams'] if s['codec_type']=='video')
        hdr=video.get('color_transfer') in ('smpte2084','arib-std-b67')
        for profile in PROFILES:
            with tempfile.TemporaryDirectory(prefix='bb-qoe-') as tmp:
                # FFmpeg graph paths are generated here, never taken from the manifest.
                t=time.monotonic()
                with path.open('rb') as source:
                    data=ProxyEncoder().encode(source.fileno(),profile,start,duration,threading.Event())
                encode_ms=(time.monotonic()-t)*1000
                out=Path(tmp)/'proxy.mp4';out.write_bytes(data)
                if hdr:metrics={'ssim':None,'psnr':None,'vmaf':None};geometry={}
                else:metrics,geometry=compare(path,out,start,duration,tmp)
                report.append({'case':case_id,'categories':categories,'profile':profile,
                    'duration_seconds':duration,'reference':reference,'source_codec':video.get('codec_name'),
                    'source_transfer':video.get('color_transfer','unknown'),'hdr_unscored':hdr,
                    'bytes':len(data),'encode_ms':round(encode_ms,1),'geometry':geometry,'metrics':metrics})
    try:rev=subprocess.check_output(['git','rev-parse','HEAD'],stderr=subprocess.DEVNULL,text=True).strip()
    except subprocess.SubprocessError:rev='unknown'
    return {'schema_version':1,'revision':rev,'platform':platform.platform(),
        'machine':platform.machine(),'cpu_count':os.cpu_count(),
        'ffmpeg':subprocess.check_output(['ffmpeg','-version'],text=True).splitlines()[0],
        'normalization':{'scale':'bicubic to proxy dimensions','pixel_format':'yuv420p',
                         'range':'limited','frame_alignment':'zero PTS, proxy fps; SSIM best global offset within ±2 frames',
                         'vmaf_model':'vmaf_v0.6.1','rotation':'ffmpeg autorotate',
                         'hdr':'excluded pending explicit tone mapping'},
        'peak_child_rss_platform_units':resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        'peak_self_rss_platform_units':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'child_cpu_seconds':round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime+
                                  resource.getrusage(resource.RUSAGE_CHILDREN).ru_stime,3),
        'manifest_cases':len(cases),'missing_cases':missing,'cases':report}

def compare_reports(baseline,candidate):
    old={(r['case'],r['profile']):r for r in baseline['cases']}
    changes=[]
    for r in candidate['cases']:
        prior=old.get((r['case'],r['profile']))
        if not prior:
            changes.append({'case':r['case'],'profile':r['profile'],'review':True,'reason':'no baseline'})
            continue
        delta={}
        for k in ('bytes','encode_ms'):
            if prior.get(k):delta[k]=round((r[k]-prior[k])/prior[k],4)
        for k in ('vmaf','ssim','psnr'):
            a,b=prior['metrics'].get(k),r['metrics'].get(k)
            if a is not None and b is not None:delta[k]=round(b-a,4)
        incomplete=not all(k in delta for k in ('vmaf','ssim'))
        changes.append({'case':r['case'],'profile':r['profile'],'delta':delta,
            'review':incomplete or delta.get('vmaf',0)<-2 or delta.get('ssim',0)<-.01 or delta.get('encode_ms',0)>.25,
            'incomplete':incomplete})
    current={(r['case'],r['profile']) for r in candidate['cases']}
    for case,profile in sorted(set(old)-current):
        changes.append({'case':case,'profile':profile,'review':True,'reason':'missing candidate case'})
    for key in ('machine','ffmpeg','normalization'):
        if baseline.get(key)!=candidate.get(key):
            changes.append({'review':True,'reason':'incomparable '+key})
    if not old or not current:
        changes.append({'review':True,'reason':'empty benchmark coverage'})
    return changes

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('manifest',help='private JSON list of local path, opaque id, categories, start, duration')
    p.add_argument('--baseline',help='previous report JSON')
    p.add_argument('--sources',help='private JSON mapping corpus IDs to local paths and reference kinds')
    p.add_argument('--fail-on-regression',action='store_true',help='exit nonzero for regressions or incomplete comparisons')
    args=p.parse_args()
    if args.fail_on_regression and not args.baseline:p.error('--fail-on-regression requires --baseline')
    result=run(args.manifest,args.sources)
    if args.baseline:result['comparison']=compare_reports(json.loads(Path(args.baseline).read_text()),result)
    print(json.dumps(result,indent=2))
    if args.fail_on_regression and any(c['review'] for c in result['comparison']):sys.exit(1)
