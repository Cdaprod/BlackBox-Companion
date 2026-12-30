"""Bounded local composition execution. Authority is injected, never inferred from a plan.

No production resolver or grant issuer is installed here. The same executor can be
commissioned with a source-side resolver; tests use explicit generated-file roots.
"""
from contextlib import AbstractContextManager, ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import re
import zipfile
from types import MappingProxyType

try:
    from .render_plan import digest
    from .render_request import build_render_request, PROFILE
    from .derivative_lineage import prepare_draft
    from .deliverable_contract import build_deliverable_draft
    from .multitrack_render import build_track_render_plan, filter_graph, picture_filter
    from .incremental_render import append_file, adts_frames, video_pipe, capture_file, frame_hashes
except ImportError:
    from render_plan import digest
    from render_request import build_render_request, PROFILE
    from derivative_lineage import prepare_draft
    from deliverable_contract import build_deliverable_draft
    from multitrack_render import build_track_render_plan, filter_graph, picture_filter
    from incremental_render import append_file, adts_frames, video_pipe, capture_file, frame_hashes


class RenderCancelled(Exception):
    pass


class RenderDeferred(Exception):
    def __init__(self,retry_at,reason='rolling_acquisition_quota'):
        super().__init__(reason)
        self.retry_at=retry_at
        self.reason=reason


class ReleaseBusy(ValueError):
    """Retryable receipt contention, not a successful release."""
    pass


