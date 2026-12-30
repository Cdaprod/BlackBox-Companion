/* Shared player adapter. No telemetry operation is awaited by playback. */
(function(){
 const random=(n)=>{const b=new Uint8Array(n);crypto.getRandomValues(b);return Array.from(b,x=>x.toString(16).padStart(2,'0')).join('')};
 window.BlackBoxQoE={begin({asset,platform,send,profile='standard',build='unknown',widget='unknown'}){
  if(!/^(?:[0-9a-f]{32}|[0-9a-f]{64})$/.test(asset)||!globalThis.crypto?.getRandomValues)return null;
  const session=random(16),trace=session,span=random(8),start=performance.now();
  let sequence=0,buffer=[],timer=null,ended=false,flushBusy=false;
  const base={schema_version:1,session_id:session,trace_id:trace,span_id:span,asset_id:asset,
   platform,profile,build,widget_revision:widget,clock_domain:'client'};
  function flush(){
   if(timer!==null){clearTimeout(timer);timer=null}
   if(flushBusy||!buffer.length)return;
   const batch=buffer.splice(0,64);flushBusy=true;
   Promise.resolve().then(()=>send(batch)).catch(()=>{}).finally(()=>{flushBusy=false;if(buffer.length)flush()})
  }
  function emit(kind,fields={}){
   if(sequence>=1000)return;
   buffer.push({...base,sequence:sequence++,kind,monotonic_ms:performance.now(),...fields});
   if(platform==='mcp'){
    if(buffer.length>=48||kind==='first_frame'||kind==='terminal'||kind==='replay')flush();
   }else if(buffer.length>=16||kind==='terminal')flush();
   else if(timer===null)timer=setTimeout(flush,500)
  }
  function state(s){emit('state',{state:s})}
  function finish(outcome,error='none',cancellation=null){
   if(ended)return;ended=true;
   state(outcome==='success'?'ENDED':outcome==='cancelled'?'CANCELLED':'FAILED');
   emit('terminal',{outcome,error,...(cancellation?{cancellation}:{})});flush()
  }
  function fail(reason){
   const disk=['filesystem_reserve','temporary_budget'].includes(reason);
   const denied=disk||['policy_paused','daily_budget','hourly_limit','concurrency_limit','source_size_limit','source_or_scope_denied'].includes(reason);
   const error=disk?'disk_budget':reason==='source_size_limit'?'source_budget':
    denied?'admission_denied':reason==='encoder_timeout'?'timeout':
    reason?.startsWith('encoder_')?'encoder':reason==='cancelled'?'cancelled':'source_unavailable';
   finish(denied?'denied':reason==='cancelled'?'cancelled':'failure',error)
  }
  function bind(video,signal){
   let first=false,played=false,seek=null,replay=null,waiting=false;
   const on=(name,fn)=>video.addEventListener(name,fn,{signal});
   const frame=(measurement)=>{if(first)return;first=true;
    emit('first_frame',{elapsed_ms:Math.min(600000,performance.now()-start),measurement})};
   on('loadedmetadata',()=>{
    state('DECODING');
    if(video.videoWidth&&video.videoHeight)emit('stage',{stage:'decoder',
      width:video.videoWidth,height:video.videoHeight,
      orientation:video.videoHeight>video.videoWidth?'portrait':'landscape',
      ...(Number.isFinite(video.duration)?{duration_ms:Math.min(86400000,video.duration*1000)}:{})})
   });
   on('loadeddata',()=>{if(!video.requestVideoFrameCallback)frame('decoded')});
   const surface=video.closest('.mf-surface')||video;
   let expanded=false;
   const viewport=()=>{const active=document.fullscreenElement===surface||surface.classList.contains('mf-viewport')||surface.spatialMode==='expanded';
    if(active&&!expanded)emit('fullscreen',{outcome:'success'});expanded=active};
   document.addEventListener('fullscreenchange',viewport,{signal});
   surface.addEventListener('companion:viewport',viewport,{signal});
   surface.addEventListener('fullscreenerror',()=>emit('fullscreen',{outcome:'failure'}),{signal});
   let frameId=null;
   if(video.requestVideoFrameCallback)frameId=video.requestVideoFrameCallback(()=>frame('presented'));
   on('playing',()=>{
    if(seek!==null)return;
    state('PLAYING');waiting=false;
    if(replay!==null){emit('replay',{elapsed_ms:Math.min(600000,performance.now()-replay)});replay=null}
    played=true;
   });
   on('waiting',()=>{if(played&&!video.paused&&seek===null&&!waiting){state('BUFFERING');waiting=true}});
   on('stalled',()=>{if(played&&!video.paused&&seek===null&&!waiting){state('BUFFERING');waiting=true}});
   on('pause',()=>{if(!video.ended&&seek===null)state('PAUSED')});
   on('play',()=>{if(played&&video.currentTime<0.1)replay=performance.now()});
   on('seeking',()=>{seek=performance.now();state('SEEKING')});
   on('seeked',()=>{if(seek!==null){emit('seek',{elapsed_ms:Math.min(600000,performance.now()-seek)});seek=null}
    state(video.paused?'PAUSED':'PLAYING')});
   on('ended',()=>{const q=video.getVideoPlaybackQuality?.();
    if(q)emit('frames',{total_frames:q.totalVideoFrames,dropped_frames:q.droppedVideoFrames});
    // Keep the session replayable; completion is reported on teardown.
    state('ENDED');ended=true;emit('terminal',{outcome:'success'});flush()
   });
   on('error',()=>finish('failure','decoder'));
   signal?.addEventListener('abort',()=>{if(frameId!==null)video.cancelVideoFrameCallback?.(frameId)}, {once:true});
  }
  state('REQUESTED');state('CACHE_LOOKUP');if(platform==='mcp')flush();
  return {session,emit,state,finish,fail,bind,flush,elapsed:()=>performance.now()-start}
 }};
})();
