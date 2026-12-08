"""Native MLX provider, preserving a qualified canonical embedding space.

Only the exact cached checkpoint is allowed. A runtime qualification receipt is
required for serving the legacy canonical space; the execution identity is
reported separately on every result.
"""
from dataclasses import asdict
import importlib.metadata
import json
import math
from pathlib import Path
import threading
import time

from embedding_provider import EmbeddingSpace,MODEL,REVISION

CANONICAL=EmbeddingSpace(MODEL,REVISION,
    "transformers:5.26.0:torch:2.15.0:mps:float32",256)
EXECUTION={"engine":"mlx","mlx_version":"0.32.5","mlx_vlm_version":"0.8.4",
    "precision":"bfloat16","device":"metal","checkpoint":REVISION,
    "visual_token_budget":"checkpoint_default","compatibility":"canonical-space-qualified-v1"}

def local_processor(path):
    from mlx_vlm.models.embedding_gemma2.processing_embedding_gemma2 import EmbeddingGemma2Processor
    config=json.loads((path/"processor_config.json").read_text())
    args=EmbeddingGemma2Processor._get_arguments_from_pretrained(
        path,processor_dict=config,local_files_only=True,trust_remote_code=False)
    return EmbeddingGemma2Processor(*args,chat_template=(path/"chat_template.jinja").read_text(),
        **{k:config[k] for k in ("image_seq_length","audio_seq_length","audio_ms_per_token") if k in config})

class MLXGemmaProvider:
    max_batch=12
    def __init__(self,*,checkpoint,qualification=None,require_qualification=True):
        import mlx.core as mx
        from mlx_vlm.embedding_loader import load_embedding_model
        from mlx_vlm.utils import load_config
        checkpoint=Path(checkpoint)
        if checkpoint.name!=REVISION or not checkpoint.is_dir():raise ValueError("Exact pinned checkpoint required")
        for package,version in (("mlx",EXECUTION["mlx_version"]),("mlx-vlm",EXECUTION["mlx_vlm_version"])):
            if importlib.metadata.version(package)!=version:raise ValueError("Unqualified runtime version")
        if require_qualification:
            receipt=json.loads(Path(qualification).read_text())
            if (receipt.get("canonical_space")!=asdict(CANONICAL) or receipt.get("execution")!=EXECUTION
                or receipt.get("state")!="qualified" or receipt.get("real_visual_count",0)<6
                or receipt.get("min_real_visual_cosine",0)<.999 or receipt.get("query_cosine",0)<.999
                or receipt.get("sequence_cosine",0)<.999
                or receipt.get("max_abs_error",1)>.01):raise ValueError("Valid runtime qualification required")
        self.mx=mx;self.space=CANONICAL;self.execution=dict(EXECUTION)
        self.lock=threading.Lock()
        mx.set_memory_limit(3*1024**3);mx.set_cache_limit(256*1024**2)
        self.checkpoint=checkpoint
        self.model=None
        self._ensure_model()
        self.processor=local_processor(checkpoint)
        self.prompt=json.loads((checkpoint/"config_sentence_transformers.json").read_text())["prompts"]["SearchQuery"]

    def _ensure_model(self):
        # Caller owns the provider lock (or is constructing the provider).
        if self.model is None:
            from mlx_vlm.embedding_loader import load_embedding_model
            from mlx_vlm.utils import load_config
            config=load_config(self.checkpoint);config["audio_config"]=None
            self.model=load_embedding_model(self.checkpoint,config=config,strict=True)

    def suspend_for_caption(self):
        """Release visual weights before entering the isolated caption worker."""
        import gc
        with self.lock:
            self.mx.synchronize()
            self.model=None
            gc.collect()
            self.mx.clear_cache()

    def _normalize(self,output,count):
        mx=self.mx
        vectors=output.text_embeds[:,:self.space.dimensions].astype(mx.float32)
        vectors=vectors/mx.linalg.norm(vectors,axis=-1,keepdims=True)
        mx.eval(vectors);rows=vectors.tolist()
        if len(rows)!=count or any(len(row)!=self.space.dimensions or any(not math.isfinite(v) for v in row)
            or abs(math.sqrt(sum(v*v for v in row))-1)>.001 for row in rows):raise ValueError("Invalid MLX embeddings")
        return rows

    def query(self,text):
        if not isinstance(text,str) or not text.strip() or len(text)>1000:raise ValueError("Query requires 1–1000 characters")
        with self.lock:
            self._ensure_model()
            inputs=self.processor.tokenizer([self.prompt+text],padding=True,return_tensors="np")
            return self._normalize(self.model(**{k:self.mx.array(v) for k,v in inputs.items()}),1)[0]

    def images(self,images):
        if not 1<=len(images)<=12 or any(min(i.size)<1 or max(i.size)>768 for i in images):raise ValueError("Invalid image batch")
        with self.lock:
            self._ensure_model()
            inputs=self.processor(images=[[i.convert("RGB")] for i in images],return_tensors="mlx")
            if inputs["input_ids"].shape[0]!=len(images):raise ValueError("Image batch identity mismatch")
            return self._normalize(self.model(**inputs),len(images))

    def image(self,image):return self.images([image])[0]

    @property
    def video_space(self):
        from dataclasses import replace
        return replace(self.space,modality="sampled_video_sequence",prompt_version="ordered-three-frame-video-v1")

    def video(self,images,timestamps):
        import numpy as np
        from PIL import Image
        if len(images)!=3 or len(timestamps)!=3 or any(type(t) not in (int,float) or not math.isfinite(t) or t<0 for t in timestamps):
            raise ValueError("Three ordered frames required")
        gaps=[timestamps[i+1]-timestamps[i] for i in range(2)]
        if min(gaps)<.05 or max(gaps)>20 or abs(gaps[0]-gaps[1])>max(.1,.2*max(gaps)):raise ValueError("Invalid sequence timing")
        if len({i.size for i in images})!=1 or any(min(i.size)<1 or max(i.size)>768 for i in images):raise ValueError("Incompatible sequence geometry")
        frames=[]
        for image in images:
            im=image.convert("RGB");im.thumbnail((384,384),Image.Resampling.LANCZOS);frames.append(np.asarray(im))
        fps=2/(timestamps[-1]-timestamps[0])
        with self.lock:
            self._ensure_model()
            inputs=self.processor(videos=[np.stack(frames)],video_metadata=[{"fps":fps,"total_num_frames":3}],
                do_sample_frames=False,return_tensors="mlx")
            return self._normalize(self.model(**inputs),1)[0]
