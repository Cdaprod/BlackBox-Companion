/* Shared playback preparation policy. No source acquisition is performed here. */
(function(root,factory){
  const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;
  else root.BlackBoxPlayback=api;
})(typeof globalThis!=='undefined'?globalThis:this,function(){
  'use strict';
  const defaults=Object.freeze({candidates:3,bytes:512*1024,cacheBytes:2*1024*1024,
    cacheEntries:3,delay:100,timeout:5000});
  const clamp=x=>Math.max(0,Math.min(1,Number.isFinite(x)?x:0));
  // Inputs are heuristic signals, not calibrated probabilities.
  function score(c){
    return clamp(c.likelihood)*Math.max(0,Number(c.savings)||0)*
      clamp(c.reuse??1)*clamp(c.deadline??1)/
      (Math.max(16384,Number(c.bytes)||0)*(1+Math.max(0,Number(c.contention)||0)+Math.max(0,Number(c.waste)||0)));
  }
  class PlaybackError extends Error{
    constructor(code,message){super(message);this.name='PlaybackError';this.code=code}
  }
  function failureClass(error){
    if(error?.code==='TRANSPORT_TIMEOUT')return 'timeout';
    if(error?.code==='USER_CANCELLED'||error?.name==='AbortError')return 'cancelled';
    if(error?.status===401||error?.status===403)return 'authorization';
    if(error?.status===410)return 'expired';
    if(error?.status===429)return 'admission_denied';
    if(error?.status===404||error?.status===409)return 'source_unavailable';
    return 'transport'
  }
  function withDeadline(work,ms,signal){
    if(!Number.isSafeInteger(ms)||ms<=0)throw Error('Invalid playback deadline');
    const controller=new AbortController();
    const cancelled=()=>new PlaybackError('USER_CANCELLED','Playback cancelled');
    if(signal?.aborted)return Promise.reject(cancelled());
    let timer,abort;
    const limit=new Promise((_,reject)=>{
      abort=()=>{reject(cancelled());controller.abort()};
      signal?.addEventListener('abort',abort,{once:true});
      timer=setTimeout(()=>{reject(new PlaybackError('TRANSPORT_TIMEOUT','Playback request timed out'));controller.abort()},ms)
    });
    return Promise.race([Promise.resolve().then(()=>work(controller.signal)),limit])
      .finally(()=>{clearTimeout(timer);signal?.removeEventListener('abort',abort)})
  }
  // Observe presentation independently from metadata, transport and play() success.
  function observePresentation(video,onState,{timeout=12000}={}){
    let stopped=false,shown=false,timer=null,frame=null,attempt=0;
    const listeners=[];
    const clear=()=>{clearTimeout(timer);timer=null};
    const emit=(state,reason='')=>{if(!stopped)onState(state,reason)};
    const listen=(name,fn)=>{video.addEventListener(name,fn);listeners.push([name,fn])};
    const arm=()=>{clear();if(!shown&&!stopped)timer=setTimeout(()=>{
      emit('failed','No video frame was presented. Retry playback or inspect the source.');
    },timeout)};
    const presented=state=>{if(stopped||shown)return;shown=true;clear();emit(state)};
    if(typeof video.requestVideoFrameCallback==='function'){
      frame=video.requestVideoFrameCallback(()=>presented('presented'));
    }else listen('playing',()=>presented('estimated'));
    listen('play',arm);
    listen('error',()=>{clear();emit('failed','The video could not be decoded or delivered. Retry playback.')});
    return {
      async play(){
        if(stopped)return;
        const token=++attempt;arm();
        try{await video.play()}
        catch(error){
          if(stopped||token!==attempt)return;
          clear();
          if(error?.name==='NotAllowedError')emit('manual','Press Play to start the video.');
          else emit('failed','Playback could not start. Retry playback or inspect the source.');
        }
      },
      stop(){
        if(stopped)return;stopped=true;attempt++;clear();
        for(const [name,fn] of listeners)video.removeEventListener(name,fn);
        if(frame!==null&&typeof video.cancelVideoFrameCallback==='function')video.cancelVideoFrameCallback(frame);
      }
    }
  }
  class Generation{
    constructor(){this.value=0}
    next(){return ++this.value}
    current(value){return value===this.value}
  }
  class Scheduler{
    constructor(options={}){
      const {policy='viewport',...limits}=options;
      if(!['viewport','rank','utility'].includes(policy))throw Error('Invalid playback policy');
      this.policy=policy;this.config={...defaults,...limits};
      for(const [key,value] of Object.entries(this.config))
        if(!Number.isSafeInteger(value)||value<0)throw Error('Invalid playback limit: '+key);
      if(!this.config.bytes||!this.config.cacheBytes||!this.config.timeout)throw Error('Invalid playback limits');
      this.entries=new Map();this.flights=new Map();this.attempted=new Set();
      this.candidates=[];this.spent=0;this.reserved=0;this.cacheBytes=0;
      this.active=null;this.enabled=true;this.epoch=0;this.intent=0;this.timer=null;
      this.metrics={started:0,hits:0,wasted:0,consumed:0,cancelled:0};this.reported={consumed:0,wasted:0};
    }
    update(candidates){
      const priority=c=>this.policy==='utility'?score(c):this.policy==='rank'?-(c.rank??0):clamp(c.likelihood);
      this.candidates=candidates.filter(c=>c&&c.ready===true&&typeof c.key==='string'&&typeof c.prepare==='function'
          &&(this.policy!=='viewport'||c.visible!==false))
        .sort((a,b)=>priority(b)-priority(a)).slice(0,this.config.candidates);
      const keys=new Set(this.candidates.map(c=>c.key));
      for(const [key,f] of this.flights)if(!keys.has(key)&&!f.promoted)f.abort.abort();
      this.schedule();
    }
    schedule(){
      clearTimeout(this.timer);
      if(this.enabled&&!this.active)this.timer=setTimeout(()=>this.pump(),this.config.delay);
    }
    pump(){
      if(!this.enabled||this.active||this.flights.size||this.spent+this.reserved>=this.config.bytes)return;
      const c=this.candidates.find(x=>!this.attempted.has(x.key)&&!this.entries.has(x.key));
      if(!c)return;
      this.attempted.add(c.key);
      if(this.attempted.size>256)this.attempted.delete(this.attempted.values().next().value);
      const abort=new AbortController(),epoch=this.epoch;
      const f={abort,promoted:false,used:0,held:0,promise:null};
      this.flights.set(c.key,f);this.metrics.started++;
      const ctx={signal:abort.signal,limit:this.config.bytes-this.spent-this.reserved,
        reserve:n=>{
          if(!Number.isSafeInteger(n)||n<=0||f.held||n>this.config.bytes-this.spent-this.reserved)throw Error('Prefetch budget');
          f.held=n;this.reserved+=n
        },
        consume:n=>{
          if(!Number.isSafeInteger(n)||n<0||n>f.held-f.used)throw Error('Prefetch byte limit');
          f.used+=n;this.spent+=n;this.reserved-=n;this.metrics.consumed+=n
        }};
      const timer=setTimeout(()=>abort.abort(),this.config.timeout);
      f.promise=Promise.resolve().then(()=>c.prepare(ctx)).then(value=>{
        if(!value)return false;
        if(abort.signal.aborted||epoch!==this.epoch){value.dispose?.();return false}
        f.cached=this.put(c.key,value,f.used);return f.cached
      }).catch(()=>false).finally(()=>{
        clearTimeout(timer);this.reserved-=f.held-f.used;
        if(!f.cached)this.metrics.wasted+=f.used;
        if(abort.signal.aborted)this.metrics.cancelled++;
        if(this.flights.get(c.key)===f)this.flights.delete(c.key);
        this.schedule()
      });
    }
    put(key,value,bytes){
      if(!Number.isSafeInteger(bytes)||bytes<0||bytes>this.config.cacheBytes){value.dispose?.();return false}
      const old=this.entries.get(key);
      if(old){value.dispose?.();return false}
      this.entries.set(key,{value,bytes,pins:0,invalid:false,used:false});this.cacheBytes+=bytes;this.trim();return true
    }
    trim(){
      for(const [key,e] of this.entries){
        if(!e.pins&&(e.invalid||this.cacheBytes>this.config.cacheBytes||this.entries.size>this.config.cacheEntries)){
          this.entries.delete(key);this.cacheBytes-=e.bytes;if(!e.used)this.metrics.wasted+=e.bytes;e.value.dispose?.()
        }
      }
    }
    acquire(key){
      const e=this.entries.get(key);if(!e||e.invalid)return null;
      this.entries.delete(key);this.entries.set(key,e);e.pins++;e.used=true;this.metrics.hits++;
      let released=false;
      return {value:e.value,release:()=>{if(!released){released=true;e.pins--;this.trim()}}}
    }
    begin(key){this.active=key;clearTimeout(this.timer);return ++this.intent}
    current(key,intent){return this.active===key&&this.intent===intent}
    async promote(key,intent=this.begin(key)){
      if(!this.current(key,intent))return null;
      for(const [k,f] of this.flights){
        if(k===key)f.promoted=true;else f.abort.abort()
      }
      const flight=this.flights.get(key);
      if(flight){
        let timer;await Promise.race([flight.promise,new Promise(resolve=>{timer=setTimeout(()=>{flight.abort.abort();resolve(false)},300)})]);clearTimeout(timer)
      }
      return this.current(key,intent)?this.acquire(key):null
    }
    finish(key,intent){if(this.active===key&&(intent===undefined||this.intent===intent)){this.active=null;this.intent++;this.schedule()}}
    suspend(){this.enabled=false;clearTimeout(this.timer);for(const f of this.flights.values())f.abort.abort()}
    resume(){this.enabled=true;this.schedule()}
    reset(){
      this.epoch++;this.intent++;this.suspend();this.candidates=[];this.attempted.clear();this.active=null;
      for(const e of this.entries.values())e.invalid=true;
      this.trim();this.enabled=true
      // Consumed bytes remain charged for the lifetime of this scheduler.
    }
    report(hit){
      const bytes=this.metrics.consumed-this.reported.consumed,waste=this.metrics.wasted-this.reported.wasted;
      this.reported={consumed:this.metrics.consumed,wasted:this.metrics.wasted};
      return {prefetch_hit:!!hit,prefetch_bytes:bytes,prefetch_waste_bytes:waste}
    }
    snapshot(){return {...this.metrics,spent:this.spent,reserved:this.reserved,cacheBytes:this.cacheBytes,
      flights:this.flights.size,entries:this.entries.size}}
  }
  return {Scheduler,Generation,PlaybackError,withDeadline,failureClass,score,defaults,observePresentation};
});
