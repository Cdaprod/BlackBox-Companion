"""Offline synthetic audio/video inference probe; never reads Photos or writes vectors.

Run using the already installed encoder environment. This is a disposable CPU
compatibility test, not permission to change the resident encoder's space.
"""
import argparse,ctypes,json,math,os,resource,sys,threading,time
from pathlib import Path

def pressure():
    if sys.platform!='darwin':return 'unknown'
    try:
        libc=ctypes.CDLL(None,use_errno=True)
        v=ctypes.c_int();size=ctypes.c_size_t(ctypes.sizeof(v))
        if libc.sysctlbyname(b'kern.memorystatus_vm_pressure_level',ctypes.byref(v),ctypes.byref(size),None,0):return 'unknown'
        return {1:'normal',2:'warning',4:'critical'}.get(v.value,'unknown')
    except Exception:return 'unknown'

def check():
    if pressure() not in ('normal',):raise RuntimeError('Normal host memory pressure required')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot',required=True,type=Path)
    args=parser.parse_args()
    if not args.snapshot.is_dir():raise ValueError('Existing offline snapshot required')
    config=json.loads((args.snapshot/'config.json').read_text())
    if not config.get('audio_config'):raise ValueError('Audio model configuration absent')
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    check()
    stop=threading.Event()
    def watch():
        while not stop.wait(2):
            if pressure()!='normal':
                print(json.dumps({'state':'aborted','reason':'Host pressure not normal'}),flush=True);os._exit(75)
    threading.Thread(target=watch,daemon=True).start()
    try:
        import numpy as np
        import torch
        from sentence_transformers import SentenceTransformer
        torch.set_num_threads(2)
        began=time.perf_counter()
        model=SentenceTransformer(str(args.snapshot),device='cpu',trust_remote_code=False,local_files_only=True,model_kwargs={'torch_dtype':torch.float32})
        model.eval()
        print(json.dumps({'state':'loaded','load_seconds':time.perf_counter()-began,'device':'cpu','model_revision':args.snapshot.name,'synthetic_only':True}),flush=True)
        check()
        x=np.arange(16000,dtype=np.float32)/16000
        waveform=(.1*np.sin(2*np.pi*440*x)).astype(np.float32)
        video=np.zeros((3,96,128,3),dtype=np.uint8)
        for i in range(3):video[i,24:60,16+24*i:44+24*i,0]=200
        fixtures=[('audio',{'audio':{'array':waveform,'sampling_rate':16000}},{}),('video',{'video':{'array':video,'video_metadata':{'fps':3,'total_num_frames':3}}},{'processing_kwargs':{'video':{'do_sample_frames':False}}})]
        failures=0
        for name,sample,kwargs in fixtures:
            check();began=time.perf_counter()
            try:
                out=model.encode([sample],batch_size=1,show_progress_bar=False,truncate_dim=256,normalize_embeddings=True,**kwargs)
                vector=np.asarray(out,dtype=float)
                if vector.shape!=(1,256) or not np.isfinite(vector).all() or abs(float(np.linalg.norm(vector))-1)>.001:raise ValueError('Unexpected vector contract')
                print(json.dumps({'modality':name,'state':'verified','dimensions':256,'seconds':time.perf_counter()-began,'peak_rss_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'device':'cpu'}),flush=True)
            except Exception as error:
                failures+=1
                print(json.dumps({'modality':name,'state':'failed','error_type':type(error).__name__,'detail':str(error)[:400]}),flush=True)
        return 1 if failures else 0
    finally:stop.set()

if __name__=='__main__':raise SystemExit(main())
