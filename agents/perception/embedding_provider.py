"""Local direct visual/text encoder experiment. No media or vector persistence.

Run in an isolated virtual environment; model weights may be cached, media may not.
"""
from dataclasses import asdict,dataclass
from typing import Protocol
import argparse
import hashlib
import io
import json
import math
import resource
import subprocess
import threading
import time

MODEL='google/embeddinggemma-2'
REVISION='f9972ac22e696a105c482202646979e33e4b5a1e'

@dataclass(frozen=True)
class EmbeddingSpace:
    model:str
    revision:str
    runtime:str
    dimensions:int
    normalization:str='l2'
    modality:str='shared_text_visual'
    prompt_version:str='search-query-v1-media-unprefixed'

class EmbeddingProvider(Protocol):
    space:EmbeddingSpace
    def query(self,text:str)->list[float]:...
    def image(self,image)->list[float]:...

class GemmaProvider:
    """Resident instance, one encoding at a time, bounded image size and explicit space."""
    def __init__(self,dimensions=256,device='cpu'):
        if dimensions not in (128,256,512,768):raise ValueError('Unsupported trained output dimension')
        if device not in ('cpu','mps'):raise ValueError('Only local CPU/MPS execution is supported')
        import torch
        import transformers
        from sentence_transformers import SentenceTransformer
        torch.set_num_threads(2)
        self.lock=threading.Lock()
        self.space=EmbeddingSpace(MODEL,REVISION,'transformers:'+transformers.__version__+':torch:'+torch.__version__+':'+device+':float32',dimensions)
        self.model=SentenceTransformer(MODEL,revision=REVISION,device=device,trust_remote_code=False,config_kwargs={'audio_config':None},model_kwargs={'torch_dtype':torch.float32})
        self.model.eval()

    def _encode(self,value,**kwargs):
        with self.lock:
            output=self.model.encode([value],batch_size=1,show_progress_bar=False,truncate_dim=self.space.dimensions,normalize_embeddings=True,**kwargs)[0]
        vector=[float(v) for v in output]
        if len(vector)!=self.space.dimensions or any(not math.isfinite(v) for v in vector):raise ValueError('Invalid encoder output')
        norm=math.sqrt(sum(v*v for v in vector))
        if norm<1e-8:raise ValueError('Zero encoder output')
        return [v/norm for v in vector]

    def query(self,text):
        if not text.strip() or len(text)>1000:raise ValueError('Query requires 1–1000 characters')
        return self._encode(text,prompt_name='SearchQuery')

    def image(self,image):
        if image.width<1 or image.height<1 or max(image.size)>768:raise ValueError('Image must be bounded to 768 pixels')
        return self._encode({'image':image.convert('RGB')})

def encode_asset_image(provider, image, *, asset_id, source_revision, representation):
    """Return a source-pinned record for a caller-owned outbox; never persist pixels."""
    if not all(isinstance(v,str) and 0<len(v)<=1000 for v in (asset_id,source_revision,representation)):
        raise ValueError('Canonical identity, revision and representation are required')
    started=time.perf_counter()
    vector=provider.image(image)
    return {'asset_id':asset_id,'source_revision':source_revision,'representation':representation,
            'space':asdict(provider.space),'vector':vector,'modality':'image',
            'evidence':{'pixel_sha256':hashlib.sha256(image.convert('RGB').tobytes()).hexdigest(),'width':image.width,'height':image.height},
            'metrics':{'embedding_ms':(time.perf_counter()-started)*1000},
            'epistemic_state':'encoded_visual_evidence','semantic_description':None}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sample-video',required=True,help='Existing local commissioning fixture, never copied')
    parser.add_argument('--device',choices=['cpu','mps'],default='cpu')
    parser.add_argument('--dimensions',type=int,default=256)
    args=parser.parse_args()
    from PIL import Image
    # FFmpeg produces one bounded frame through stdout; no extracted image is persisted.
    frame=subprocess.run(['ffmpeg','-nostdin','-v','error','-ss','1','-i',args.sample_video,'-frames:v','1','-vf','scale=768:768:force_original_aspect_ratio=decrease','-f','image2pipe','-c:v','mjpeg','pipe:1'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30,check=True).stdout
    if len(frame)>1_000_000:raise ValueError('Frame exceeds transient payload budget')
    image=Image.open(io.BytesIO(frame));image.load()
    started=time.perf_counter();provider=GemmaProvider(args.dimensions,args.device)
    load_ms=(time.perf_counter()-started)*1000
    timings=[]
    for _ in range(3):
        began=time.perf_counter();visual=provider.image(image);timings.append((time.perf_counter()-began)*1000)
    query_times=[]
    for text in ['a video frame','a scene from a video','a recorded visual scene']:
        began=time.perf_counter();query=provider.query(text);query_times.append((time.perf_counter()-began)*1000)
    print(json.dumps({'space':asdict(provider.space),'load_ms':load_ms,'image_ms':timings,'query_ms':query_times,'cosine':sum(a*b for a,b in zip(visual,query)),'peak_process_memory_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'persistent_media_bytes':0,'limitations':['Fixture execution validates encoding, not retrieval relevance or Apple Photos throughput.','No production vectors written; MPS and CPU must be benchmarked independently.']}))

if __name__=='__main__':main()