def checked_process(command,check=None,*,timeout,maximum_output=0,maximum_diagnostics=0):
    """Bounded cancellable inspection; optional volatile diagnostics, never persisted."""
    import selectors
    check=check or (lambda:None)
    check()
    process=subprocess.Popen(command,stdout=subprocess.PIPE if maximum_output else subprocess.DEVNULL,
                             stderr=subprocess.PIPE if maximum_diagnostics else subprocess.DEVNULL)
    data=bytearray();diagnostics=bytearray();deadline=time.monotonic()+timeout
    try:
        with selectors.DefaultSelector() as selector:
            if maximum_output:selector.register(process.stdout,selectors.EVENT_READ,(data,maximum_output))
            if maximum_diagnostics:selector.register(process.stderr,selectors.EVENT_READ,(diagnostics,maximum_diagnostics))
            while process.poll() is None or selector.get_map():
                check()
                if time.monotonic()>deadline:raise TimeoutError('Media inspection exceeded bounded runtime')
                if not selector.get_map():
                    time.sleep(.05)
                    continue
                for key,_ in selector.select(.05):
                    chunk=os.read(key.fd,65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    buffer,limit=key.data
                    if len(buffer)+len(chunk)>limit:
                        raise ValueError('Media inspection exceeded bounded response capacity')
                    buffer.extend(chunk)
        check()
        if process.returncode:raise ValueError('Media inspection failed')
        return (bytes(data),bytes(diagnostics)) if maximum_diagnostics else bytes(data)
    finally:
        if process.poll() is None:
            process.terminate()
            try:process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill();process.wait(timeout=3)
        if process.stdout is not None:process.stdout.close()
        if process.stderr is not None:process.stderr.close()


def alignment_review_segments(plan):
    segments=plan['segments']
    if len(segments)!=2 or segments[0]['source']['asset_id']==segments[1]['source']['asset_id']:
        raise ValueError('Waveform review requires two distinct saved source intervals')
    lengths=[s['source_interval']['end']-s['source_interval']['start'] for s in segments]
    if lengths[0]!=lengths[1] or not 4_000_000<=lengths[0]<=12_000_000:
        raise ValueError('Waveform review requires equal 4–12 second intervals')
    return segments


def review_waveforms(plan, resolved, check):
    import struct
    try:from .audio_alignment import waveform_correspondence
    except ImportError:from audio_alignment import waveform_correspondence
    segments=alignment_review_segments(plan);samples=[];bindings=[]
    for segment in segments:
        source=segment['source'];interval=segment['source_interval']
        path,info,sha=resolved[(source['asset_id'],source['revision'])]
        if not any(s['codec_type']=='audio' for s in info['streams']):
            return {'state':'unavailable_audio','waveform_correspondence_verified':False}
        duration=interval['end']-interval['start'];count=round(duration*8000/1000000)
        raw=checked_process(['ffmpeg','-v','error','-xerror','-ss',f"{interval['start']/1000000:.6f}",
            '-i',str(path),'-t',f'{duration/1000000:.6f}','-map','0:a:0','-vn','-ac','1','-ar','8000',
            '-f','f32le','pipe:1'],check,timeout=20,maximum_output=count*4+4096)
        if len(raw)<count*4 or len(raw)%4:
            return {'state':'incomplete_audio','waveform_correspondence_verified':False}
        pcm=struct.unpack_from('<'+str(count)+'f',raw)
        samples.append(pcm);bindings.append({'source':source,'interval':interval,'source_sha256':sha})
    check()
    match=waveform_correspondence(*samples,check=check)
    check()
    return {'state':'matched' if match else 'inconclusive','sources':bindings,
            'waveform_correspondence_verified':bool(match),**(match or {}),
            'musical_continuity_verified':False,'splice_authorized':False}


def probe(path,check=None):
    result=checked_process(['ffprobe','-v','error','-show_streams','-show_format',
                            '-of','json',str(path)],check,timeout=20,maximum_output=1024*1024)
    return json.loads(result)


def validate_decode(path,check=None,*,timeout=120):
    checked_process(['ffmpeg','-v','error','-xerror','-i',str(path),'-f','null','-'],
                    check,timeout=timeout)


def file_digest(path,check=None):
    check=check or (lambda:None)
    check()
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            check()
            h.update(block)
    check()
    return h.hexdigest()


def _fidelity_picture(path, at, width, height, check):
    # Preserve source-relative timestamps during the same decode that emits
    # the sampled RGB bytes. showinfo observes the frame before muxing; no
    # second seek, persisted diagnostic log, or guessed PTS is needed.
    from fractions import Fraction
    raw,diagnostics=checked_process(['ffmpeg','-hide_banner','-loglevel','info','-xerror','-nostdin',
        '-copyts','-start_at_zero','-ss',f'{at/1e6:.6f}',
        '-i',str(path),'-map','0:v:0','-frames:v','1','-an','-vf',
        f'scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=rgb24,showinfo',
        '-fps_mode','passthrough','-pix_fmt','rgb24','-f','rawvideo','pipe:1'],check,timeout=20,
        maximum_output=width*height*3,maximum_diagnostics=65536)
    timebases=re.findall(rb'config in time_base:\s*(\d+)/(\d+)',diagnostics)
    frames=re.findall(rb'\bn:\s*0\s+pts:\s*(-?\d+)\s+pts_time:',diagnostics)
    if len(raw)!=width*height*3 or len(timebases)!=1 or len(frames)!=1:return None
    numerator,denominator=map(int,timebases[0])
    if not numerator or not denominator:return None
    pts=round(Fraction(int(frames[0])*numerator*1000000,denominator))
    return raw,pts


def _picture_fidelity(original,actual,row,offset):
    result={'offset_us':offset,'rgb_mae_ppm':None,'source_actual_us':None,'output_actual_us':None,'state':'insufficient'}
    if original is None or actual is None:return result
    a,source_pts=original;b,output_pts=actual
    if not a or len(a)!=len(b):return result
    start=row['source_interval']['start'];target=row['timeline_start_us'];duration=row['duration_us']
    error=round(sum(abs(x-y) for x,y in zip(a,b))*1000000/(len(a)*255))
    result.update(rgb_mae_ppm=error,source_actual_us=source_pts,output_actual_us=output_pts)
    timing=(start<=source_pts<row['source_interval']['end'] and target<=output_pts<target+duration
        and abs(source_pts-start-offset)<=50000 and abs(output_pts-target-offset)<=50000
        and abs((source_pts-start)-(output_pts-target))<=50000)
    result['state']='matched' if timing and error<=80000 else 'mismatch'
    return result


def _fidelity_pcm(path, at, duration, check):
    import struct
    count=duration*16000//1000000
    raw=checked_process(['ffmpeg','-v','error','-xerror','-nostdin','-ss',f'{at/1e6:.6f}',
        '-i',str(path),'-t',f'{duration/1e6:.6f}','-map','0:a:0','-vn',
        '-ac','1','-ar','16000','-f','f32le','pipe:1'],check,timeout=20,maximum_output=count*4+4096)
    if len(raw)<count*4 or len(raw)%4:return None
    return struct.unpack_from('<'+str(count)+'f',raw)


def _pcm_fidelity(a,b,check):
    import math
    try:from .audio_alignment import _fft
    except ImportError:from audio_alignment import _fft
    if a is None or b is None or len(a)!=len(b) or not 3840<=len(a)<=19200:
        return {'state':'insufficient'}
    if any(not math.isfinite(x) or abs(x)>2 for seq in (a,b) for x in seq):
        return {'state':'insufficient'}
    ea=math.sqrt(sum(x*x for x in a)/len(a));eb=math.sqrt(sum(x*x for x in b)/len(b))
    if ea<.002:return {'state':'silent' if eb<.002 else 'mismatch'}
    lag=1280;x=a[lag:-lag];n=len(x);energy=sum(t*t for t in x)
    size=1<<(len(b)+n-2).bit_length()
    u=[complex(t) for t in b]+[0j]*(size-len(b))
    v=[complex(t) for t in reversed(x)]+[0j]*(size-n)
    check();_fft(u);check();_fft(v);check()
    for i in range(size):u[i]*=v[i]
    del v
    _fft(u,True);check()
    squares=[0.]
    for t in b:squares.append(squares[-1]+t*t)
    scores=[]
    for i in range(2*lag+1):
        e=squares[i+n]-squares[i]
        scores.append(max(-1.,min(1.,u[i+n-1].real/math.sqrt(energy*e))) if energy*e>0 else 0.)
    best=max(range(len(scores)),key=lambda i:(round(scores[i],6),-abs(i-lag)))
    peak=scores[best];alternative=max((s for i,s in enumerate(scores) if abs(i-best)>640),default=0.)
    corr=round(peak*1000000);margin=round(max(0.,peak-alternative)*1000000)
    delta=round((best-lag)*1000000/16000);ratio=round(min(10.,eb/ea)*1000000)
    state=('mismatch' if corr<900000 or abs(delta)>40000 or not 500000<=ratio<=2000000 else
           'ambiguous' if margin<10000 else 'matched')
    return {'state':state,'correlation_ppm':corr,'lag_us':delta,'rms_ratio_ppm':ratio,'peak_margin_ppm':margin}


class PictureSampleCache:
    """Bounded, render-local cache of decoded samples of verified content."""
    def __init__(self, max_bytes=2 * 1024**2, max_entries=128):
        from collections import OrderedDict
        self.entries = OrderedDict()
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.bytes = self.hits = self.misses = 0

    def sample(self, path, sha, at, width, height, check):
        # The caller resolves and authorizes each source and verifies its hash
        # before using this cache. Never use a path or asset ID as content identity.
        check()
        key = (sha, at, width, height)
        if key in self.entries:
            self.hits += 1
            self.entries.move_to_end(key)
            return self.entries[key]
        self.misses += 1
        result = _fidelity_picture(path, at, width, height, check)
        if result is None:
            return None
        size = len(result[0])
        if size > self.max_bytes or self.max_entries <= 0:
            return result
        while self.entries and (self.bytes + size > self.max_bytes or len(self.entries) >= self.max_entries):
            _, old = self.entries.popitem(last=False)
            self.bytes -= len(old[0])
        self.entries[key] = result
        self.bytes += size
        return result


class ScopedTrackFidelity:
    """Bounded private stage samples; only numeric evidence survives cleanup."""
    def __init__(self,plan,*,spool=None,stage=None,budget=None,picture_cache=None):
        w,h=plan['output']['width'],plan['output']['height']
        scale=96/max(w,h)
        self.width=max(2,round(w*scale/2)*2);self.height=max(2,round(h*scale/2)*2)
        self.expected=len(plan['segments'])+len(plan['dialogue_segments'])
        self.samples={}
        self.spool=spool;self.stage=stage;self.budget=budget
        self.picture_cache=picture_cache

    def _stash(self,sample,role):
        if sample is None or self.spool is None:return sample
        import struct
        if role=='picture':
            raw,pts=sample
        else:
            raw=struct.pack('<'+str(len(sample))+'f',*sample);pts=None
        self.spool.flush()
        occupied=sum(p.stat().st_size for p in self.stage.iterdir() if p.name!='fidelity.bin')
        if occupied+self.spool.tell()+len(raw)>self.budget:
            raise ValueError('Bounded fidelity staging capacity exceeded')
        offset=self.spool.tell()
        self.spool.write(raw)
        return (offset,len(raw),pts,hashlib.sha256(raw).digest())

    def _restore(self,sample,role):
        if sample is None or self.spool is None:return sample
        import struct
        offset,size,pts,expected=sample
        self.spool.seek(offset);raw=self.spool.read(size)
        if len(raw)!=size or hashlib.sha256(raw).digest()!=expected:
            raise ValueError('Fidelity staging changed')
        if role=='picture':return raw,pts
        if size%4:raise ValueError('Invalid fidelity staging')
        return struct.unpack('<'+str(size//4)+'f',raw)

    def collect(self,index,segment,role,path,sha,check):
        check()
        d=segment['duration'];start=segment['source_interval']['start']
        row={'role':role,'source':dict(segment['source']),'source_sha256':sha,
             'source_interval':dict(segment['source_interval']),'timeline_start_us':segment['timeline_start'],
             'duration_us':d}
        if role=='picture':
            def picture(at):
                if self.picture_cache is not None:
                    return self.picture_cache.sample(path,sha,at,self.width,self.height,check)
                return _fidelity_picture(path,at,self.width,self.height,check)
            samples=[(d*i//4,picture(start+d*i//4)) for i in (1,2,3)] if d>=160000 else []
        else:
            # Match CompositionFidelity.swift, retaining 20 ms on each side of a cut.
            length=min(1200000,d//2)
            if length<240000 and d>=280000:
                length=min(400000,d-40000)
            offset=(d-length)//2
            samples=[(offset,length,_fidelity_pcm(path,start+offset,length,check))] if length>=240000 else []
        if self.spool is not None:
            samples=[(s[0],self._stash(s[1],role)) if role=='picture'
                     else (s[0],s[1],self._stash(s[2],role)) for s in samples]
        self.samples[index]=(row,samples)

    def finish(self,path,artifact,check):
        if len(self.samples)!=self.expected:raise ValueError('Fidelity source coverage incomplete')
        rows=[];states=[]
        try:
            for index in range(self.expected):
                row,samples=self.samples.pop(index);check()
                if row['role']=='picture':
                    frames=[]
                    for offset,original in samples:
                        actual=_fidelity_picture(path,row['timeline_start_us']+offset,self.width,self.height,check)
                        frame=_picture_fidelity(self._restore(original,'picture'),actual,row,offset)
                        frames.append(frame);states.append(frame['state'])
                    if not frames:states.append('insufficient')
                    row['frames']=frames
                else:
                    audio={'state':'insufficient'}
                    if samples:
                        offset,length,original=samples[0]
                        actual=_fidelity_pcm(path,row['timeline_start_us']+offset,length,check)
                        audio={**_pcm_fidelity(self._restore(original,'dialogue'),actual,check),'offset_us':offset,'duration_us':length}
                    row['audio']=audio;states.append(audio['state'])
                rows.append(row)
            check()
            status='mismatch' if 'mismatch' in states else 'sampled_match' if states and all(x=='matched' for x in states) else 'inconclusive'
            return {'schema_version':1,'method':'scoped_original_decoded_samples_v2','status':status,
                    'artifact_sha256':artifact['sha256'],'picture_sampling':'same_decode_measured_pts',
                    'sample_canvas':{'width':self.width,'height':self.height},'segments':rows}
        finally:self.samples.clear()


def verify_picture_frames(path, picture_checks, check):
    frames=sum(n for n,_ in picture_checks.values())
    decoded=iter(frame_hashes(path,check,max(120,frames/3)))
    try:
        for i in range(len(picture_checks)):
            count,expected=picture_checks[str(i)];h=hashlib.sha256()
            for _ in range(count):
                value=next(decoded,None)
                if value is None:raise ValueError('Decoded picture truncated')
                h.update(value)
            if h.hexdigest()!=expected:raise ValueError('Muxed picture differs from encoded interval')
        if next(decoded,None) is not None:raise ValueError('Unexpected decoded picture frames')
    finally:decoded.close()


class IncrementalFidelity:
    """Keep measured evidence, not source samples, after each encoded interval."""
    def __init__(self,plan,rows=None,picture_checks=None):
        self.picture_cache=PictureSampleCache()
        self.collector=ScopedTrackFidelity(plan,picture_cache=self.picture_cache) if plan.get('kind')=='editorial_multitrack_render' else None
        self.rows=rows or {}
        self.picture_checks=picture_checks if picture_checks is not None else {}

    def part(self,index,segment,role,source,sha,encoded,check,audio_offset=0):
        c=self.collector
        c.collect(index,segment,role,source,sha,check)
        row,samples=c.samples.pop(index)
        if role=='picture':
            frames=[]
            encoded_sha=file_digest(encoded,check) if samples else None
            for offset,original in samples:
                actual=self.picture_cache.sample(encoded,encoded_sha,offset,c.width,c.height,check)
                if actual is not None:actual=(actual[0],actual[1]+row['timeline_start_us'])
                frames.append(_picture_fidelity(original,actual,row,offset))
            row['frames']=frames
        else:
            audio={'state':'insufficient'}
            if samples:
                offset,length,original=samples[0]
                actual=_fidelity_pcm(encoded,audio_offset+offset,length,check)
                audio={**_pcm_fidelity(original,actual,check),'offset_us':offset,'duration_us':length}
            row['audio']=audio
        self.rows[str(index)]=row

    def finish(self,path,artifact,check):
        if self.collector is None:return None
        check();c=self.collector
        if len(self.rows)!=c.expected:raise ValueError('Fidelity source coverage incomplete')
        rows=[self.rows[str(i)] for i in range(c.expected)]
        states=[s['state'] for row in rows for s in (row.get('frames') or [row.get('audio',{'state':'insufficient'})])]
        status='mismatch' if 'mismatch' in states else 'sampled_match' if states and all(s=='matched' for s in states) else 'inconclusive'
        return {'schema_version':1,'method':'scoped_original_decoded_samples_v2','status':status,
                'artifact_sha256':artifact['sha256'],'picture_sampling':'same_decode_measured_pts',
                'sample_canvas':{'width':c.width,'height':c.height},'segments':rows}


def vtt(cues):
    def stamp(us):
        ms = us//1000
        return f'{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02}.{ms%1000:03}'
    # Cue text is plain authored text; prevent WebVTT markup interpretation.
    from html import escape
    return 'WEBVTT\n\n' + ''.join(f"{stamp(c['start_us'])} --> {stamp(c['end_us'])}\n{escape(c['text'])}\n\n" for c in cues)


def encoding_command(plan, inputs, infos):
    """One codec/filter contract for staged and fragmented delivery."""
    segments=plan['segments']
    width=plan['output']['width'];height=plan['output']['height']
    audio=plan['audio']=='preserve'
    command=['ffmpeg','-hide_banner','-nostdin','-loglevel','error','-threads','2']
    for path in inputs:command += ['-i',str(path)]
    if plan.get('kind')=='editorial_multitrack_render':
        graph=filter_graph(plan,infos)
        command += ['-filter_complex_threads','1','-filter_complex',graph,'-map','[v]']
        command += (['-map','[a]','-c:a','aac','-ar','48000'] if audio else ['-an'])
        return command+['-c:v','libx264','-preset','veryfast','-threads','2','-pix_fmt','yuv420p','-g','60','-keyint_min','60','-sc_threshold','0']
    filters=[];videos=[];audios=[];elapsed=0;previous_frame=0
    for i,(segment,info) in enumerate(zip(segments,infos)):
        start=segment['source_interval']['start']/1000000
        duration=segment['duration']/1000000
        # Quantize absolute cut boundaries, not individual clip lengths.
        # Independent audio concatenation prevents video rounding from
        # introducing accumulated silence at every cut.
        graph,previous_frame=picture_filter(i,{**segment,'timeline_start':elapsed},width,height,previous_frame)
        elapsed+=segment['duration']
        filters.append(graph)
        videos.append(f'[v{i}]')
        if audio:
            tracks=[a for a in info['streams'] if a['codec_type']=='audio']
            if len(tracks)>1:
                raise ValueError('Multiple audio tracks require explicit selection')
            filters.append((f'[{i}:a:0]atrim=start={start:.6f}:duration={duration:.6f},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,apad,atrim=duration={duration:.6f}[a{i}]') if tracks else (f'anullsrc=r=48000:cl=stereo,atrim=duration={duration:.6f}[a{i}]'))
            audios.append(f'[a{i}]')
    filters.append(''.join(videos)+f'concat=n={len(segments)}:v=1:a=0,setpts=N/(30*TB)[v]')
    if audio:filters.append(''.join(audios)+f'concat=n={len(segments)}:v=0:a=1[a]')
    command += ['-filter_complex_threads','1','-filter_complex',';'.join(filters),'-map','[v]']
    command += (['-map','[a]','-c:a','aac','-ar','48000'] if audio else ['-an'])
    command += ['-c:v','libx264','-preset','veryfast','-threads','2','-pix_fmt','yuv420p','-g','60','-keyint_min','60','-sc_threshold','0']
    return command


def destination_bundle_bytes(path, sha, width, height, review, captions, check, validation=None, receipt_id=None):
    """Stream a local review package without creating another media copy."""
    class Sink:
        def __init__(self):self.parts=[];self.position=0
        def write(self,data):
            if data:self.parts.append(bytes(data));self.position+=len(data)
            return len(data)
        def tell(self):return self.position
        def seek(self,*args):raise OSError('Streaming archive')
        def flush(self):pass
        def drain(self):
            parts=self.parts;self.parts=[]
            return parts
    if captions is not None:
        expected=review.get('captions')
        if not expected or len(captions)!=expected['bytes'] or hashlib.sha256(captions).hexdigest()!=expected['sha256']:
            raise ValueError('Destination caption identity changed')
    elif review.get('captions') is not None:
        raise ValueError('Destination captions unavailable')
    metadata={'schema_version':1,'review':review,'local_video':{
        'name':'video.mp4','sha256':sha,'bytes':path.stat().st_size,'width':width,'height':height},
        'publication_authorized':False,'rights_cleared':review.get('rights_cleared',False),
        'rights_basis':'operator_attestation_not_independent_verification','output_validation':validation,
        'delivery_receipt_id':receipt_id,
        'destination_delivery_verified':False}
    sink=Sink()
    with zipfile.ZipFile(sink,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as archive:
        with archive.open('video.mp4','w',force_zip64=True) as entry, path.open('rb') as source:
            for part in sink.drain():yield part
            while True:
                check()
                chunk=source.read(64*1024)
                if not chunk:break
                entry.write(chunk)
                for part in sink.drain():yield part
        for part in sink.drain():yield part
        if captions is not None:archive.writestr('captions.vtt',captions)
        archive.writestr('review.json',json.dumps(metadata,sort_keys=True,indent=2,allow_nan=False))
        for part in sink.drain():yield part
    for part in sink.drain():yield part


class RenderExecutor:
    """One admitted render at a time, durable status, cancellable child process.

    resolver(source) must return an explicitly authorized local representation,
    or a context manager yielding a private, revision-bound temporary path.
    A leased representation remains owned by its resolver until encoding and
    validation finish; release must succeed before derivative publication.
    authorize(plan_id, request_id) must recheck a separate execution grant. It is
    called before acquisition, before encoding and before output registration.
    A user confirmation in the HTTP body is NOT this grant.
    """
    def __init__(self, production, output_root, resolver, authorize, *, scoped_resolver=None, ephemeral=False, retention_seconds=1800):
        self.production = production
        self.r = production.r
        self.root = Path(output_root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('Configured output storage must be an existing directory')
        self.resolve = resolver
        self.resolve_scoped = scoped_resolver
        self.authorize = authorize
        self.ephemeral = ephemeral is True
        self.retention_seconds = retention_seconds
        self._retention_lock = threading.RLock()
        self._retention_timers = {}
        self._checkpoint_timers = {}
        self._artifact_leases = {}
        if self.ephemeral and (type(retention_seconds) is not int or not 60 <= retention_seconds <= 3600):
            raise ValueError('Bounded temporary render retention required')
        self.lock = threading.Lock()
        self.cancellations = {}
        self.tasks = {}
        self._lifecycle=threading.RLock()
        self._closing=False
        self._workers={}
        with self.r.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS render_jobs(id TEXT PRIMARY KEY, revision TEXT, state TEXT, payload TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS render_checkpoints(job TEXT PRIMARY KEY, expires REAL NOT NULL, payload TEXT NOT NULL)')
            checkpoints={key:expires for key,expires in db.execute('SELECT job,expires FROM render_checkpoints')}
        if self.ephemeral:
            # A bridge process can restart without replacing its tmpfs mount.
            # Drop only our exact previous render directories, never sources
            # or arbitrary files. The saved composition/metadata live in SQLite.
            for prior in self.root.iterdir():
                if re.fullmatch(r'\.stage-[a-f0-9]{32}',prior.name) and not prior.is_symlink() and prior.is_dir():
                    key=prior.name[7:]
                    if key in checkpoints and checkpoints[key]>time.time():continue
                    shutil.rmtree(prior)
                    continue
                if (not re.fullmatch(r'(?:[.]work-)?[a-f0-9]{32}',prior.name)
                        or prior.is_symlink() or not prior.is_dir()):
                    raise ValueError('Unexpected entry in private ephemeral render root')
                shutil.rmtree(prior)
            if self._output_accounting():
                with self.r.db() as db:
                    keep=[self._stage_id(k) for k,e in checkpoints.items()
                          if e>time.time() and (self.root/('.stage-'+k)).is_dir()]
                    for (key,) in db.execute('SELECT id FROM render_source_buffers WHERE root=?',(str(self.root),)).fetchall():
                        if key not in keep:db.execute('DELETE FROM render_source_buffers WHERE id=?',(key,))
        self.r.production_output_root = str(self.root)
        with self.r.db() as db:
            rows = db.execute("SELECT id,payload FROM render_jobs WHERE state IN ('queued','rendering','validating','waiting')").fetchall()
            for key, raw in rows:
                payload = json.loads(raw)
                if self.ephemeral and checkpoints.get(key,0)>time.time() and (self.root/('.stage-'+key)).is_dir():
                    payload.update(state='waiting',error='Checkpoint retained; fresh execution authorization required')
                else:
                    payload.update(state='failed',error='Process interrupted; approve a retry of the saved revision')
                    db.execute('DELETE FROM render_checkpoints WHERE job=?',(key,))
                db.execute('UPDATE render_jobs SET state=?,payload=? WHERE id=?', (payload['state'],json.dumps(payload),key))
                shutil.rmtree(self.root/('.work-'+key), ignore_errors=True)
        for key,expires in checkpoints.items():
            if expires>time.time() and (self.root/('.stage-'+key)).is_dir():
                self._schedule_checkpoint_expiry(key,expires)
            else:self._discard_checkpoint(key)

    @staticmethod
    def _stage_id(key):
        return hashlib.sha256(('render-stage:'+key).encode()).hexdigest()[:32]

    def checkpoint(self,key):
        if not re.fullmatch(r'[a-f0-9]{32}',key):raise ValueError('Invalid render identity')
        with self.r.db() as db:
            row=db.execute('SELECT expires,payload FROM render_checkpoints WHERE job=?',(key,)).fetchone()
        if not row:return None
        def decode(value):
            if set(value)=={'__sample_digest__'}:return bytes.fromhex(value['__sample_digest__'])
            return value
        return {**json.loads(row[1],object_hook=decode),'expires':row[0]}

    def checkpoint_budget(self,key):
        return {}

    def _discard_checkpoint(self,key):
        if not re.fullmatch(r'[a-f0-9]{32}',key):raise ValueError('Invalid render identity')
        stage=self.root/('.stage-'+key)
        if stage.is_symlink():raise ValueError('Unexpected checkpoint link')
        if stage.exists():shutil.rmtree(stage)
        with self.r.db() as db:db.execute('DELETE FROM render_checkpoints WHERE job=?',(key,))
        self._release_output_reservation(self._stage_id(key))
        timer=self._checkpoint_timers.pop(key,None)
        if timer:timer.cancel()

    def _schedule_checkpoint_expiry(self,key,expires):
        old=self._checkpoint_timers.pop(key,None)
        if old:old.cancel()
        def expire():
            with self._lifecycle:
                if key in self.cancellations:return
                try:
                    job=self.status(key)
                    if job['state']=='waiting':
                        self._discard_checkpoint(key)
                        self._save(job,state='failed',error='Checkpoint retention expired')
                except ValueError:pass
        timer=threading.Timer(max(0,expires-time.time()),expire)
        timer.daemon=True;self._checkpoint_timers[key]=timer;timer.start()

    def _output_accounting(self):
        return getattr(getattr(self.r,'native',None),'acquisition',None) if self.ephemeral else None

    @contextmanager
    def destination_export(self,key,review,check,validation=None):
        """Keep only one bounded derivative until its HTTP response finishes."""
        checks=review['checks']
        if (review['job_id']!=key or not checks['independent_stock_interval']
                or not checks.get('sampled_track_fidelity_met',True)):
            raise ValueError('Source fidelity or stock eligibility failed')
        self._admit()
        token=uuid.uuid4().hex
        work=self.root/('.work-'+token)
        try:
            with self.artifact_lease(key,'video') as source:
                artifact=review['artifact']
                if self.status(key)['artifact']!=artifact:
                    raise ValueError('Reviewed artifact changed')
                width,height=artifact['width'],artifact['height']
                path=source
                selected=review.get('selected_stock_interval')
                if selected:
                    limit=self._reserve_output(token)
                    if shutil.disk_usage(self.root).free<limit+4*1024**2:
                        raise ValueError('Insufficient temporary output space')
                    work.mkdir(mode=0o700)
                    path=work/'video.mp4'
                    checked_process(['ffmpeg','-nostdin','-v','error','-xerror','-threads','2','-i',str(source),
                        '-ss',str(selected['timeline_start']/1e6),'-t',str(selected['duration']/1e6),
                        '-map','0:v:0','-an','-map_metadata','-1','-map_chapters','-1',
                        '-c:v','libx264','-threads','2','-preset','veryfast','-crf','18',
                        '-pix_fmt','yuv420p','-fs',str(limit),str(path)],check,timeout=300)
                    if path.stat().st_size>=limit:raise ValueError('Output exceeded reservation')
                elif not checks['aspect_preference_met']:
                    width,height=((1280,720) if review['aspect_preference']=='landscape' else (720,1280))
                    limit=self._reserve_output(token)
                    if shutil.disk_usage(self.root).free<limit+4*1024**2:
                        raise ValueError('Insufficient temporary output space')
                    work.mkdir(mode=0o700)
                    path=work/'video.mp4'
                    vf=(f'scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,'
                        f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1')
                    checked_process(['ffmpeg','-nostdin','-v','error','-xerror','-threads','2','-i',str(source),
                        '-map','0:v:0','-map','0:a:0?','-map_metadata','-1','-map_chapters','-1',
                        '-vf',vf,'-c:v','libx264','-threads','2','-preset','veryfast','-crf','18',
                        '-pix_fmt','yuv420p','-c:a','copy','-fs',str(limit),str(path)],check,timeout=300)
                    if path.stat().st_size>=limit:
                        raise ValueError('Output exceeded reservation')
                result=probe(path,check)
                video=[s for s in result['streams'] if s['codec_type']=='video']
                audio=[s for s in result['streams'] if s['codec_type']=='audio']
                original=result if path==source else probe(source,check)
                duration=(selected['duration'] if selected else artifact['duration_us'])/1e6
                expected_audio=0 if selected else sum(s['codec_type']=='audio' for s in original['streams'])
                if (len(video)!=1 or video[0]['codec_name']!='h264'
                    or (video[0]['width'],video[0]['height'])!=(width,height)
                    or abs(float(video[0]['duration'])-duration)>.06
                    or abs(float(result['format']['duration'])-duration)>.06
                    or len(audio)!=expected_audio
                    or any(s['codec_name']!='aac' or abs(float(s['duration'])-duration)>.06
                           or abs(float(s.get('start_time',0)))>.034 for s in audio)):
                    raise ValueError('Destination media validation failed')
                validate_decode(path,check)
                sha=file_digest(path,check)
                if validation is not None:
                    validation.update(schema_version=1,sha256=sha,bytes=path.stat().st_size,
                        duration_seconds=float(result['format']['duration']),full_decode=True,
                        video={'codec':video[0]['codec_name'],'width':width,'height':height,
                               'pixel_format':video[0].get('pix_fmt')},
                        audio=[{'codec':s['codec_name'],'duration_seconds':float(s['duration'])} for s in audio],
                        original_quality_verified=False,rights_cleared=review.get('rights_cleared',False),
                        publication_authorized=False)
                yield path,sha,width,height
        finally:
            try:
                if work.exists():shutil.rmtree(work)
                self._release_output_reservation(token)
            finally:
                self.lock.release()

    def _reserve_output(self,key,native_local=False):
        accounting=self._output_accounting()
        maximum=(64 if native_local else 256)*1024**2
        if accounting:
            with self.r.db() as db:
                db.execute('BEGIN IMMEDIATE')
                maximum=min(maximum,accounting.read(db)['policy']['temporary_budget_bytes']//4)
                accounting.reserve_buffer(db,key,self.root,maximum*(2 if native_local else 1)+4*1024**2,'render-output')
        return maximum

    def _release_output_reservation(self,key):
        if self._output_accounting():
            with self.r.db() as db:
                db.execute('DELETE FROM render_source_buffers WHERE id=? AND root=?',(key,str(self.root)))

    def _extend_retention(self, key):
        """On access, extend one temporary derivative's bounded review window."""
        if not self.ephemeral:
            return
        with self._retention_lock:
            old = self._retention_timers.pop(key, None)
            if old:
                old.cancel()
            timer = threading.Timer(self.retention_seconds, self._expire_temporary, args=(key,))
            timer.daemon = True
            self._retention_timers[key] = timer
            timer.start()

    def _expire_temporary(self, key):
        with self._retention_lock:
            if self._artifact_leases.get(key):
                self._extend_retention(key)
                return
            try:self.release_temporary(key)
            except ReleaseBusy:
                self._extend_retention(key)

    @contextmanager
    def artifact_lease(self, key, role):
        """Pin a validated artifact for the lifetime of an actual transfer."""
        with self._retention_lock:
            path = self.output(key, role)
            self._artifact_leases[key] = self._artifact_leases.get(key, 0) + 1
        try:
            if role=='video':
                receipt=self.status(key).get('artifact',{})
                if (path.stat().st_size!=receipt.get('bytes') or not receipt.get('sha256')
                        or file_digest(path)!=receipt['sha256']):
                    raise ValueError('Deliverable checksum does not match its receipt')
            yield path
        finally:
            with self._retention_lock:
                count = self._artifact_leases[key] - 1
                if count:
                    self._artifact_leases[key] = count
                else:
                    self._artifact_leases.pop(key)
                    self._extend_retention(key)

    def release_temporary(self, key):
        """Release bytes and persist the receipt under one admitted writer."""
        import sqlite3
        if not self.ephemeral:
            raise ValueError('Only temporary renders may be released')
        if type(key) is not str or not re.fullmatch(r'[a-f0-9]{32}', key):
            raise ValueError('Invalid temporary artifact identity')
        with self._retention_lock:
            if self._artifact_leases.get(key):
                raise ValueError('Temporary artifact is in use')
            path = self.root / key
            if path.is_symlink():raise ValueError('Invalid temporary artifact identity')
            try:
                with self.r.db() as db:
                    db.execute('PRAGMA busy_timeout=1000')
                    # Admit the writer BEFORE touching generated files. Use
                    # the raw durable receipt, not status()'s missing-file view.
                    db.execute('BEGIN IMMEDIATE')
                    row=db.execute('SELECT state,payload FROM render_jobs WHERE id=?',(key,)).fetchone()
                    if not row:raise ValueError('Render job not found')
                    state,raw=row;job=json.loads(raw)
                    if state not in ('completed','failed','cancelled'):
                        raise ValueError('Active render cannot be released; cancel first')
                    if job.get('job_id')!=key or job.get('state')!=state:
                        raise ValueError('Invalid render receipt identity')
                    if path.exists():shutil.rmtree(path)
                    if self._output_accounting():
                        db.execute('DELETE FROM render_source_buffers WHERE id=? AND root=?',(key,str(self.root)))
                    for attr in ('playback_url','download_url','captions_url','metadata_url'):
                        job.pop(attr,None)
                    job.update(media_written=False,artifact_present=False)
                    if 'released_at' not in job:job.update(released_at=time.time(),updated=time.time())
                    db.execute('UPDATE render_jobs SET payload=? WHERE id=?',(json.dumps(job),key))
            except sqlite3.OperationalError as error:
                if getattr(error,'sqlite_errorcode',0)&255 not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):raise
                raise ReleaseBusy('Render receipt busy; retry release') from None
            timer=self._retention_timers.pop(key,None)
            if timer:timer.cancel()
            return {'job_id':key,'released':True,'recipe_retained':True,
                    'requires_new_render_authorization':True}

    def _save(self, job, *, _busy_ms=1000, **changes):
        job.update(changes, updated=time.time())
        with self.r.db() as db:
            # Progress or terminal receipt contention must not strand worker
            # cancellation for SQLite's default thirty-second busy timeout.
            # Initial queue persistence has no worker or source lease yet and
            # can wait longer for an existing background writer to finish.
            db.execute(f'PRAGMA busy_timeout={int(_busy_ms)}')
            db.execute('INSERT OR REPLACE INTO render_jobs VALUES(?,?,?,?)',
                       (job['job_id'], job['revision'], job['state'], json.dumps(job)))

    def status(self, key):
        with self.r.db() as db:
            row = db.execute('SELECT payload FROM render_jobs WHERE id=?', (key,)).fetchone()
        if not row:
            raise ValueError('Render job not found')
        payload = json.loads(row[0])
        if self.ephemeral:
            path = self.root / key / 'video.mp4'
            present = payload.get('state') == 'completed' and path.is_file()
            payload['artifact_present'] = present
            payload['temporary'] = True
            payload['recreatable_from_saved_revision'] = True
            if not present:
                for attr in ('playback_url', 'download_url', 'captions_url', 'metadata_url'):
                    payload.pop(attr, None)
                payload['media_written'] = False
        return payload

    def list_jobs(self, revision, limit=20, offset=0):
        """Private, bounded recall of one saved revision; never admits execution."""
        if not isinstance(revision,str) or not re.fullmatch(r'[a-f0-9]{64}',revision):
            raise ValueError('Exact saved revision required')
        if type(limit) is not int or not 1<=limit<=50 or type(offset) is not int or not 0<=offset<=10000:
            raise ValueError('Invalid render job page')
        with self.r.db() as db:
            rows=db.execute('SELECT id,state,payload FROM render_jobs WHERE revision=? ORDER BY rowid DESC LIMIT ? OFFSET ?',
                            (revision,limit+1,offset)).fetchall()
        jobs=[]
        for key,state,raw in rows[:limit]:
            try:item=json.loads(raw)
            except (TypeError,ValueError):continue
            if not re.fullmatch(r'[a-f0-9]{32}',key) or not isinstance(item,dict) or item.get('job_id')!=key or item.get('revision')!=revision or item.get('state')!=state:continue
            if state not in ('queued','rendering','validating','completed','failed','cancelled'):continue
            # No raw errors, private filesystem paths or stored arbitrary URLs.
            result={k:item.get(k) for k in ('job_id','revision','plan_id','request_id','kind','state','progress','updated','media_written','completion_scope','transport_state','delivery_verified')}
            result['publishing_allowed']=False
            result['artifact_present']=False
            result['temporary']=self.ephemeral
            result['recreatable_from_saved_revision']=self.ephemeral
            if state=='completed':
                try:
                    path=self.output(key,'video')
                    artifact=item.get('artifact',{})
                    result['artifact_present']=path.stat().st_size==artifact.get('bytes')
                except (OSError,ValueError,TypeError,KeyError):pass
                if result['artifact_present']:
                    result['playback_url']=f'/api/media/renders/{key}/files/video'
                    result['download_url']=f'/api/media/renders/{key}/files/video?download=true'
            jobs.append(result)
        return {'revision':revision,'jobs':jobs,'next_offset':offset+limit if len(rows)>limit else None,
                'executor_available':True,'execution_authorized':False,'publishing_allowed':False}

    def _admit(self):
        with self._lifecycle:
            if self._closing:raise ValueError('Render executor is shutting down')
            if not self.lock.acquire(blocking=False):
                raise ValueError('Another render is active; retry when it finishes')

    def _register_worker(self,key,event,task=None):
        with self._lifecycle:
            if self._closing:
                event.set()
                raise RenderCancelled()
            self.cancellations[key]=event
            self._workers[key]=task or threading.current_thread()
            if task is not None:
                self.tasks[key]=task
                task.start()

    def _queue_admitted(self,job,plan,request,event):
        """Release admission even when the SQLite writer is unavailable."""
        import sqlite3
        key=job['job_id']
        saved=False
        try:
            self._save(job,_busy_ms=10000)
            saved=True
            task=threading.Thread(target=self._run,args=(job,plan,request,event),daemon=True)
            self._register_worker(key,event,task)
        except BaseException as error:
            self.cancellations.pop(key,None);self.tasks.pop(key,None);self._workers.pop(key,None)
            try:
                # A failed initial insert has no durable job to cancel.
                if saved:self._save(job,state='cancelled',error='Executor admission interrupted')
            except Exception as cleanup:
                error.add_note('Render admission cleanup failed: '+type(cleanup).__name__)
            finally:
                self.lock.release()
            if (not saved and isinstance(error,sqlite3.OperationalError)
                    and getattr(error,'sqlite_errorcode',0)&255 in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED)):
                raise ValueError('Render admission busy; a fresh execution grant is required') from error
            raise

    def shutdown(self,timeout=10):
        """Stop admission, cancel owned work, and bound worker retirement."""
        if type(timeout) not in (int,float) or not 0<timeout<=30:
            raise ValueError('Shutdown timeout must be within thirty seconds')
        with self._lifecycle:
            self._closing=True
            for event in list(self.cancellations.values()):event.set()
            workers=list(self._workers.values())
        with self._retention_lock:
            for timer in self._retention_timers.values():timer.cancel()
            for timer in self._checkpoint_timers.values():timer.cancel()
        deadline=time.monotonic()+timeout
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(max(0,deadline-time.monotonic()))
        if any(worker.is_alive() for worker in workers) or self.lock.locked():
            raise RuntimeError('Render executor shutdown incomplete; worker cleanup pending')
        return {'clean':True}

    def _check(self, plan, request, cancelled):
        if cancelled.is_set():
            raise RenderCancelled()
        if self._closing:raise ValueError('Render executor is shutting down')
        if self.authorize(plan['plan_id'], request['request_id']) is not True:
            raise PermissionError('Separate render execution authorization required')
        if plan['plan'].get('kind')=='editorial_multitrack_render':
            draft=self.production.get_track_draft(plan['plan']['draft_id'],plan['plan']['composition_revision'])
            current=build_track_render_plan(draft,plan['plan']['output'])
        else:
            current = self.production.render_plan(plan['plan']['composition_revision'])
        if current['plan_id'] != plan['plan_id']:
            raise ValueError('Saved sources or composition changed')

    def submit(self, revision, plan_id, confirmed, mode='source_transfer'):
        if mode not in ('source_transfer','native_local','native_managed') or (mode in ('native_local','native_managed') and not callable(getattr(self,'receive_native_output',None))):
            raise ValueError('Unsupported render execution mode')
        if confirmed is not True:
            raise ValueError('Explicit render confirmation required')
        plan = self.production.render_plan(revision)
        if plan['plan_id'] != plan_id:
            raise ValueError('Saved render plan changed')
        request = build_render_request(plan, plan_id, PROFILE,
                                       'sidecar_vtt' if plan['plan']['captions'] else 'none', True)
        event = threading.Event()
        self._check(plan, request, event)
        with self.r.db() as db:
            completed=db.execute("SELECT payload FROM render_jobs WHERE revision=? AND state='completed' ORDER BY rowid DESC",(revision,)).fetchall()
        for raw in completed:
            previous=json.loads(raw[0])
            if previous['plan_id']==plan_id and previous.get('mode','source_transfer')==mode:
                path=self.root/previous['job_id']/'video.mp4'
                if path.is_file() and file_digest(path,lambda:self._check(plan,request,event))==previous['artifact']['sha256']:return previous
        self._admit()
        key = uuid.uuid4().hex
        job = {'job_id':key, 'revision':revision, 'plan_id':plan_id,
               'request_id':request['request_id'], 'mode':mode, 'state':'queued', 'progress':0.,
               'error':None, 'media_written':False, 'publishing_allowed':False}
        self._queue_admitted(job,plan,request,event)
        return self.status(key)

    def submit_tracks(self, draft_id, revision, plan_id, confirmed, output=None,mode='source_transfer'):
        """Use the existing executor admission, queue, recovery and artifact registry."""
        if mode not in ('source_transfer','native_local','native_managed') or (mode in ('native_local','native_managed') and not callable(getattr(self,'receive_native_output',None))):
            raise ValueError('Unsupported track render execution mode')
        if confirmed is not True:raise ValueError('Explicit render confirmation required')
        draft=self.production.get_track_draft(draft_id,revision)
        plan=build_track_render_plan(draft,output)
        if plan['plan_id']!=plan_id:raise ValueError('Saved track render plan changed')
        request={'request_id':digest({'kind':'multitrack_render_request','plan_id':plan_id})}
        event=threading.Event();self._check(plan,request,event)
        with self.r.db() as db:
            completed=db.execute("SELECT payload FROM render_jobs WHERE revision=? AND state='completed' ORDER BY rowid DESC",(revision,)).fetchall()
        for raw in completed:
            old=json.loads(raw[0]);path=self.root/old['job_id']/'video.mp4'
            if old['plan_id']==plan_id and old.get('mode','source_transfer')==mode and path.is_file() and file_digest(path,lambda:self._check(plan,request,event))==old['artifact']['sha256']:return old
        self._admit()
        key=uuid.uuid4().hex
        job={'job_id':key,'revision':revision,'plan_id':plan_id,'request_id':request['request_id'],'state':'queued','progress':0.,'error':None,'media_written':False,'publishing_allowed':False,'kind':'editorial_multitrack_render','mode':mode}
        self._queue_admitted(job,plan,request,event)
        return self.status(key)

    def cancel(self, key):
        job = self.status(key)
        if job['state']=='waiting':
            with self._lifecycle:
                if key in self.cancellations:raise ValueError('Render is resuming')
                self._discard_checkpoint(key)
                self._save(job,state='cancelled',error='Render cancelled')
            return self.status(key)
        if job['state'] in ('queued','rendering','validating'):
            event = self.cancellations.get(key)
            if event:
                event.set()
        return self.status(key)

    def resume(self,key,plan_id,confirmed):
        if confirmed is not True:raise ValueError('Explicit resume confirmation required')
        job=self.status(key);saved=self.checkpoint(key)
        if (job['state']!='waiting' or not saved or saved['expires']<=time.time()
                or job['plan_id']!=plan_id or saved['plan_id']!=plan_id):
            raise ValueError('Current retained checkpoint required')
        if (job.get('retry_at') or 0)>time.time():raise ValueError('Rolling quota retry time has not arrived')
        if saved.get('draft_id'):
            draft=self.production.get_track_draft(saved['draft_id'],job['revision'])
            plan=build_track_render_plan(draft,saved['output'])
            request={'request_id':digest({'kind':'multitrack_render_request','plan_id':plan_id})}
        else:
            plan=self.production.render_plan(job['revision'])
            request=build_render_request(plan,plan_id,PROFILE,'sidecar_vtt' if plan['plan']['captions'] else 'none',True)
        if plan['plan_id']!=plan_id:raise ValueError('Checkpoint plan changed')
        event=threading.Event();self._check(plan,request,event)
        with self._lifecycle:
            self._admit()
            timer=self._checkpoint_timers.pop(key,None)
            if timer:timer.cancel()
            job.update(state='queued',error=None,retry_at=None)
            self._queue_admitted(job,plan,request,event)
        return self.status(key)

    def output(self, key, role):
        job = self.status(key)
        if job['state'] != 'completed' or role not in ('video','captions','metadata'):
            raise ValueError('Completed deliverable unavailable')
        filename = {'video':'video.mp4','captions':'captions.vtt','metadata':'deliverable.json'}[role]
        path = (self.root/key/filename).resolve(strict=True)
        if not path.is_relative_to(self.root/key) or not path.is_file():
            raise ValueError('Deliverable unavailable')
        if self.ephemeral:
            self._extend_retention(key)
        return path

    def _pump_fragments(self, process, sink, check, deadline, maximum):
        """Stream bounded FFmpeg binary output with consumer-driven backpressure.

        The sink is a synchronous callback: FFmpeg cannot outrun a slow sink
        because reads resume only after that callback returns. No media is
        retained by this pump. Callers own their destination and rollback.
        """
        import selectors
        if not callable(sink) or not callable(check):
            raise ValueError('Fragment sink and authority check required')
        if type(maximum) is not int or maximum <= 0:
            raise ValueError('Positive fragment capacity required')
        digest = hashlib.sha256()
        total = 0
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                check()
                if time.monotonic() > deadline:
                    raise TimeoutError('Fragment encoding exceeded bounded runtime')
                if not selector.select(.1):
                    if process.poll() is not None:
                        # stdout can still contain buffered bytes after exit.
                        continue
                    continue
                block = os.read(process.stdout.fileno(), 65536)
                if not block:
                    break
                if total + len(block) > maximum:
                    raise ValueError('Fragment output exceeded admitted capacity')
                check()
                sink(block)
                digest.update(block)
                total += len(block)
        check()
        if process.wait(timeout=3):
            raise ValueError('Fragment encoding failed')
        return {'sha256':digest.hexdigest(),'bytes':total}

    def _render_fragmented(self, command, sink, check, *, maximum_bytes, deadline):
        """Execute the existing FFmpeg filter graph as fragmented MP4 on pipe:1.

        An already-authorized caller supplies the exact command up to muxer
        output arguments. This method does not grant acquisition or delivery
        authority and never creates a durable media representation.
        """
        if not command or command[0] != 'ffmpeg':
            raise ValueError('FFmpeg command required')
        check()
        # The empty initial moov cannot carry the normal edit list that
        # compensates for H.264 decode reordering. Avoid that offset for
        # pipe delivery rather than weakening the decoded timing checks.
        arguments = [*command, '-bf', '0', '-movflags',
                     '+empty_moov+default_base_moof+frag_keyframe',
                     '-f', 'mp4', 'pipe:1']
        # A small stderr pipe can deadlock FFmpeg even when stdout is drained.
        # Keep stderr bounded and off the filesystem; the caller receives only
        # the sanitized failure classification.
        process = subprocess.Popen(arguments, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
        try:
            result = self._pump_fragments(process, sink, check, deadline,
                                          maximum_bytes)
            return {**result, 'container':'fragmented_mp4'}
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            process.stdout.close()

    def stream_saved(self, revision, plan_id, confirmed, sink, *, maximum_bytes=268435456, _job_id=None, cancel_event=None, alignment_review=False):
        """Deliver a saved, operator-confirmed revision through the existing FFmpeg graph.

        The one-job mutex protects production renders, and the same scoped
        resolver supplies revision-bound source leases. Stream receipts persist
        without retaining generated video. External destinations require their
        own explicit authorization; sink is an already-approved consumer.
        """
        if confirmed is not True:
            raise ValueError('Explicit render confirmation required')
        if type(maximum_bytes) is not int or not 1 <= maximum_bytes <= 268435456:
            raise ValueError('Invalid streaming byte limit')
        if not callable(sink):
            raise ValueError('Streaming sink required')
        plan = self.production.render_plan(revision)
        if plan['plan_id'] != plan_id:
            raise ValueError('Saved render plan changed')
        if alignment_review is True:alignment_review_segments(plan['plan'])
        elif alignment_review is not False:raise ValueError('Invalid alignment review option')
        request = build_render_request(plan, plan_id, PROFILE,
            'sidecar_vtt' if plan['plan']['captions'] else 'none', True)
        cancelled = cancel_event if cancel_event is not None else threading.Event()
        self._check(plan, request, cancelled)
        self._admit()
        job_id = _job_id or uuid.uuid4().hex
        if (type(job_id) is not str or not re.fullmatch(r'[a-f0-9]{32}',job_id)):
            self.lock.release()
            raise ValueError('Invalid authorized render identity')
        job = {'job_id':job_id,'revision':revision,'plan_id':plan_id,
               'request_id':request['request_id'],'state':'queued','progress':0.0,
               'error':None,'media_written':False,'publishing_allowed':False,
               'kind':'fragmented_stream','alignment_review_requested':alignment_review}
        try:
            self._register_worker(job_id,cancelled)
            self._save(job, state='rendering')
            # Reuse the exact source/command derivation from _run below; it has
            # no duplicate authorization or media-acquisition implementation.
            return self._stream_job(job, plan, request, cancelled, sink, maximum_bytes)
        finally:
            self.cancellations.pop(job_id, None)
            self._workers.pop(job_id,None)
            self.lock.release()

    def record_stream_transport(self, job_id, state):
        """Record server transport outcome, never assert client delivery/playback."""
        if state not in ('sent','interrupted'):
            raise ValueError('Invalid review transport outcome')
        job=self.status(job_id)
        if job.get('kind')!='fragmented_stream':
            raise ValueError('Review stream receipt required')
        self._save(job,transport_state=state,delivery_verified=False)

    def _stream_job(self, job, preflight, request, cancelled, sink, maximum_bytes):
        """Source-bound streaming executes in the exact existing render admission."""
        key = job['job_id']
        sources = ExitStack()
        check=lambda:self._check(preflight,request,cancelled)
        try:
            self._check(preflight,request,cancelled)
            plan=preflight['plan']
            segments=plan['segments']
            all_segments=segments+plan.get('dialogue_segments',[])
            inputs=[];infos=[];hashes={};resolved={}
            for segment in all_segments:
                source=segment['source']
                identity=(source['asset_id'],source['revision'])
                if identity not in resolved:
                    self._check(preflight,request,cancelled)
                    if self.resolve_scoped is None:
                        representation=self.resolve(dict(source))
                    else:
                        intervals=tuple(sorted({(s['source_interval']['start'],s['source_interval']['end'])
                            for s in all_segments if s['source']==source}))
                        scope=MappingProxyType({'job_id':key,
                            'composition_revision':job['revision'],
                            'plan_id':preflight['plan_id'],
                            'request_id':request['request_id'],
                            'asset_id':source['asset_id'],
                            'revision':source['revision'],
                            'intervals_us':intervals})
                        representation=self.resolve_scoped(scope,
                            lambda:self._check(preflight,request,cancelled))
                        if (isinstance(representation,(str,os.PathLike))
                                or not isinstance(representation,AbstractContextManager)):
                            raise ValueError('Scoped source resolver must supply a managed lease')
                    if not isinstance(representation,(str,os.PathLike)) and isinstance(representation,AbstractContextManager):
                        representation=sources.enter_context(representation)
                    self._check(preflight,request,cancelled)
                    path=Path(representation).resolve(strict=True)
                    if not path.is_file():
                        raise ValueError('Source representation unavailable')
                    resolved[identity]=(path,probe(path,check),file_digest(path,check))
                path,info,source_hash=resolved[identity]
                if segment.get('expected_source_sha256',source_hash)!=source_hash:
                    raise ValueError('Source content differs from verified alignment receipt')
                videos=[v for v in info['streams'] if v['codec_type']=='video']
                if len(videos)!=1 or float(info['format']['duration'])*1000000+1<segment['source_interval']['end']:
                    raise ValueError('Source interval exceeds validated video duration')
                inputs.append(path);infos.append(info);hashes[identity]=(path,source_hash)
            self._check(preflight,request,cancelled)
            alignment=review_waveforms(plan,resolved,check) if job.get('alignment_review_requested') else None
            command=encoding_command(plan,inputs,infos)
            deadline=time.monotonic()+max(120,plan['duration']/1000000*10)
            def check():
                if cancelled.is_set():
                    raise RenderCancelled()
                if self.authorize(preflight['plan_id'],request['request_id']) is not True:
                    raise PermissionError('Separate streaming execution authorization required')
            receipt=self._render_fragmented(command,sink,check,maximum_bytes=maximum_bytes,deadline=deadline)
            self._check(preflight,request,cancelled)
            for path,expected in hashes.values():
                if file_digest(path,check)!=expected:
                    raise ValueError('Source content changed during streaming')
            sources.close()
            self._check(preflight,request,cancelled)
            self._save(job,state='completed',progress=1.,artifact=receipt,
                       temporary=True,media_written=False,
                       completion_scope='encoder_output',delivery_verified=False,
                       **({'audio_alignment':alignment} if alignment is not None else {}),
                       recreatable_from_saved_revision=True)
            return self.status(key)
        except RenderCancelled:
            self._save(job,state='cancelled',error='Streaming cancelled')
            raise
        except Exception as error:
            self._save(job,state='failed',error=str(error)[:2000])
            raise
        finally:
            try:sources.close()
            except Exception:
                self._save(job,state='failed',error='Source lease cleanup failed')
                raise

    @contextmanager
    def _stage_incremental(self,job,preflight,request,check):
        plan=preflight['plan'];flat=plan.get('kind')!='editorial_multitrack_render'
        picture=plan['segments']
        audio=picture if flat and plan['audio']=='preserve' else plan.get('dialogue_segments',[])
        segments=picture+audio;key=job['job_id']
        durable=bool(re.fullmatch(r'[a-f0-9]{32}',key) and self.checkpoint_budget(key))
        stage_id=self._stage_id(key) if durable else uuid.uuid4().hex
        stage=self.root/(('.stage-'+key) if durable else ('.work-'+stage_id))
        accounting=self._output_accounting();scratch=96*1024**2
        saved=self.checkpoint(key) if durable else None
        current_limit=min(256*1024**2,accounting.status()['policy']['temporary_budget_bytes']//4) if accounting else 256*1024**2
        output_limit=saved.get('output_limit',current_limit) if saved else current_limit
        if type(output_limit) is not int or not 0<output_limit<=current_limit:
            raise ValueError('Checkpoint exceeds current output capacity')
        reservation=output_limit+scratch
        created=reserved=preserve=False;close_pipe=None
        try:
            if stage.is_symlink() or stage.exists() and not saved:raise ValueError('Scoped staging workspace already exists')
            if saved and (saved.get('assembly_version')!=1 or saved['expires']<=time.time()
                          or saved['plan_id']!=preflight['plan_id'] or saved['request_id']!=request['request_id']
                          or saved['revision']!=job['revision']):raise ValueError('Render checkpoint expired or changed')
            if saved:
                if not stage.is_dir():raise ValueError('Render checkpoint storage unavailable')
                created=reserved=True
                if accounting:
                    with self.r.db() as db:
                        row=db.execute('SELECT reserved,root FROM render_source_buffers WHERE id=?',(stage_id,)).fetchone()
                    if not row or tuple(row)!=(reservation,str(self.root)):raise ValueError('Render checkpoint reservation unavailable')
            else:
                if accounting:
                    with self.r.db() as db:
                        db.execute('BEGIN IMMEDIATE');accounting.reserve_buffer(db,stage_id,self.root,reservation,'render-assembly')
                    reserved=True
                stage.mkdir(mode=0o700);created=True
            video=stage/'video.h264';sound=stage/'audio.aac'
            allowed={'video.h264','audio.aac','carry-0.pcm','carry-1.pcm'}
            offsets={};picture_checks={};done=set();hashes={};rows={};carry=b'';preroll=b'';slot=0
            if saved:
                offsets=saved['offsets'];done=set(saved['done'])
                hashes={(a,r):(None,h) for a,r,h in saved['sources']}
                rows=saved['rows'];picture_checks=saved['picture_checks'];slot=saved['carry_slot']
                if slot not in (0,1):raise ValueError('Invalid audio checkpoint')
                for path,label in ((video,'video'),(sound,'audio')):
                    size=saved[label+'_size']
                    if path.is_symlink() or not path.is_file() or path.stat().st_size<size:raise ValueError('Encoded checkpoint truncated')
                    with path.open('r+b') as f:f.truncate(size)
                    if file_digest(path,check)!=saved[label+'_sha']:raise ValueError('Encoded checkpoint content changed')
                cp=stage/('carry-'+str(slot)+'.pcm')
                if cp.is_symlink() or not cp.is_file() or cp.stat().st_size>=49152:raise ValueError('Invalid audio checkpoint')
                raw=cp.read_bytes();split=saved.get('preroll_size',0)
                if split not in (0,8192,16384,24576) or len(raw)-split>=24576:raise ValueError('Invalid audio checkpoint')
                preroll,carry=raw[:split],raw[split:]
                if hashlib.sha256(raw).hexdigest()!=saved['carry_sha']:raise ValueError('Audio checkpoint changed')
            else:
                video.touch();sound.touch();(stage/'carry-0.pcm').touch()
            video_hash=hashlib.sha256();audio_hash=hashlib.sha256()
            if saved:
                for path,hasher in ((video,video_hash),(sound,audio_hash)):
                    with path.open('rb') as f:
                        for block in iter(lambda:f.read(1024*1024),b''):check();hasher.update(block)
            for entry in stage.iterdir():
                import stat
                if entry.name=='video.pipe' and stat.S_ISFIFO(entry.lstat().st_mode):
                    entry.unlink();continue
                if entry.is_symlink() or not entry.is_file():raise ValueError('Unexpected assembly artifact')
                if entry.name not in allowed:
                    if entry.name not in ('part.mp4','part.pcm','part.aac','clean.aac','video.pipe'):
                        raise ValueError('Unexpected assembly artifact')
                    entry.unlink()
            fidelity=IncrementalFidelity(plan,rows,picture_checks)
            identities={}
            for i,s in enumerate(segments):
                ident=(s['source']['asset_id'],s['source']['revision'])
                identities.setdefault(ident,[]).append(i)
            expires=saved['expires'] if saved else time.time()+3600
            def save():
                nonlocal slot
                if not durable:return
                slot=1-slot
                cp=stage/('carry-'+str(slot)+'.pcm')
                cp.write_bytes(preroll+carry)
                for path in (video,sound,cp):
                    with path.open('rb') as f:os.fsync(f.fileno())
                complete=[list(ident) for ident,indices in identities.items() if set(indices)<=done]
                payload={'assembly_version':1,'output_limit':output_limit,'plan_id':preflight['plan_id'],'request_id':request['request_id'],
                    'revision':job['revision'],'draft_id':plan.get('draft_id'),'output':plan['output'],
                    'completed':complete,'done':sorted(done),'offsets':offsets,'rows':fidelity.rows,
                    'picture_checks':picture_checks,
                    'sources':[(a,r,h) for (a,r),(_,h) in hashes.items()],
                    'video_size':video.stat().st_size,'audio_size':sound.stat().st_size,
                    'video_sha':video_hash.hexdigest(),'audio_sha':audio_hash.hexdigest(),
                    'carry_slot':slot,'preroll_size':len(preroll),
                    'carry_sha':hashlib.sha256(preroll+carry).hexdigest(),**self.checkpoint_budget(key)}
                with self.r.db() as db:db.execute('INSERT OR REPLACE INTO render_checkpoints VALUES(?,?,?)',
                    (key,expires,json.dumps(payload,separators=(',',':'))))
            def encode_audio(pcm,count,dest,preroll_frames=0,commit=None):
                if not count:return None
                first=sound.stat().st_size==0
                if commit is None:commit=count
                # The ADTS encoder and the cleaned packet copy coexist with
                # PCM. Bound their combined scratch space before encoding.
                limit=(scratch-2*49152-pcm.stat().st_size)//2-65536
                if limit<=0:raise ValueError('Audio interval exceeds scratch capacity')
                checked_process(['ffmpeg','-v','error','-xerror','-nostdin','-f','f32le','-ar','48000','-ac','2',
                    '-i',str(pcm),'-c:a','aac','-b:a','192k','-aac_pns','0','-fs',str(limit),
                    '-f','adts','-y',str(dest)],check,timeout=120)
                packets=iter(adts_frames(dest))
                # Discard encoder delay and the preceding PCM frame used to
                # restore the AAC overlap state at this checkpoint.
                for _ in range(0 if first else 1+preroll_frames):next(packets,None)
                clean=stage/'clean.aac';n=0
                with clean.open('wb') as f:
                    for packet in packets:f.write(packet);n+=1
                if n!=count+int(first):raise ValueError('Unexpected AAC frame count')
                if commit:
                    length=0
                    for j,packet in enumerate(adts_frames(clean)):
                        if j>=commit+int(first):break
                        length+=len(packet)
                    if video.stat().st_size+sound.stat().st_size+length>output_limit:
                        raise ValueError('Encoded output capacity exceeded')
                    append_file(clean,sound,check,length=length,digest=audio_hash)
                dest.unlink()
                return clean
            save() if not saved else None
            while len(done)<len(segments):
                check()
                next_audio=next((i for i in range(len(picture),len(segments)) if i not in done),None)
                first=next_audio if next_audio is not None else next(i for i in range(len(picture)) if i not in done)
                s=segments[first];ident=(s['source']['asset_id'],s['source']['revision'])
                todo=[i for i in identities[ident] if i<len(picture) and i not in done]
                if next_audio is not None:
                    i=next_audio
                    while i<len(segments) and i in identities[ident] and i not in done:todo.append(i);i+=1
                intervals=tuple(sorted({(segments[i]['source_interval']['start'],segments[i]['source_interval']['end']) for i in identities[ident]}))
                scope=MappingProxyType({'job_id':key,'composition_revision':job['revision'],'plan_id':preflight['plan_id'],
                    'request_id':request['request_id'],'asset_id':ident[0],'revision':ident[1],'intervals_us':intervals})
                with self.resolve_scoped(scope,check) as original:
                    original=Path(original).resolve(strict=True);info=probe(original,check);sha=file_digest(original,check)
                    if ident in hashes and hashes[ident][1]!=sha:raise ValueError('Source content changed during staging')
                    if len([x for x in info['streams'] if x['codec_type']=='video'])!=1:raise ValueError('Exactly one source video stream required')
                    duration=float(info['format']['duration'])
                    for i in todo:
                        segment=segments[i];start=segment['source_interval']['start']
                        if segment.get('expected_source_sha256',sha)!=sha or duration*1e6+1<segment['source_interval']['end']:
                            raise ValueError('Source interval or content changed')
                        if i<len(picture):
                            part=stage/'part.mp4';previous=(segment['timeline_start']*30+500000)//1000000
                            graph,boundary=picture_filter(0,segment,plan['output']['width'],plan['output']['height'],previous)
                            checked_process(['ffmpeg','-v','error','-xerror','-nostdin','-threads','2','-i',str(original),
                                '-filter_complex_threads','1','-filter_complex',graph,'-map','[v0]','-an','-c:v','libx264',
                                '-preset','veryfast','-threads','2','-bf','0','-g','60','-keyint_min','60','-sc_threshold','0',
                                '-pix_fmt','yuv420p','-r','30','-fs',str(scratch-2*49152-65536),'-y',str(part)],check,timeout=120)
                            if part.stat().st_size>scratch-2*49152:raise ValueError('Picture interval exceeds scratch capacity')
                            measured=json.loads(checked_process(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
                                '-show_entries','stream=nb_read_frames,width,height','-of','json',str(part)],check,timeout=30,maximum_output=65536))['streams']
                            if len(measured)!=1 or int(measured[0].get('nb_read_frames',0))!=boundary-previous:
                                raise ValueError('Encoded picture interval incomplete')
                            h=hashlib.sha256();count=0
                            for frame in frame_hashes(part,check):h.update(frame);count+=1
                            if count!=boundary-previous:raise ValueError('Encoded picture frame count changed')
                            picture_checks[str(i)]=[count,h.hexdigest()]
                            if not flat:fidelity.part(i,segment,'picture',original,sha,part,check)
                            offset=video.stat().st_size
                            size=capture_file(['ffmpeg','-v','error','-xerror','-nostdin','-i',str(part),'-map','0:v:0',
                                '-c','copy','-bsf:v','h264_mp4toannexb','-f','h264','pipe:1'],video,
                                output_limit-offset-sound.stat().st_size,check,append=True,digest=video_hash)
                            offsets[str(i)]=[offset,size];part.unlink()
                        else:
                            if i!=len(picture)+sum(j in done for j in range(len(picture),len(segments))):
                                raise ValueError('Audio assembly must follow timeline order')
                            n=((segment['timeline_start']+segment['duration'])*48000+500000)//1000000-(segment['timeline_start']*48000+500000)//1000000
                            if n*8+len(carry)>scratch-4*1024**2:raise ValueError('Audio interval exceeds scratch capacity')
                            pcm=stage/'part.pcm';pcm.write_bytes(preroll+carry)
                            carry_samples=len(carry)//8;preframes=len(preroll)//8192
                            has_audio=len([x for x in info['streams'] if x['codec_type']=='audio'])
                            if has_audio!=1 and not (flat and has_audio==0):raise ValueError('Dialogue requires exactly one measured audio stream')
                            cmd=['ffmpeg','-v','error','-xerror','-nostdin']
                            if has_audio:cmd+=['-ss',f'{start/1e6:.6f}','-i',str(original),'-map','0:a:0']
                            else:cmd+=['-f','lavfi','-i','anullsrc=r=48000:cl=stereo']
                            cmd+=['-vn','-af',f'aresample=48000,aformat=channel_layouts=stereo,apad,atrim=end_sample={n}',
                                  '-ac','2','-ar','48000','-f','f32le','pipe:1']
                            size=capture_file(cmd,pcm,n*8,check,append=True)
                            if size!=n*8:raise ValueError('Audio interval incomplete')
                            total=carry_samples+n;frames=total//1024
                            # Keep two future AAC frames uncommitted so the
                            # encoder has real lookahead at every splice.
                            commit=max(0,frames-2)
                            with pcm.open('r+b') as f:
                                end=(preframes+commit)*8192
                                f.seek(end);carry=f.read()
                                if commit:
                                    f.seek(max(0,end-3*8192));preroll=f.read(min(end,3*8192))
                                f.truncate((preframes+frames)*8192)
                            first_audio=sound.stat().st_size==0
                            part=stage/'part.aac';clean=encode_audio(pcm,frames,part,preframes,commit)
                            if not flat:
                                # The sample lies inside this interval except for
                                # at most one AAC frame retained for the next cut.
                                fidelity.part(i,segment,'dialogue',original,sha,clean or pcm,check,
                                              audio_offset=round((carry_samples+(1024 if first_audio else 0))*1000000/48000))
                            if clean:clean.unlink()
                            pcm.unlink()
                        done.add(i)
                    if file_digest(original,check)!=sha:raise ValueError('Source content changed during staging')
                    hashes[ident]=(None,sha)
                check()
                if video.stat().st_size+sound.stat().st_size>output_limit:raise ValueError('Encoded output capacity exceeded')
                save()
            if carry:
                pcm=stage/'part.pcm';padding=(-len(carry))%8192
                pcm.write_bytes(preroll+carry+b'\0'*padding)
                clean=encode_audio(pcm,(len(carry)+padding)//8192,stage/'part.aac',len(preroll)//8192)
                clean.unlink();pcm.unlink()
            if video.stat().st_size+sound.stat().st_size>output_limit:raise ValueError('Encoded output capacity exceeded')
            fd,close_pipe=video_pipe(video,offsets,range(len(picture)),check)
            command=['ffmpeg','-hide_banner','-nostdin','-loglevel','error','-fflags','+genpts',
                     '-r','30','-f','h264','-i','pipe:'+str(fd)]
            if audio:command+=['-ss','0.021333','-f','aac','-i',str(sound)]
            command+=['-map','0:v:0','-c:v','copy']
            if audio:command+=['-map','1:a:0','-c:a','copy','-bsf:a','aac_adtstoasc']
            else:command+=['-an']
            yield command,hashes,{video:file_digest(video,check),sound:file_digest(sound,check)},fidelity
        except RenderDeferred as deferred:
            if deferred.reason!='grant_expired':check()
            preserve=durable and created
            raise
        finally:
            import sys
            try:
                if close_pipe:close_pipe(strict=sys.exc_info()[0] is None)
            finally:
                if created and not preserve and stage.exists():shutil.rmtree(stage)
                if durable and not preserve:
                    with self.r.db() as db:db.execute('DELETE FROM render_checkpoints WHERE job=?',(key,))
                if reserved and not preserve and not stage.exists():self._release_output_reservation(stage_id)

    @contextmanager
    def _stage_scoped_tracks(self, job, preflight, request, check):
        saved=self.checkpoint(job['job_id']) if self.checkpoint_budget(job['job_id']) else None
        plan=preflight['plan']
        audio=(plan['segments'] if plan.get('kind')!='editorial_multitrack_render' and plan['audio']=='preserve'
               else plan.get('dialogue_segments',[]))
        runs=[]
        for segment in audio:
            identity=(segment['source']['asset_id'],segment['source']['revision'])
            if not runs or runs[-1]!=identity:runs.append(identity)
        # A managed grant permits one acquisition per exact source. A source
        # revisited later on the audio track cannot be reacquired to maintain
        # encoder order. Keep the existing bounded staging path for that case.
        ordered_audio=len(runs)==len(set(runs))
        if (not saved or saved.get('assembly_version')==1) and ordered_audio:
            with self._stage_incremental(job,preflight,request,check) as result:yield result
            return
        # Resume checkpoints made before incremental assembly using their
        # original format until their bounded retention expires.
        with self._stage_legacy_tracks(job,preflight,request,check) as result:yield result

    @contextmanager
    def _stage_legacy_tracks(self, job, preflight, request, check):
        """Normalize exact authorized intervals before releasing each original.

        The stage is private and accounted in the existing buffer ledger. Keep
        original content hashes in lineage; staged bytes are never source receipts.
        """
        plan=preflight['plan']
        flat=plan.get('kind')!='editorial_multitrack_render'
        picture=plan['segments']
        # Flat compositions preserve each source's audio, including silence
        # where that source has no audio stream.
        dialogue=picture if flat and plan['audio']=='preserve' else plan.get('dialogue_segments',[])
        segments=picture+dialogue;width=plan['output']['width'];height=plan['output']['height']
        key=job['job_id']
        # Only managed jobs have a durable cumulative authorization ledger
        # and an explicit resume contract. Other renders keep transient stages.
        durable=bool(re.fullmatch(r'[a-f0-9]{32}',key) and self.checkpoint_budget(key))
        stage_id=self._stage_id(key) if durable else uuid.uuid4().hex
        stage=self.root/(('.stage-'+key) if durable else ('.work-'+stage_id))
        budget=96*1024**2;accounting=self._output_accounting()
        paths={};hashes={};staged_hashes={};fidelity=None;sample_spool=None;picture_checks={}
        preserve=False;completed=set();close_pipe=None
        identities={}
        for index,segment in enumerate(segments):
            source=segment['source'];identity=(source['asset_id'],source['revision'])
            identities.setdefault(identity,[]).append((index,segment))
        # Reserve before creating the stage: a rejected admission must not
        # leave unaccounted temporary storage behind. Keep the existing 96 MiB
        # safety ceiling until measured interval working sets justify a change.
        reserved=False;created=False
        try:
            saved=self.checkpoint(key) if durable else None
            # Existing checkpoints retain their original lossless format.
            # New reordered tracks retain final picture essence and lossless
            # floating point dialogue, all within the same stage reservation.
            packed=not saved or saved.get('packed',False)
            if stage.is_symlink() or stage.exists() and not saved:
                raise ValueError('Scoped staging workspace already exists')
            if saved and stage.is_dir():
                created=True;reserved=True
            if saved and (saved['expires']<=time.time() or saved['plan_id']!=preflight['plan_id']
                          or saved['request_id']!=request['request_id'] or saved['revision']!=job['revision']):
                raise ValueError('Render checkpoint expired or changed')
            if accounting and not saved:
                with self.r.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    accounting.reserve_buffer(db,stage_id,self.root,budget,'render-stage')
                reserved=True
            if saved:
                if not stage.is_dir():raise ValueError('Render checkpoint storage unavailable')
                if accounting:
                    with self.r.db() as db:
                        row=db.execute('SELECT reserved,root FROM render_source_buffers WHERE id=?',(stage_id,)).fetchone()
                    if not row or tuple(row)!=(budget,str(self.root)):
                        raise ValueError('Render checkpoint reservation unavailable')
                reserved=True
            else:stage.mkdir(mode=0o700)
            created=True
            # Keep source samples on the same bounded, accounted stage instead
            # of retaining one decoded frame set per interval in memory.
            spool_path=stage/'fidelity.bin'
            if spool_path.is_symlink():raise ValueError('Unexpected fidelity stage link')
            sample_spool=spool_path.open('r+b' if saved else 'w+b')
            if not flat:
                fidelity=ScopedTrackFidelity(plan,spool=sample_spool,stage=stage,budget=budget)
            if saved:
                if sample_spool.seek(0,2)<saved['spool_size']:raise ValueError('Fidelity checkpoint truncated')
                sample_spool.truncate(saved['spool_size']);sample_spool.seek(saved['spool_size'])
                allowed={'fidelity.bin'}
                for index,name,sha in saved['files']:
                    if not re.fullmatch(r'[0-9]+[.](mkv|wav|h264|wv)',name):raise ValueError('Invalid checkpoint file')
                    path=stage/name
                    if path.is_symlink() or not path.is_file() or file_digest(path,check)!=sha:
                        raise ValueError('Checkpoint stage content changed')
                    paths[index]=path;staged_hashes[path]=sha;allowed.add(name)
                for entry in stage.iterdir():
                    if entry.name not in allowed:
                        if entry.is_symlink() or not entry.is_file() or not re.fullmatch(r'(?:[0-9]+[.](?:mkv|wav|h264|wv)|(?:picture|dialogue)[.]ffconcat)',entry.name):
                            raise ValueError('Unexpected checkpoint artifact')
                        entry.unlink()
                if sum(p.stat().st_size for p in stage.iterdir())>budget:raise ValueError('Checkpoint exceeds stage budget')
                completed={tuple(x) for x in saved['completed']}
                hashes={(a,r):(None,h) for a,r,h in saved['sources']}
                picture_checks.update(saved.get('picture_checks',{}))
                if not completed.issubset(identities):raise ValueError('Checkpoint source identity changed')
                if fidelity:fidelity.samples={int(i):v for i,v in saved['samples'].items()}
            if packed:
                if flat:fidelity=IncrementalFidelity(plan,picture_checks=picture_checks)
                else:fidelity.picture_checks=picture_checks
            expires=saved['expires'] if saved else time.time()+3600
            def save_checkpoint():
                if not durable:return
                sample_spool.flush();os.fsync(sample_spool.fileno())
                for path in staged_hashes:
                    with path.open('rb') as f:os.fsync(f.fileno())
                payload={'packed':packed,'picture_checks':picture_checks,'plan_id':preflight['plan_id'],'request_id':request['request_id'],
                    'revision':job['revision'],'draft_id':plan.get('draft_id'),'output':plan['output'],
                    'completed':list(completed),'sources':[(a,r,h) for (a,r),(_,h) in hashes.items()],
                    'files':[(i,p.name,staged_hashes[p]) for i,p in paths.items()],
                    'spool_size':sample_spool.tell(),'samples':fidelity.samples if fidelity and not flat else {},
                    **self.checkpoint_budget(key)}
                def encode(value):
                    if isinstance(value,bytes):return {'__sample_digest__':value.hex()}
                    raise TypeError('Invalid checkpoint value')
                raw=json.dumps(payload,default=encode,separators=(',',':'))
                with self.r.db() as db:
                    db.execute('INSERT OR REPLACE INTO render_checkpoints VALUES(?,?,?)',(key,expires,raw))
            save_checkpoint()
            for identity,items in identities.items():
                if identity in completed:continue
                check()
                intervals=tuple(sorted({(s['source_interval']['start'],s['source_interval']['end']) for _,s in items}))
                scope=MappingProxyType({'job_id':job['job_id'],'composition_revision':job['revision'],
                    'plan_id':preflight['plan_id'],'request_id':request['request_id'],
                    'asset_id':identity[0],'revision':identity[1],'intervals_us':intervals})
                representation=self.resolve_scoped(scope,check)
                if not isinstance(representation,AbstractContextManager):
                    raise ValueError('Scoped source resolver must supply a managed lease')
                with representation as source_path:
                    check();original=Path(source_path).resolve(strict=True)
                    info=probe(original,check);sha=file_digest(original,check)
                    if len([x for x in info['streams'] if x['codec_type']=='video'])!=1:
                        raise ValueError('Exactly one source video stream required')
                    duration=float(info['format']['duration'])
                    for index,segment in items:
                        if segment.get('expected_source_sha256',sha)!=sha:
                            raise ValueError('Source content differs from verified alignment receipt')
                        if duration*1000000+1<segment['source_interval']['end']:
                            raise ValueError('Source interval exceeds measured duration')
                        if fidelity and not flat:
                            fidelity.collect(index,segment,'picture' if index<len(picture) else 'dialogue',original,sha,check)
                        # Count only regular staged artifacts; reject directory or
                        # symlink substitution before sizing the remaining budget.
                        staged_bytes=0
                        for entry in stage.iterdir():
                            if entry.is_symlink() or not entry.is_file():
                                raise ValueError('Unexpected scoped staging artifact')
                            staged_bytes+=entry.stat().st_size
                        remaining=budget-staged_bytes
                        if remaining<=0:raise ValueError('Bounded interval staging capacity exhausted')
                        command=['ffmpeg','-v','error','-xerror','-nostdin','-threads','2','-i',str(original)]
                        if index<len(picture):
                            previous=(segment['timeline_start']*30+500000)//1000000
                            graph,boundary=picture_filter(0,segment,width,height,previous)
                            target=stage/(str(index)+('.h264' if packed else '.mkv'))
                            command+=['-filter_complex_threads','1','-filter_complex',graph,'-map','[v0]','-an']
                            command+=( ['-c:v','libx264','-preset','veryfast','-threads','2','-bf','0',
                                        '-g','60','-keyint_min','60','-sc_threshold','0','-pix_fmt','yuv420p',
                                        '-r','30','-f','h264'] if packed else
                                       ['-c:v','libx264','-preset','ultrafast','-crf','0','-threads','2','-pix_fmt','yuv420p'])
                        else:
                            audio_count=len([x for x in info['streams'] if x['codec_type']=='audio'])
                            if (not flat and audio_count!=1) or (flat and audio_count>1):
                                raise ValueError('Dialogue requires exactly one measured audio stream')
                            target=stage/(str(index)+('.wv' if packed else '.wav'))
                            start=segment['source_interval']['start']/1000000;length=segment['duration']/1000000
                            if flat and not audio_count:
                                command=['ffmpeg','-v','error','-xerror','-nostdin','-f','lavfi','-i','anullsrc=r=48000:cl=stereo']
                                start=0
                            if packed:
                                n=((segment['timeline_start']+segment['duration'])*48000+500000)//1000000-(segment['timeline_start']*48000+500000)//1000000
                                audio_filter=(f'atrim=start={start:.6f},asetpts=PTS-STARTPTS,aresample=48000,'
                                              f'aformat=channel_layouts=stereo,apad,atrim=end_sample={n}')
                            else:
                                audio_filter=(f'atrim=start={start:.6f}:duration={length:.6f},asetpts=PTS-STARTPTS,'
                                              f'aresample=48000,aformat=channel_layouts=stereo,apad,atrim=duration={length:.6f}')
                            command+=['-vn','-map','0:a:0','-af',
                                audio_filter]
                            if packed:
                                # Verify the float stream before releasing the
                                # source; WavPack must round-trip every sample.
                                reference=checked_process(command+['-c:a','pcm_f32le','-f','hash','-hash','sha256','pipe:1'],
                                                        check,timeout=120,maximum_output=256)
                                command+=['-c:a','wavpack','-sample_fmt','fltp','-f','wv']
                            else:command+=['-c:a','pcm_f32le']
                        checked_process(command+['-fs',str(remaining),'-y',str(target)],check,timeout=120)
                        # Reconcile the actual output with the outstanding stage
                        # reservation. A breached ceiling must fail before any
                        # further source acquisition or downstream encoding.
                        if target.is_symlink() or not target.is_file():
                            raise ValueError('Staged interval artifact unavailable')
                        if target.stat().st_size>remaining:
                            raise ValueError('Bounded interval staging capacity exceeded')
                        if index<len(picture):
                            measured=json.loads(checked_process(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
                                '-show_entries','stream=nb_read_frames,width,height','-of','json',str(target)],
                                check,timeout=30,maximum_output=65536))['streams']
                            if len(measured)!=1 or int(measured[0].get('nb_read_frames',0))!=boundary-previous or (measured[0]['width'],measured[0]['height'])!=(width,height):
                                raise ValueError('Staged picture interval incomplete')
                            if packed:
                                h=hashlib.sha256();count=0
                                for frame in frame_hashes(target,check):h.update(frame);count+=1
                                if count!=boundary-previous:raise ValueError('Staged picture frame count changed')
                                picture_checks[str(index)]=[count,h.hexdigest()]
                        else:
                            measured=probe(target,check)['streams']
                            if len(measured)!=1 or int(measured[0]['sample_rate'])!=48000:
                                raise ValueError('Staged dialogue interval incomplete')
                            if packed:
                                if int(measured[0].get('duration_ts',0))!=n:
                                    raise ValueError('Staged dialogue sample count changed')
                                actual=checked_process(['ffmpeg','-v','error','-xerror','-nostdin','-i',str(target),
                                    '-map','0:a:0','-c:a','pcm_f32le','-f','hash','-hash','sha256','pipe:1'],
                                    check,timeout=120,maximum_output=256)
                                if actual!=reference:raise ValueError('Lossless dialogue round trip failed')
                            elif abs(int(measured[0].get('duration_ts',0))-round(segment['duration']*48000/1000000))>1:
                                raise ValueError('Staged dialogue interval incomplete')
                        paths[index]=target;staged_hashes[target]=file_digest(target,check)
                    if file_digest(original,check)!=sha:raise ValueError('Source content changed during staging')
                    hashes[identity]=(None,sha)
                check()
                completed.add(identity);save_checkpoint()
            # The concat demuxer opens staged files in sequence. Passing every
            # interval as an input opens all of them at once, even though the
            # original acquisitions are sequential.
            sample_spool.flush()
            command=['ffmpeg','-hide_banner','-nostdin','-loglevel','error','-threads','2']
            if packed:
                index={str(i):[0,paths[i].stat().st_size] for i in range(len(picture))}
                fd,close_pipe=video_pipe(paths,index,range(len(picture)),check)
                command+=['-fflags','+genpts','-r','30','-f','h264','-i','pipe:'+str(fd)]
            for name,indices in (('picture',range(0) if packed else range(len(picture))),
                                 ('dialogue',range(len(picture),len(segments)))):
                if not indices:continue
                data=('ffconcat version 1.0\n'+''.join(f"file '{paths[i].name}'\n" for i in indices)).encode()
                occupied=sum(p.stat().st_size for p in stage.iterdir())
                if occupied+len(data)>budget:raise ValueError('Bounded interval staging capacity exceeded')
                listing=stage/(name+'.ffconcat')
                listing.write_bytes(data);staged_hashes[listing]=hashlib.sha256(data).hexdigest()
                command+=['-f','concat','-safe','1','-i',str(listing)]
            if packed:
                command+=['-map','0:v:0','-c:v','copy']
                command+=['-map','1:a:0','-af','asetpts=N/SR/TB','-c:a','aac','-ar','48000'] if dialogue else ['-an']
                yield command,hashes,staged_hashes,fidelity
                return
            filters=['[0:v:0]setpts=N/(30*TB)[v]']
            if dialogue:filters.append('[1:a:0]asetpts=N/SR/TB[a]')
            command+=['-filter_complex_threads','1','-filter_complex',';'.join(filters),'-map','[v]']
            command+=['-map','[a]','-c:a','aac','-ar','48000'] if dialogue else ['-an']
            command+=['-c:v','libx264','-preset','veryfast','-threads','2','-pix_fmt','yuv420p','-g','60','-keyint_min','60','-sc_threshold','0']
            yield command,hashes,staged_hashes,fidelity
        except RenderDeferred as deferred:
            # Expiry itself makes check() fail. No further processing is
            # permitted; only the last committed checkpoint is retained.
            if deferred.reason!='grant_expired':check()
            preserve=durable and created
            raise
        finally:
            import sys
            try:
                try:
                    if close_pipe:close_pipe(strict=sys.exc_info()[0] is None)
                finally:
                    if sample_spool is not None:sample_spool.close()
                    if created and not preserve and (stage.exists() or stage.is_symlink()):shutil.rmtree(stage)
            finally:
                # Never remove another workspace or release a reservation that
                # this execution did not acquire. Keep accounting on cleanup failure.
                if durable and not preserve:
                    with self.r.db() as db:db.execute('DELETE FROM render_checkpoints WHERE job=?',(key,))
                if reserved and not preserve and not stage.exists() and not stage.is_symlink():
                    self._release_output_reservation(stage_id)


    def _run(self, job, preflight, request, cancelled):
        key = job['job_id'];work = self.root/('.work-'+key);final = self.root/key
        process = None
        sources = ExitStack()
        check=lambda:self._check(preflight,request,cancelled)
        try:
            if shutil.disk_usage(self.root).free < 128*1024*1024 + preflight['plan']['duration']*2:
                raise ValueError('Insufficient free output storage for bounded rendering')
            work.mkdir(mode=0o700)
            self._check(preflight, request, cancelled)
            plan = preflight['plan'];segments = plan['segments'];multitrack=plan.get('kind')=='editorial_multitrack_render';all_segments=segments+plan.get('dialogue_segments',[]);inputs=[];hashes={};infos=[];resolved={}
            staged = self.ephemeral and self.resolve_scoped is not None and not plan.get('splice_review')
            staged_hashes={};track_fidelity=None
            native_local=job.get('mode') in ('native_local','native_managed')
            native_access='native_managed_original' if job.get('mode')=='native_managed' else 'native_local_original'
            if native_local:
                maximum_output=self._reserve_output(key,native_local=True)
                width=plan['output']['width'];height=plan['output']['height'];audio=plan['audio']=='preserve'
                self._save(job,state='rendering')
                hashes=self.receive_native_output(job,preflight,request,work/'video.mp4',maximum_output,check)
            else:
                if staged:
                    command,hashes,staged_hashes,track_fidelity=sources.enter_context(self._stage_scoped_tracks(job,preflight,request,check))
                else:
                    for segment in all_segments:
                        source = segment['source'];identity=(source['asset_id'],source['revision'])
                        # Resolver owns provider/network policy. Never accept request-supplied paths.
                        if identity not in resolved:
                            self._check(preflight,request,cancelled)
                            if self.resolve_scoped is None:
                                representation=self.resolve(dict(source))
                            else:
                                intervals=tuple(sorted({(s['source_interval']['start'],s['source_interval']['end'])
                                    for s in all_segments if s['source']==source}))
                                scope=MappingProxyType({'job_id':key,'composition_revision':job['revision'],
                                    'plan_id':preflight['plan_id'],'request_id':request['request_id'],
                                    'asset_id':source['asset_id'],'revision':source['revision'],'intervals_us':intervals})
                                representation=self.resolve_scoped(scope,lambda:self._check(preflight,request,cancelled))
                                if isinstance(representation,(str,os.PathLike)) or not isinstance(representation,AbstractContextManager):
                                    raise ValueError('Scoped source resolver must supply a managed lease')
                            if not isinstance(representation,(str,os.PathLike)) and isinstance(representation,AbstractContextManager):
                                representation=sources.enter_context(representation)
                            # Resolution may block; do not read a representation after revocation.
                            self._check(preflight,request,cancelled)
                            path=Path(representation).resolve(strict=True)
                            if not path.is_file():raise ValueError('Source representation unavailable')
                            resolved[identity]=(path,probe(path,check),file_digest(path,check))
                        path,info,source_hash=resolved[identity]
                        if segment.get('expected_source_sha256',source_hash)!=source_hash:
                            raise ValueError('Source content differs from verified alignment receipt')
                        videos=[s for s in info['streams'] if s['codec_type']=='video']
                        if len(videos)!=1:raise ValueError('Exactly one source video stream required')
                        duration=float(info['format']['duration'])
                        if duration*1000000+1 < segment['source_interval']['end']:
                            raise ValueError('Source interval exceeds measured duration')
                        inputs.append(path);infos.append(info);hashes[identity]=(path,source_hash)
                self._check(preflight, request, cancelled)
                width=plan['output']['width'];height=plan['output']['height']
                audio=plan['audio']=='preserve'
                # Originals from scoped staging have been released. Reserve
                # output against the remaining staged working set before encoding.
                maximum_output=self._reserve_output(key)
                if not staged:command=encoding_command(plan,inputs,infos)
                command += ['-fs',str(maximum_output),'-y','-movflags','+faststart','-progress','pipe:1','-nostats',str(work/'video.mp4')]
                self._save(job,state='rendering')
                with open(work/'encoder.log','w') as error:
                    import selectors
                    inherited=tuple(int(arg[5:]) for arg in command if re.fullmatch(r'pipe:\d+',arg))
                    process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=error,pass_fds=inherited)
                    deadline=time.monotonic()+max(120,plan['duration']/1000000*10)
                    next_authority_check=time.monotonic()
                    pending=b''
                    # The owning worker drains progress without a second thread
                    # that could outlive cancellation while writing SQLite.
                    with selectors.DefaultSelector() as selector:
                        selector.register(process.stdout,selectors.EVENT_READ)
                        while process.poll() is None or selector.get_map():
                            if cancelled.is_set():raise RenderCancelled()
                            now=time.monotonic()
                            if now>deadline:raise TimeoutError('Encoding exceeded bounded runtime')
                            if sum(p.stat().st_size for p in work.iterdir())>maximum_output+4*1024**2:
                                raise ValueError('Staged output exceeded admitted capacity; use bounded streaming')
                            if now>=next_authority_check:
                                self._check(preflight,request,cancelled)
                                next_authority_check=now+1
                            for selected,_ in selector.select(.1):
                                block=os.read(selected.fd,8192)
                                if not block:
                                    selector.unregister(selected.fileobj)
                                    continue
                                pending+=block
                                if len(pending)>65536:raise ValueError('Encoder progress exceeded bounded capacity')
                                lines=pending.split(b'\n');pending=lines.pop()
                                for line in lines:
                                    if line.startswith(b'out_time_us='):
                                        try:progress=min(.95,int(line.split(b'=',1)[1])/plan['duration'])
                                        except ValueError:continue
                                        self._save(job,progress=progress)
                            if not selector.get_map() and process.poll() is None:time.sleep(.05)
                    process.stdout.close()
                    if process.returncode:raise ValueError('Encoding failed: '+(work/'encoder.log').read_text()[-1500:])
            self._save(job,state='validating')
            self._check(preflight, request, cancelled)
            for path,expected in hashes.values():
                if path is not None and file_digest(path,check)!=expected:raise ValueError('Source content changed during rendering')
            for path,expected in staged_hashes.items():
                if file_digest(path,check)!=expected:raise ValueError('Staged interval content changed during rendering')
            output=work/'video.mp4'
            if output.stat().st_size>maximum_output:
                raise ValueError('Staged output exceeded admitted capacity; use bounded streaming')
            measured=probe(output,check)
            video=[s for s in measured['streams'] if s['codec_type']=='video']
            measured_duration=round(float(measured['format']['duration'])*1000000)
            if len(video)!=1 or video[0]['codec_name']!='h264' or (video[0]['width'],video[0]['height'])!=(width,height) or abs(measured_duration-plan['duration'])>34000:
                raise ValueError('Encoded output failed geometry, codec or duration validation')
            packed_picture=getattr(track_fidelity,'picture_checks',None)
            if packed_picture is not None:
                counted=json.loads(checked_process(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
                    '-show_entries','stream=nb_read_frames,start_time','-of','json',str(output)],
                    check,timeout=max(120,plan['duration']/1000000*10),maximum_output=65536))['streams']
                expected=(plan['duration']*30+500000)//1000000
                if (len(counted)!=1 or int(counted[0].get('nb_read_frames',0))!=expected
                        or abs(float(counted[0].get('start_time',0)))>.001):
                    raise ValueError('Encoded picture timeline differs from the saved frame boundaries')
            streams=[s for s in measured['streams'] if s['codec_type']=='audio']
            if audio:
                if len(streams)!=1 or int(streams[0].get('sample_rate',0))!=48000 or abs(float(streams[0].get('start_time',0)))>.034 or abs(float(streams[0].get('duration',0))*1000000-plan['duration'])>60000:
                    raise ValueError('Encoded audio failed synchronization validation')
            elif streams:raise ValueError('Encoded output unexpectedly contains audio')
            # Fully decode the output; a readable container alone is insufficient.
            validate_decode(output,check,timeout=max(120,plan['duration']/1000000*10)
                            if packed_picture is not None else 120)
            if packed_picture is not None:
                verify_picture_frames(output,packed_picture,check)
            artifact={'sha256':file_digest(output,check),'bytes':output.stat().st_size,'container':'mp4','width':width,'height':height,'duration_us':measured_duration}
            if track_fidelity is not None:
                measured_fidelity=track_fidelity.finish(output,artifact,check)
                if measured_fidelity is not None:job['multitrack_fidelity']=measured_fidelity
            revisions={s['source']['asset_id']:s['source']['revision'] for s in all_segments}
            # Preserve draft contracts as drafts; measured execution evidence is separate.
            draft=None;intent=None
            if measured_duration==plan['duration'] and not multitrack:
                draft=prepare_draft(preflight,request,artifact,revisions)
                caption=None
                if plan['captions']:
                    (work/'captions.vtt').write_text(vtt(plan['captions']),encoding='utf-8')
                    caption={'sha256':file_digest(work/'captions.vtt',check),'bytes':(work/'captions.vtt').stat().st_size}
                intent=build_deliverable_draft(draft,preflight,request,revisions,'personal_studio_review',{'title':'Personal composition','description':'Rendered saved composition','keywords':[]},caption)
            elif plan['captions']:
                (work/'captions.vtt').write_text(vtt(plan['captions']),encoding='utf-8')
            lineage={**({'multitrack_fidelity':job['multitrack_fidelity']} if 'multitrack_fidelity' in job else {}),**({'native_fidelity':job['native_fidelity']} if 'native_fidelity' in job else {}),**({'source_access':native_access,'source_hash_verification':'authenticated_native_attestation'} if native_local else {}),'composition_revision':job['revision'],'plan_id':preflight['plan_id'],'request_id':request['request_id'],'segments':segments,**({'tracks':plan['tracks'],'draft_id':plan['draft_id'],'audio_policy':plan['audio_policy']} if multitrack else {}),'source_content_sha256':{asset:h for (asset,_),(path,h) in hashes.items()},'artifact':artifact,'planned_duration_us':plan['duration']}
            asset_id=digest(lineage)
            manifest={'asset_id':asset_id,'lineage':lineage,'artifact_verified':True,'download_ready':True,'publishing_allowed':False,'rights_cleared':False,'caption_provenance':'machine_transcript' if multitrack else 'operator_authored','preparation_draft':draft,'delivery_intent':intent}
            (work/'deliverable.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
            (work/'encoder.log').unlink(missing_ok=True)
            self._check(preflight,request,cancelled)
            # Lease exit may revalidate source identity or report failed cleanup.
            # Never publish a derivative before all source leases are released.
            sources.close()
            self._check(preflight,request,cancelled)
            if sum(p.stat().st_size for p in work.iterdir())>maximum_output+4*1024**2:
                raise ValueError('Staged artifacts exceeded admitted capacity')
            os.rename(work,final)
            if self._output_accounting():
                with self.r.db() as db:
                    db.execute('UPDATE render_source_buffers SET reserved=? WHERE id=? AND root=?',
                               (sum(p.stat().st_size for p in final.iterdir()),key,str(self.root)))
            try:
                # Temporary renders live only in the commissioned memory-backed
                # output root. Do not publish them as durable media assets.
                if not self.ephemeral:
                    with self.r.db() as db:
                        db.execute('INSERT INTO media_assets VALUES(?,?,?,?,?,?)',(asset_id,'productions',key+'/video.mp4','composition-'+key[:8]+'.mp4',artifact['sha256'],artifact['bytes']))
                        db.execute('INSERT INTO media_representations VALUES(?,?,?)',(asset_id,'rendered',json.dumps({'revision':artifact['sha256'],'technical':artifact,'lineage':lineage})))
                    if hasattr(self.r,'native'):self.r.native.retrieval.upsert_metadata(self.r.get(asset_id))
                self._save(job,state='completed',progress=1.,media_written=True,
                           artifact_present=True,temporary=self.ephemeral,
                           recreatable_from_saved_revision=self.ephemeral,
                           asset_id=None if self.ephemeral else asset_id,artifact=artifact,
                           **({'source_content_sha256':lineage['source_content_sha256'],'source_access':native_access,'source_hash_verification':'authenticated_native_attestation'} if native_local else {}),
                           playback_url=f'/api/media/renders/{key}/files/video',download_url=f'/api/media/renders/{key}/files/video?download=true',
                           captions_url=f'/api/media/renders/{key}/files/captions' if plan['captions'] else None,
                           metadata_url=f'/api/media/renders/{key}/files/metadata')
                if self.ephemeral:
                    self._extend_retention(key)
            except BaseException:
                # A valid file with incomplete registration is retained for diagnostics/retry.
                raise
        except RenderDeferred as deferred:
            # Pass the exception to any stage context that already yielded to
            # the encoder. ExitStack.close() alone would discard the checkpoint.
            sources.__exit__(type(deferred),deferred,deferred.__traceback__)
            saved=self.checkpoint(key)
            budget=self.checkpoint_budget(key)
            if saved and budget:
                with self.r.db() as db:
                    db.execute("""UPDATE render_checkpoints SET payload=json_set(payload,
                        '$.acquired_bytes',?,'$.charged_bytes',?,'$.authorized_total_bytes',?,
                        '$.remaining_authorized_bytes',?) WHERE job=?""",
                        (budget['acquired_bytes'],budget['charged_bytes'],budget['authorized_total_bytes'],
                         budget['remaining_authorized_bytes'],key))
            if saved and deferred.retry_at:
                # Retain the accounted normalized stage through the rolling
                # window and a bounded owner response interval.
                expiry=min(max(saved['expires'],deferred.retry_at+1800),time.time()+86400+1800)
                with self.r.db() as db:
                    db.execute('UPDATE render_checkpoints SET expires=? WHERE job=?',(expiry,key))
                saved['expires']=expiry
            reason={'authorization_exhausted':'Managed authorization exhausted',
                    'grant_expired':'Execution grant expired',
                    'acquisition_capacity':'Shared acquisition capacity busy'}.get(deferred.reason,'Rolling acquisition quota exhausted')
            self._save(job,state='waiting' if saved else 'failed',error=reason,wait_reason=deferred.reason,
                       retry_at=deferred.retry_at,checkpoint_expires=saved['expires'] if saved else None,
                       **budget)
            if saved:self._schedule_checkpoint_expiry(key,saved['expires'])
        except RenderCancelled:
            self._save(job,state='cancelled',error='Render cancelled')
        except Exception as error:
            self._save(job,state='failed',error=str(error)[:2000])
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:process.wait(timeout=3)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
            if process is not None and process.stdout:process.stdout.close()
            try:
                sources.close()
            except Exception:
                self._save(job,state='failed',error='Source lease cleanup or final validation failed')
            finally:
                shutil.rmtree(work,ignore_errors=True)
                if self.ephemeral and job.get('state')!='completed':
                    shutil.rmtree(final,ignore_errors=True)
                try:
                    if not work.exists() and not final.exists():self._release_output_reservation(key)
                finally:
                    # Accounting persistence failures must not strand admission.
                    # A surviving reservation stays conservative until restart.
                    self.cancellations.pop(key,None);self.tasks.pop(key,None);self._workers.pop(key,None);self.lock.release()
