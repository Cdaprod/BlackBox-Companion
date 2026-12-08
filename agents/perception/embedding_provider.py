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
    def __init__(self,dimensions=256,device='cpu',enable_audio=False):
        if dimensions not in (128,256,512,768):raise ValueError('Unsupported trained output dimension')
        if device not in ('cpu','mps'):raise ValueError('Only local CPU/MPS execution is supported')
        import torch
        import transformers
        from sentence_transformers import SentenceTransformer
        torch.set_num_threads(2)
        self.lock=threading.Lock()
        self.space=EmbeddingSpace(MODEL,REVISION,'transformers:'+transformers.__version__+':torch:'+torch.__version__+':'+device+':float32',dimensions)
        self.audio_enabled=enable_audio is True
        self.model=SentenceTransformer(MODEL,revision=REVISION,device=device,trust_remote_code=False,
            local_files_only=True,config_kwargs={} if self.audio_enabled else {'audio_config':None},model_kwargs={'torch_dtype':torch.float32})
        self.model.eval()

    def _encode_many(self,values,**kwargs):
        if not 1<=len(values)<=6:raise ValueError('Invalid encoder batch size')
        with self.lock:
            output=self.model.encode(values,batch_size=len(values),show_progress_bar=False,truncate_dim=self.space.dimensions,normalize_embeddings=True,**kwargs)
        if len(output)!=len(values):raise ValueError('Incomplete encoder batch')
        result=[]
        for row in output:
            vector=[float(v) for v in row]
            if len(vector)!=self.space.dimensions or any(not math.isfinite(v) for v in vector):raise ValueError('Invalid encoder output')
            norm=math.sqrt(sum(v*v for v in vector))
            if norm<1e-8:raise ValueError('Zero encoder output')
            result.append([v/norm for v in vector])
        return result

    def _encode(self,value,**kwargs):
        return self._encode_many([value],**kwargs)[0]

    def query(self,text):
        if not text.strip() or len(text)>1000:raise ValueError('Query requires 1–1000 characters')
        return self._encode(text,prompt_name='SearchQuery')

    def image(self,image):
        if image.width<1 or image.height<1 or max(image.size)>768:raise ValueError('Image must be bounded to 768 pixels')
        return self._encode({'image':image.convert('RGB')})

    def images(self,images):
        if not 1<=len(images)<=6:raise ValueError('Invalid image batch')
        if any(im.width<1 or im.height<1 or max(im.size)>768 for im in images):raise ValueError('Image exceeds policy')
        return self._encode_many([{'image':im.convert('RGB')} for im in images])

    @property
    def video_space(self):
        from dataclasses import replace
        return replace(self.space,modality='sampled_video_sequence',prompt_version='ordered-three-frame-video-v1')

    def video(self,images,timestamps):
        """Ordered samples, not an original stream. Preserve timing and reject irregular input."""
        import numpy as np
        if len(images)!=3 or len(timestamps)!=3:raise ValueError('Three ordered frames required')
        if any(type(t) not in (int,float) or not math.isfinite(t) or t<0 for t in timestamps):raise ValueError('Invalid timestamps')
        gaps=[timestamps[i+1]-timestamps[i] for i in range(2)]
        if min(gaps)<.05 or max(gaps)>20 or abs(gaps[0]-gaps[1])>max(.1,.2*max(gaps)):raise ValueError('Sequence timestamps must be approximately uniform')
        if len({im.size for im in images})!=1 or any(min(im.size)<1 or max(im.size)>768 for im in images):raise ValueError('Incompatible frame geometry')
        # Keep the original aspect ratio while bounding sequence inference cost.
        from PIL import Image
        frames=[]
        for image in images:
            im=image.convert('RGB');im.thumbnail((384,384),Image.Resampling.LANCZOS)
            frames.append(np.asarray(im))
        video=np.stack(frames)
        fps=2/(timestamps[-1]-timestamps[0])
        return self._encode({'video':{'array':video,'video_metadata':{'fps':fps,'total_num_frames':3}}},
            processing_kwargs={'video':{'do_sample_frames':False}})

    def synthetic_probe(self,modality):
        """Test the installed model with generated evidence only. No caller media."""
        import numpy as np
        began=time.perf_counter()
        if modality=='audio':
            if not self.audio_enabled:raise ValueError('Audio module not enabled for commissioning')
            x=np.arange(16000,dtype=np.float32)/16000
            waveform=(.1*np.sin(2*np.pi*440*x)).astype(np.float32)
            vector=self._encode({'audio':{'array':waveform,'sampling_rate':16000}})
        elif modality=='video':
            video=np.zeros((3,96,128,3),dtype=np.uint8)
            for i in range(3):video[i,24:60,16+24*i:44+24*i,0]=200
            vector=self._encode({'video':{'array':video,'video_metadata':{'fps':3,'total_num_frames':3}}},
                processing_kwargs={'video':{'do_sample_frames':False}})
        else:raise ValueError('Unknown synthetic modality')
        return {'state':'verified','modality':modality,'dimensions':len(vector),
            'norm':math.sqrt(sum(v*v for v in vector)),'elapsed_ms':(time.perf_counter()-began)*1000,
            'synthetic_only':True}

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
