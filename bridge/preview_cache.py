"""Private, bounded, expiring frame storyboards; no persistent media."""
import base64,time,threading
from collections import OrderedDict

class PreviewCache:
    def __init__(self):self.items=OrderedDict();self.lock=threading.Lock();self.limit=48_000_000;self.ttl=900;self.prepared=None
    def put(self,asset,revision,frames):
        values=[{'seconds':f.actual_seconds,'jpeg':base64.b64decode(f.jpeg)} for f in frames]
        with self.lock:
            self.prune()
            key=(asset,revision)
            previous=self.items.get(key)
            merged={f['seconds']:f for f in (previous[1] if previous else [])}
            merged.update({f['seconds']:f for f in values})
            self.items[key]=(time.monotonic(),sorted(merged.values(),key=lambda f:f['seconds']))
            self.items.move_to_end(key);self.prune()
    def prune(self):
        now=time.monotonic()
        for key,(created,_) in list(self.items.items()):
            if now-created>self.ttl:del self.items[key]
        while sum(len(f['jpeg']) for _,frames in self.items.values() for f in frames)>self.limit:self.items.popitem(last=False)
    def get(self,asset,revision,start,end):
        if self.prepared:
            saved=self.prepared.read_frames(asset,revision,start,end)
            if saved:return saved
        with self.lock:
            self.prune();row=self.items.get((asset,revision))
            return [dict(f) for f in row[1] if start<=f['seconds']<=end] if row else []
