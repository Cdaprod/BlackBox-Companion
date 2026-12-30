"""Bounded rate/distortion experiments on explicitly supplied local references.

No network, source export, production cache writes or profile changes.
"""
import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import resource
import statistics
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from bridge.media_representations import ProxyEncoder
from tools.qoe_benchmark import probe

EXPERIMENTS={
    'x264_fast': ['-c:v','libx264','-threads','2','-preset','fast','-b:v','448k',
                  '-maxrate','520k','-bufsize','1040k','-g','24'],
    'x264_crf23': ['-c:v','libx264','-threads','2','-preset','veryfast','-crf','23',
                   '-maxrate','520k','-bufsize','1040k','-g','48'],
    'x264_crf26': ['-c:v','libx264','-threads','2','-preset','veryfast','-crf','26',
                   '-maxrate','520k','-bufsize','1040k','-g','48'],
    'x264_crf28': ['-c:v','libx264','-threads','2','-preset','veryfast','-crf','28',
                   '-maxrate','520k','-bufsize','1040k','-g','48'],
    'x264_18fps': ['-c:v','libx264','-threads','2','-preset','veryfast','-b:v','448k',
                   '-maxrate','520k','-bufsize','1040k','-g','18'],
    'videotoolbox': ['-c:v','h264_videotoolbox','-allow_sw','0','-b:v','448k',
                     '-maxrate','520k','-bufsize','1040k','-g','24'],
}


def command(args,timeout=90,pass_fds=()):
    return subprocess.run(args,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
        text=True,timeout=timeout,pass_fds=pass_fds)


def experiment(source,variant,duration,out):
    if variant.startswith('baseline_'):
        profile=variant.removeprefix('baseline_')
        with source.open('rb') as f:
            data=ProxyEncoder().encode(f.fileno(),profile,0,duration,threading.Event())
        out.write_bytes(data)
        return
    with source.open('rb') as f:
        fd=f.fileno()
        scale="scale=w='min(480,iw)':h='min(480,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"
        fps='18' if variant=='x264_18fps' else '24'
        args=['ffmpeg','-nostdin','-v','error','-threads','1','-filter_threads','1',
              '-protocol_whitelist','file,pipe','-i',f'/dev/fd/{fd}','-t',str(duration),
              '-map','0:v:0','-map','0:a:0?','-sn','-dn','-vf',scale,
              *EXPERIMENTS[variant],'-fpsmax',fps,'-pix_fmt','yuv420p',
              '-c:a','aac','-b:a','64k','-movflags','+faststart','-fs',str(2*1024**2),str(out)]
        result=command(args,60,(fd,))
    if result.returncode:raise ValueError('encoder_unavailable_or_failed')
    if not out.exists() or not 24<out.stat().st_size<2*1024**2:raise ValueError('size_limit')


def quality(source,out,duration,folder,geometry,fps):
    # Match each encoded frame to the closest source frame before scoring.
    # Output -fpsmax and the fps filter can select different source frames.
    from fractions import Fraction
    try:rate=Fraction(fps)
    except (ValueError,ZeroDivisionError,TypeError):
        return dict(vmaf=None,ssim=None,psnr=None,alignment="unsupported_rate")
    if rate<=0 or rate>120:return dict(vmaf=None,ssim=None,psnr=None,alignment="unsupported_rate")
    def thumbnails(path):
        args=['ffmpeg','-nostdin','-v','error','-threads','1','-filter_threads','1',
              '-protocol_whitelist','file,pipe','-i',str(path),'-t',str(duration),
              '-vf','scale=32:32:flags=area,format=gray','-fps_mode','passthrough',
              '-f','rawvideo','-']
        data=subprocess.check_output(args,stderr=subprocess.PIPE,timeout=45)
        if len(data)%1024 or len(data)>1024*720:return []
        return [data[i:i+1024] for i in range(0,len(data),1024)]
    ref_frames,dist_frames=thumbnails(source),thumbnails(out)
    if not ref_frames or not dist_frames or len(dist_frames)>len(ref_frames):
        return dict(vmaf=None,ssim=None,psnr=None,alignment="unsupported_frame_counts")
    indices=[];previous=-1
    for j,frame in enumerate(dist_frames):
        expected=j*len(ref_frames)/len(dist_frames)
        lo=max(previous+1,int(expected)-4)
        hi=min(len(ref_frames)-(len(dist_frames)-j),int(expected)+4)
        if lo>hi:return dict(vmaf=None,ssim=None,psnr=None,alignment="unmatched")
        index=min(range(lo,hi+1),key=lambda i:sum((a-b)**2 for a,b in zip(ref_frames[i],frame)))
        indices.append(index);previous=index
    w,h=geometry
    select='+'.join('eq(n,'+str(i)+')' for i in indices)
    pts=f'N*{rate.denominator}/({rate.numerator}*TB)'
    ref=(f"[0:v]trim=duration={duration},select='{select}',scale={w}:{h}:flags=bicubic:out_range=tv,"
         f"format=yuv420p,setpts={pts}[ref]")
    dist=(f'[1:v]trim=end_frame={len(indices)},scale={w}:{h}:flags=bicubic:out_range=tv,'
          f'format=yuv420p,setpts={pts}[dist]')
    log=folder/'vmaf.json'
    def metric(kind):
        filt=('libvmaf=model=version=vmaf_v0.6.1:log_fmt=json:log_path='+str(log)
              if kind=='vmaf' else kind+'=shortest=1')
        args=['ffmpeg','-nostdin','-v','info','-threads','1',
              '-protocol_whitelist','file,pipe','-i',str(source),'-threads','1',
              '-protocol_whitelist','file,pipe','-i',str(out),
              '-filter_complex_threads','1','-filter_complex',ref+';'+dist+';[dist][ref]'+filt,
              '-an','-f','null','-']
        p=command(args,90)
        if p.returncode:return None
        if kind=='vmaf':
            try:return json.loads(log.read_text())['pooled_metrics']['vmaf']['mean']
            except (OSError,KeyError,ValueError):return None
        m=re.search(r'All:([0-9.]+)',p.stderr) if kind=='ssim' else re.search(r'average:([0-9.]+|inf)',p.stderr)
        return float(m.group(1)) if m and m.group(1)!='inf' else None
    return dict(vmaf=metric('vmaf'),ssim=metric('ssim'),psnr=metric('psnr'),
                alignment="nearest_luma_monotonic",matched_frames=len(indices),
                source_frames=len(ref_frames),encoded_frames=len(dist_frames))


