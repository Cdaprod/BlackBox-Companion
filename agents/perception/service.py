"""Authenticated local encoder. Serial inference, bounded HTTP concurrency; never persists media."""
import argparse,base64,hmac,io,json,time,resource,logging,ctypes,sys,hashlib
from threading import Thread,Lock
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore
from embedding_provider import GemmaProvider

# Only an operator-run compatibility upgrade may stage this flag as True.
ENABLE_SYNTHETIC_MULTIMODAL = False
ENABLE_SAMPLED_VIDEO = False

class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads=True
    request_queue_size=8
    def __init__(self,address,handler):
        self.slots=BoundedSemaphore(4)
        super().__init__(address,handler)
    def process_request(self,request,client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:super().process_request(request,client_address)
        except BaseException:
            self.slots.release()
            raise
    def process_request_thread(self,request,client_address):
        try:super().process_request_thread(request,client_address)
        finally:self.slots.release()

def memory_pressure():
    """Read the host's actual macOS VM pressure level; unknown is conservative."""
    if sys.platform!='darwin':return 'unknown'
    try:
        libc=ctypes.CDLL(None,use_errno=True)
        value=ctypes.c_int();size=ctypes.c_size_t(ctypes.sizeof(value))
        code=libc.sysctlbyname(b'kern.memorystatus_vm_pressure_level',ctypes.byref(value),ctypes.byref(size),None,0)
        if code!=0 or size.value!=ctypes.sizeof(value):return 'unknown'
        return {1:'normal',2:'warning',4:'critical'}.get(value.value,'unknown')
    except Exception:return 'unknown'

def provider_batch_max(provider):
    return min(12,max(1,int(getattr(provider,'max_batch',6))))

def image_batch_limit(pressure,maximum=6):
    return maximum if pressure=='normal' else 1 if pressure=='critical' else min(3,maximum)

def encode_images(provider,images,pressure):
    limit=image_batch_limit(pressure,provider_batch_max(provider))
    vectors=[];passes=0
    for start in range(0,len(images),limit):
        chunk=images[start:start+limit]
        result=provider.images(chunk)
        if len(result)!=len(chunk):raise ValueError('Incomplete image batch')
        vectors.extend(result);passes+=1
    return vectors,{'images':len(images),'forward_passes':passes,'pressure':pressure,'effective_limit':limit}

class EncoderState:
    """Publish startup and inference state without exposing model inputs or credentials."""
    def __init__(self,provider=None,captioner=None):
        self.provider=provider
        self.captioner=captioner
        self.lock=Lock()
        self.started=time.monotonic()
        self.phase='ready' if provider is not None else 'initializing'
        self.failure=None
    def ready(self,provider):
        with self.lock:self.provider=provider;self.phase='ready'
    def failed(self,error):
        with self.lock:self.phase='failed';self.failure=type(error).__name__
    def status(self):
        with self.lock:return {'state':self.phase,'uptime_seconds':round(time.monotonic()-self.started,2),
            'error_type':self.failure,'peak_rss_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*(1 if sys.platform=='darwin' else 1024),'memory_pressure':memory_pressure()}

def load_provider(device):
    override=Path(__file__).with_name('mlx-runtime.json')
    if not override.is_file():return GemmaProvider(device=device,enable_audio=ENABLE_SYNTHETIC_MULTIMODAL)
    if device!='mps' or ENABLE_SYNTHETIC_MULTIMODAL:raise ValueError('MLX runtime is visual/text only')
    config=json.loads(override.read_text())
    if set(config)!= {'site_packages','checkpoint','qualification'}:raise ValueError('Invalid MLX runtime configuration')
    site=Path(config['site_packages'])
    if not site.is_dir():raise ValueError('MLX environment missing')
    if Path(sys.prefix).resolve()!=site.parents[2].resolve():
        raise RuntimeError('MLX must run in its isolated interpreter')
    from mlx_provider import MLXGemmaProvider
    provider=MLXGemmaProvider(checkpoint=config['checkpoint'],qualification=config['qualification'])
    # Establish the first MLX graph/Metal kernels on the initialization thread,
    # before handing inference to HTTP workers. Use generated pixels/text only.
    from PIL import Image
    provider.image(Image.new('RGB',(640,360),'gray'))
    provider.query('synthetic warmup')
    return provider

def load_captioner(provider):
    marker=Path(__file__).with_name('caption-runtime.json')
    if not marker.is_file():return None
    if getattr(provider,'execution',{}).get('engine')!='mlx':raise ValueError('Qualified MLX visual runtime required')
    config=json.loads(marker.read_text())
    if set(config)!={'checkpoint','qualification'}:raise ValueError('Invalid caption configuration')
    from caption_provider import CaptionProvider
    return CaptionProvider(config['checkpoint'],config['qualification'],memory_pressure)

def execution_metadata(provider):
    execution=getattr(provider,'execution',None)
    return {'execution':execution} if isinstance(execution,dict) else {}

def isolate_runtime():
    """Do not mix the legacy Torch environment with the MLX dependency set."""
    override=Path(__file__).with_name('mlx-runtime.json')
    if not override.is_file():return
    config=json.loads(override.read_text())
    site=Path(config['site_packages'])
    if not site.is_dir() or site.name!='site-packages':raise ValueError('MLX environment missing')
    root=site.parents[2]
    if not (root/'pyvenv.cfg').is_file():raise ValueError('Invalid MLX virtual environment')
    if Path(sys.prefix).resolve()!=root.resolve():
        import os
        python=root/'bin/python'
        if not python.is_file():raise ValueError('MLX interpreter missing')
        # Replace the process rather than retaining a second model/runtime.
        os.execv(str(python),[str(python),str(Path(__file__).resolve()),*sys.argv[1:]])
    import os
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')

def main():
    isolate_runtime()
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True)
    parser.add_argument('--port',type=int,default=11436)
    parser.add_argument('--device',choices=['cpu','mps'],default='mps')
    args=parser.parse_args();token=json.loads(Path(args.config).read_text())['token']
    if len(token)<32:raise ValueError('Service credential too short')
    state=EncoderState()
    with make_server(None,token,args.port,state=state) as server:
        control=Thread(target=server.serve_forever,daemon=True)
        control.start()
        print('Encoder control plane listening; initializing local model.',flush=True)
        try:
            try:
                provider=load_provider(args.device)
                try:state.captioner=load_captioner(provider)
                except Exception as error:logging.error('Caption initialization disabled: %s',type(error).__name__)
                state.ready(provider)
                print('Encoder ready.',flush=True)
            except Exception as error:
                state.failed(error)
                logging.error('Local encoder initialization failed: %s',type(error).__name__)
            control.join()
        finally:server.shutdown()

def make_server(provider,token,port,state=None,captioner=None):
    state=state or EncoderState(provider,captioner)
    inference=BoundedSemaphore(1)
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(15)
            super().setup()
        def log_message(self,*args):pass
        def send(self,status,value):
            data=json.dumps(value,allow_nan=False).encode();self.send_response(status)
            self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        def authorized(self):
            return hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+token)
        def do_GET(self):
            if not self.authorized():return self.send(401,{'error':'Authentication required'})
            if self.path=='/health':return self.send(200,state.status())
            if self.path=='/capabilities':return self.send(200,{'image_batch_max':provider_batch_max(state.provider),'image_batch_forward':True,'audio':False,'video':ENABLE_SAMPLED_VIDEO,'video_contract':'ordered-three-frame-video-v1' if ENABLE_SAMPLED_VIDEO else None,'health':True,'adaptive_image_batching':True,'synthetic_multimodal_probe':ENABLE_SYNTHETIC_MULTIMODAL,**execution_metadata(state.provider),**({'captioning':state.captioner.capabilities()} if state.captioner else {})})
            if self.path!='/space':return self.send(404,{'error':'Not found'})
            provider=state.provider
            if provider is None:return self.send(503,state.status())
            self.send(200,asdict(provider.space))
        def do_POST(self):
            if not self.authorized():return self.send(401,{'error':'Authentication required'})
            provider=state.provider
            if provider is None:return self.send(503,state.status())
            if not inference.acquire(blocking=False):
                return self.send(503,{'error':'Local encoder busy'})
            with state.lock:state.phase='busy'
            try:
                self.connection.settimeout(15)
                length=int(self.headers.get('Content-Length','0'))
                limit=10_000_000 if self.path=='/captions' and state.captioner else min(16_100_000,provider_batch_max(provider)*1_350_000)
                if self.headers.get('Transfer-Encoding') or not 0<length<=limit:return self.send(413,{'error':'Bounded content length required'})
                body=json.loads(self.rfile.read(length));batch=None
                if self.path=='/probe-modality':
                    if not ENABLE_SYNTHETIC_MULTIMODAL:return self.send(404,{'error':'Synthetic multimodal commissioning disabled'})
                    if not isinstance(body,dict) or set(body)!= {'modality'} or body['modality'] not in ('audio','video'):
                        return self.send(422,{'error':'Only built-in synthetic fixtures are allowed'})
                    if memory_pressure()!='normal':return self.send(503,{'error':'Normal host memory pressure required'})
                    report=provider.synthetic_probe(body['modality'])
                    if memory_pressure()!='normal':return self.send(503,{'error':'Host pressure increased during probe'})
                    return self.send(200,report)
                if self.path=='/captions':
                    if state.captioner is None:return self.send(404,{'error':'Caption inference not commissioned'})
                    if memory_pressure()!='normal':return self.send(503,{'error':'Normal host memory pressure required'})
                    if not isinstance(body,dict) or set(body)!={'frames'} or not isinstance(body['frames'],list) or not 1<=len(body['frames'])<=state.captioner.max_frames:raise ValueError('Invalid caption request')
                    from PIL import Image
                    images=[];hashes=[]
                    for frame in body['frames']:
                        raw=base64.b64decode(frame,validate=True)
                        if len(raw)>300_000:raise ValueError('Oversized prepared frame')
                        with Image.open(io.BytesIO(raw)) as image:
                            if image.format!='JPEG' or max(image.size)>384:raise ValueError('Invalid prepared frame')
                            image.load();images.append(image.convert('RGB'))
                        hashes.append(hashlib.sha256(raw).hexdigest())
                    # Both routes already share the exclusive inference
                    # semaphore. Do not hold visual weights while loading a
                    # second model. Identity/processor stay resident; visual
                    # weights reload on the next visual or query request.
                    suspend=getattr(provider,'suspend_for_caption',None)
                    if callable(suspend):
                        suspend()
                        if memory_pressure()!='normal':return self.send(503,{'error':'Normal host memory pressure required'})
                    result=state.captioner.generate(images)
                    if len(result.get('captions',[]))!=len(hashes):raise ValueError('Incomplete caption result')
                    return self.send(200,{**result,'frame_sha256':hashes})
                if self.path=='/query':vectors=[provider.query(body['query'])]
                elif self.path in ('/images','/video-sequence'):
                    sequence=self.path=='/video-sequence'
                    if sequence and not ENABLE_SAMPLED_VIDEO:return self.send(404,{'error':'Sampled video not commissioned'})
                    if sequence and memory_pressure()!='normal':return self.send(503,{'error':'Normal memory pressure required'})
                    if sequence and (not isinstance(body,dict) or set(body)!={'frames','timestamps'} or not isinstance(body['timestamps'],list)):raise ValueError('Invalid sequence contract')
                    from PIL import Image
                    frames=body['frames']
                    if not isinstance(frames,list) or not 1<=len(frames)<=provider_batch_max(provider) or (sequence and len(frames)!=3):raise ValueError('Invalid batch')
                    images=[]
                    for frame in frames:
                        raw=base64.b64decode(frame,validate=True)
                        if len(raw)>1_000_000:raise ValueError('Oversized frame')
                        with Image.open(io.BytesIO(raw)) as image:
                            if image.format!='JPEG' or max(image.size)>768:raise ValueError('Invalid frame')
                            image.load();images.append(image.convert('RGB'))
                    if sequence:
                        began=time.perf_counter()
                        vector=provider.video(images,body['timestamps'])
                        return self.send(200,{'space':asdict(provider.video_space),'vectors':[vector],
                            'coverage':'ordered_sampled_frames','timestamps':body['timestamps'],
                            'elapsed_ms':(time.perf_counter()-began)*1000,**execution_metadata(provider)})
                    vectors,batch=encode_images(provider,images,memory_pressure())
                else:return self.send(404,{'error':'Not found'})
                self.send(200,{'space':asdict(provider.space),'vectors':vectors,**({'batch':batch} if batch else {}),**execution_metadata(provider)})
            except (ValueError,KeyError,TypeError):self.send(422,{'error':'Invalid encoding request'})
            except Exception as error:
                # Classify serving failures without logging private frames, prompts or credentials.
                logging.error('Encoder inference failure: %s',type(error).__name__)
                self.send(503,{'error':'Local encoder unavailable'})
            finally:
                with state.lock:state.phase='ready'
                inference.release()
    return BoundedHTTPServer(('127.0.0.1',port),Handler)

if __name__=='__main__':main()