def pareto(rows):
    valid=[r for r in rows if r.get('quality',{}).get('vmaf') is not None and r.get('status')=='ok']
    def dominates(a,b):
        av=(a['quality']['vmaf'],-a['bytes'],-a['encode_ms_p50'])
        bv=(b['quality']['vmaf'],-b['bytes'],-b['encode_ms_p50'])
        return all(x>=y for x,y in zip(av,bv)) and any(x>y for x,y in zip(av,bv))
    return [r['variant'] for r in valid if not any(dominates(x,r) for x in valid if x is not r)]


def run(bindings,limit,repeats):
    report=[]
    for key,b in list(bindings.items())[:limit]:
        if not isinstance(key,str) or not re.fullmatch(r'[a-z0-9_-]{1,48}',key):
            raise ValueError('Invalid anonymous case label')
        ref=b.get('reference','unspecified')
        if ref not in ('local_original','local_current','derived_expanded','synthetic'):
            report.append(dict(category=key,status='skipped',reason='invalid_reference'));continue
        try:
            source=Path(b['path']).resolve(strict=True)
            if not source.is_file() or source.stat().st_size>1024**3:
                report.append(dict(category=key,status='skipped',reason='source_size_or_type'));continue
            info=probe(source);v=next(s for s in info['streams'] if s['codec_type']=='video')
            duration=min(3.0,float(info['format']['duration']))
        except (KeyError,OSError,ValueError,StopIteration,subprocess.SubprocessError):
            report.append(dict(category=key,status='skipped',reason='source_unavailable_or_invalid'));continue
        if duration<2.5:
            report.append(dict(category=key,status='skipped',reason='source_too_short'));continue
        hdr=v.get('color_transfer') in ('smpte2084','arib-std-b67')
        width,height=int(v['width']),int(v['height'])
        rotation=next((int(s.get('rotation',0)) for s in v.get('side_data_list',[]) if 'rotation' in s),0)
        if abs(rotation)%180==90:width,height=height,width
        factor=min(1,480/max(width,height))
        geometry=(max(2,int(width*factor)//2*2),max(2,int(height*factor)//2*2))
        revision_hash=b.get('revision_hash')
        if revision_hash is not None and (not isinstance(revision_hash,str) or not re.fullmatch(r'[0-9a-f]{64}',revision_hash)):
            revision_hash=None
        case=dict(category=key,status='measured',reference=ref,source_revision_hash=revision_hash,
                  duration_seconds=duration,source_geometry=[width,height],source_fps=v.get('avg_frame_rate'),
                  source_codec=v.get('codec_name'),color={k:v.get(k) for k in
                  ('color_space','color_transfer','color_primaries','color_range')},
                  rotation=rotation,display_geometry=geometry,variants=[])
        for variant in ['baseline_economy','baseline_standard','baseline_expanded',*EXPERIMENTS]:
            row=dict(variant=variant,status='failed')
            try:
                with tempfile.TemporaryDirectory(prefix='bb-rd-') as td:
                    folder=Path(td);out=folder/'proxy.mp4'
                    elapsed=[];cpu=[]
                    for _ in range(repeats):
                        before=resource.getrusage(resource.RUSAGE_CHILDREN);t=time.monotonic()
                        experiment(source,variant,duration,out)
                        elapsed.append((time.monotonic()-t)*1000)
                        after=resource.getrusage(resource.RUSAGE_CHILDREN)
                        cpu.append((after.ru_utime+after.ru_stime-before.ru_utime-before.ru_stime)*1000)
                        if _+1<repeats:out.unlink()
                    out_info=probe(out);video=next(s for s in out_info['streams'] if s['codec_type']=='video')
                    if video.get('codec_name')!='h264' or video.get('pix_fmt')!='yuv420p':raise ValueError('incompatible')
                    t=time.monotonic()
                    decoded=command(['ffmpeg','-nostdin','-v','error','-xerror','-threads','1','-i',str(out),'-f','null','-'])
                    decode_ms=(time.monotonic()-t)*1000
                    if decoded.returncode:raise ValueError('decode_failed')
                    t=time.monotonic()
                    seek=command(['ffmpeg','-nostdin','-v','error','-xerror','-ss','1','-i',str(out),'-frames:v','1','-f','null','-'])
                    seek_ms=(time.monotonic()-t)*1000
                    t=time.monotonic()
                    first=command(['ffmpeg','-nostdin','-v','error','-xerror','-i',str(out),'-frames:v','1','-f','null','-'])
                    first_ms=(time.monotonic()-t)*1000
                    if seek.returncode or first.returncode:raise ValueError('decode_failed')
                    q=dict(vmaf=None,ssim=None,psnr=None,offset_frames=None) if hdr else quality(source,out,duration,folder,geometry,video.get('avg_frame_rate','0/1'))
                    audio=[{k:s.get(k) for k in ('codec_name','start_time','duration','sample_rate')}
                           for s in out_info['streams'] if s['codec_type']=='audio']
                    row.update(status='ok',bytes=out.stat().st_size,
                        effective_kbps=round(out.stat().st_size*8/duration/1000,2),
                        encode_ms_p50=round(statistics.median(elapsed),1),encode_samples_ms=elapsed,
                        child_cpu_ms_p50=round(statistics.median(cpu),1),
                        decode_ms=round(decode_ms,1),first_frame_decode_ms=round(first_ms,1),
                        seek_decode_ms=round(seek_ms,1),quality=q,audio=audio,
                        geometry=[video['width'],video['height']],fps=video.get('avg_frame_rate'),
                        peak_child_rss_highwater=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
            except (ValueError,OSError,subprocess.SubprocessError,StopIteration) as exc:
                row['error']=str(exc) if type(exc) is ValueError and str(exc) in (
                    'encoder_unavailable_or_failed','size_limit','incompatible','decode_failed') else type(exc).__name__
            case['variants'].append(row)
        case['pareto']=pareto(case['variants'])
        baseline=next((v for v in case['variants'] if v['variant']=='baseline_standard' and v['status']=='ok'),None)
        if baseline and baseline.get('quality',{}).get('vmaf') is not None:
            case['standard_comparison']={v['variant']:dict(
                bytes_change_pct=round((v['bytes']/baseline['bytes']-1)*100,2),
                encode_change_pct=round((v['encode_ms_p50']/baseline['encode_ms_p50']-1)*100,2),
                vmaf_delta=round(v['quality']['vmaf']-baseline['quality']['vmaf'],3),
                ssim_delta=round(v['quality']['ssim']-baseline['quality']['ssim'],5)
                    if v['quality'].get('ssim') is not None and baseline['quality'].get('ssim') is not None else None)
                for v in case['variants'] if v['status']=='ok' and v.get('quality',{}).get('vmaf') is not None}

        report.append(case)
    return report


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--bindings',required=True,type=Path,help='Private local paths and reference kinds')
    p.add_argument('--limit',type=int,choices=range(1,13),default=4)
    p.add_argument('--repeats',type=int,choices=range(1,4),default=2)
    a=p.parse_args()
    bindings=json.loads(a.bindings.read_text())
    if not isinstance(bindings,dict) or len(bindings)>12:raise SystemExit('At most 12 cases')
    result=run(bindings,a.limit,a.repeats)
    try:rev=subprocess.check_output(['git','-C',str(Path(__file__).resolve().parents[1]),'rev-parse','HEAD'],text=True).strip()
    except subprocess.SubprocessError:rev='unknown'
    try:
        dirty=bool(subprocess.check_output(['git','-C',str(Path(__file__).resolve().parents[1]),
            'status','--porcelain'],text=True).strip())
    except subprocess.SubprocessError:dirty=None
    print(json.dumps(dict(schema=1,revision=rev,worktree_dirty=dirty,
        benchmark_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        machine=dict(system=platform.system(),release=platform.release(),architecture=platform.machine(),logical_cpus=os.cpu_count()),
        encoder_sha256=hashlib.sha256((Path(__file__).resolve().parents[1]/'bridge/media_representations.py').read_bytes()).hexdigest(),
        ffmpeg=subprocess.check_output(['ffmpeg','-version'],text=True).splitlines()[0],
        normalization='480px long edge, encoded frame rate, yuv420p limited, bicubic; monotonic nearest luma frame matching; vmaf_v0.6.1; SDR only',
        limits='3s, sequential, 1GiB source cap, bounded proxy output; CLI decode timings are not UI presentation',
        unsupported=['human text/motion/color/audio assessment','device playback and audio sync',
                     'HDR tone mapping','per-job peak RSS (cumulative child high-water only)',
                     'motion fidelity (frame matching can conceal cadence loss)'],
        cases=result),indent=2))


if __name__=='__main__':main()
