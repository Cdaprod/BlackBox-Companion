/* Companion: virtual media viewport, not a second semantic catalog. */
(function(){
"use strict";
function mount(){
 const hostAPI=window.CompanionLibraryHost;if(!hostAPI)return;
 const {requestBridge,bridgeConfig,resetMediaCollection,mediaAssetCard,assetContextEditor,enqueueMediaCard}=hostAPI;
 const $=id=>document.getElementById(id);
 const results=document.getElementById('library-grid-host');
 if(!results||document.getElementById('library-overview'))return;
 const el=(tag,cls,text)=>{const x=document.createElement(tag);if(cls)x.className=cls;if(text)x.textContent=text;return x};
 const host=el('section'),bar=el('div'),summary=el('small'),viewport=el('div'),extent=el('div'),canvas=el('canvas'),detail=el('div');
 host.id='library-overview';host.style.cssText='margin:12px 0;min-width:0';
 bar.style.cssText='display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0';
 const filter=el('select','input'),zoom=el('input'),label=el('span'),refresh=el('button','btn small','Refresh grid');
 const help=el('p','muted','Select any tile to inspect or play the original. Posters load only for visible media; missing previews never trigger a cloud download.');
 filter.setAttribute('aria-label','Media type');
 for(const [v,t] of [['all','All media'],['video','Videos'],['image','Images']])filter.add(new Option(t,v));
 zoom.type='range';zoom.min='0';zoom.max='5';zoom.value='4';zoom.setAttribute('aria-label','Grid zoom');
 viewport.style.cssText='position:relative;overflow:auto;height:66vh;min-height:320px;border-radius:10px;background:#20252c;overscroll-behavior:contain;touch-action:pan-y';
 viewport.tabIndex=0;viewport.setAttribute('aria-label','Media library viewport');extent.style.cssText='width:1px;pointer-events:none';
 canvas.style.cssText='position:absolute;left:0;display:block;touch-action:pan-y';summary.style.display='block';
 bar.append(filter,label,zoom,refresh);viewport.append(extent,canvas);host.append(bar,help,summary,viewport,detail);results.append(host);
 const ctx=canvas.getContext('2d',{alpha:false});
 if(!ctx){host.remove();$('library-grid-status').textContent='Grid rendering unavailable on this device.';return}
 let active=false,total=0,epoch=0,raf=0,cell=48,cols=1,width=0,height=0,selected='',focus=0,pinch=null;
 const pages=new Map(),images=new Map(),pending=new Map(),retry=new Map();
 let bytes=0,desired=new Set();
 const PAGE=512,MAX_BYTES=64*1024*1024,MAX_REQUESTS=4;
 const pageAt=i=>Math.floor(i/PAGE)*PAGE,itemAt=i=>pages.get(pageAt(i))?.[i%PAGE];
 function schedule(){if(active&&!raf)raf=requestAnimationFrame(()=>{raf=0;render()})}
 function evict(key){const e=images.get(key);if(e){e.bitmap.close?.();bytes-=e.bytes;images.delete(key)}}
 function retain(key,bitmap,ready=null){evict(key);const n=bitmap.width*bitmap.height*4;images.set(key,{bitmap,ready,bytes:n});bytes+=n;
  while(bytes>MAX_BYTES||images.size>256)evict(images.keys().next().value)}
 function touch(key){const e=images.get(key);if(e){images.delete(key);images.set(key,e)}return e}
 function due(key){return !pending.has(key)&&(retry.get(key)||0)<=Date.now()}
 function begin(key,task){
  if(!active||pending.size>=MAX_REQUESTS||!due(key))return;
  const controller=new AbortController(),generation=epoch;pending.set(key,controller);
  Promise.resolve().then(()=>task(controller.signal,generation)).catch(e=>{if(e.name!=='AbortError'&&generation===epoch){retry.set(key,Date.now()+8000);summary.textContent='Library resources temporarily unavailable; retrying visible window.'}})
   .finally(()=>{if(pending.get(key)===controller)pending.delete(key);if(generation===epoch)schedule()});
 }
 const api=(path,options={})=>fetch(bridgeConfig().url+path,{credentials:'same-origin',...options});
 async function decode(response){
  const blob=await response.blob();
  if(typeof createImageBitmap==='function')return createImageBitmap(blob);
  const url=URL.createObjectURL(blob);try{const img=new Image();img.src=url;await img.decode();return img}finally{URL.revokeObjectURL(url)}
 }
 function loadPage(start){
  const key='page:'+start;desired.add(key);if(pages.has(start)||!due(key))return;
  begin(key,async(signal,generation)=>{
   const r=await requestBridge('/api/media/library/index?offset='+start+'&limit='+PAGE+'&media_type='+encodeURIComponent(filter.value),{signal});
   if(generation!==epoch||signal.aborted)return;
   if(!Array.isArray(r.items)||r.items.length>PAGE||!Number.isSafeInteger(r.total)||r.total<0)throw Error('Invalid library window');
   total=r.total;pages.set(start,r.items);retry.delete(key);
   while(pages.size>16){const old=[...pages.keys()].find(k=>!desired.has('page:'+k));if(old===undefined)break;pages.delete(old)}
  });
 }
 function poster(a){
  const key='poster:'+a.asset_id+':'+a.revision;desired.add(key);const old=touch(key);
  if(!old&&due(key))begin(key,async(signal,generation)=>{
   const r=await api('/api/media/library/thumbnail/'+encodeURIComponent(a.asset_id)+'?revision='+encodeURIComponent(a.revision),{signal});
   if(r.status===401||r.status===403){hide();return}
   if(r.status!==200){retry.set(key,Date.now()+(r.status===202?2500:30000));return}
   const bitmap=await decode(r);if(signal.aborted||generation!==epoch){bitmap.close?.();return}retain(key,bitmap);retry.delete(key)
  });
  return old;
 }
 function atlas(start,tier){
  const refs=Array.from({length:Math.min(64,total-start)},(_,i)=>itemAt(start+i));
  if(!refs.length||refs.some(x=>!x))return null;
  // Include exact current identities so a shifted/revised catalog cannot reuse
  // an earlier tile under the same numeric offset.
  const key='atlas:'+tier+':'+refs.map(a=>a.asset_id+':'+a.revision).join('|');desired.add(key);const old=touch(key);
  if((!old||old.ready.includes('0'))&&due(key))begin(key,async(signal,generation)=>{
   const r=await api('/api/media/library/atlas',{method:'POST',headers:{'Content-Type':'application/json'},signal,body:JSON.stringify({size:tier,items:refs.map(a=>({asset_id:a.asset_id,revision:a.revision}))})});
   if(r.status===401||r.status===403){hide();return}
   if(r.status!==200){retry.set(key,Date.now()+6000);return}
   const ready=r.headers.get('X-Atlas-Ready')||'';
   if(ready.length!==refs.length)throw Error('Invalid atlas mask');
   const bitmap=await decode(r);if(signal.aborted||generation!==epoch){bitmap.close?.();return}
   retain(key,bitmap,ready);retry.set(key,Date.now()+4500);
  });
  return old;
 }
 function layout(){
  width=Math.max(1,viewport.clientWidth);height=Math.max(1,viewport.clientHeight);
  const sizes=[0,24,48,80,128,200];cell=sizes[+zoom.value]||Math.max(2,Math.sqrt(width*height/Math.max(1,total)));
  cols=Math.max(1,Math.floor(width/cell));cell=width/cols;
  extent.style.height=Math.max(height,Math.ceil(total/cols)*cell)+'px';
  const dpr=Math.min(3,window.devicePixelRatio||1),w=Math.ceil(width*dpr),h=Math.ceil(height*dpr);
  if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;canvas.style.width=width+'px';canvas.style.height=height+'px'}
  ctx.setTransform(dpr,0,0,dpr,0,0);ctx.imageSmoothingEnabled=true;ctx.imageSmoothingQuality="high";label.textContent=+zoom.value===0?'Fit catalog':Math.round(cell)+' px';
 }
 function render(){
  if(!active||!viewport.clientWidth||!viewport.clientHeight)return;
  desired=new Set();layout();
  const top=viewport.scrollTop;canvas.style.top=top+'px';ctx.fillStyle='#20252c';ctx.fillRect(0,0,width,height);
  const first=Math.max(0,(Math.floor(top/cell)-1)*cols),last=Math.min(total,(Math.ceil((top+height)/cell)+1)*cols);
  if(!total)loadPage(0);
  // On fit-to-catalog, do not enqueue every page at once. Draw the complete
  // geometric extent; fetch only a bounded working window around focus.
  const pageStarts=[];
  for(let start=pageAt(first);start<last;start+=PAGE)pageStarts.push(start);
  pageStarts.sort((a,b)=>Math.abs(a-focus)-Math.abs(b-focus));
  for(const start of pageStarts.slice(0,16))loadPage(start);
  let readyCount=0,available=0;const tiles=new Map(),dense=cell<=64,tier=cell<=8?16:cell<=16?64:128;
  // All asset positions are represented geometrically, but decoded image
  // residency and network admission remain bounded.
  if(cell<5){ctx.fillStyle='#303943';ctx.fillRect(0,0,width,height)}
  for(let i=first;i<last;i++){
   const a=itemAt(i),x=(i%cols)*cell,y=Math.floor(i/cols)*cell-top,pad=cell<10?0:1;
   if(!a&&cell<5)continue;
   ctx.fillStyle=a?.asset_id===selected?'#b38448':a?'#38424c':'#2a3037';ctx.fillRect(x+pad,y+pad,Math.max(1,cell-2*pad),Math.max(1,cell-2*pad));
   if(!a)continue;available++;
   if(dense){
    const start=Math.floor(i/64)*64;
    if(!tiles.has(start))tiles.set(start,atlas(start,tier));
    const e=tiles.get(start),j=i-start;
    if(e?.ready[j]==='1'){ctx.drawImage(e.bitmap,(j%8)*tier,Math.floor(j/8)*tier,tier,tier,x+pad,y+pad,cell-2*pad,cell-2*pad);readyCount++}
   }else{
    const e=poster(a);if(e){const b=e.bitmap,s=Math.min(1,(cell-2*pad)/b.width,(cell-2*pad)/b.height),w=b.width*s,h=b.height*s;ctx.drawImage(b,x+(cell-w)/2,y+(cell-h)/2,w,h);readyCount++}
    if(!e&&cell>=80){ctx.fillStyle='#b6c3ce';ctx.font='11px system-ui';ctx.textAlign='center';ctx.fillText(a.media_type==='video'?'Video · poster pending':'Photo · poster pending',x+cell/2,y+cell/2);ctx.textAlign='start'}
    if(cell>=100){ctx.fillStyle='rgba(0,0,0,.65)';ctx.fillRect(x+1,y+cell-20,cell-2,19);ctx.fillStyle='white';ctx.font='10px system-ui';ctx.save();ctx.beginPath();ctx.rect(x+3,y+cell-20,cell-6,19);ctx.clip();ctx.fillText(a.filename,x+4,y+cell-7);ctx.restore()}
   }
  }
  for(const [key,controller] of pending)if(!desired.has(key))controller.abort();
  for(const [key] of retry)if(!desired.has(key)&&!images.has(key)&&!pending.has(key))retry.delete(key);
  summary.textContent=total.toLocaleString()+' references · '+(total?first+1:0).toLocaleString()+'–'+last.toLocaleString()+' · '+readyCount.toLocaleString()+'/'+available.toLocaleString()+' loaded posters · Originals remain at source';
 }
 function changeZoom(value,anchor=height/2){
  if(!active)return;
  const index=Math.max(0,Math.min(total-1,Math.floor((viewport.scrollTop+anchor)/cell)*cols+Math.floor(cols/2)));
  focus=index;zoom.value=String(Math.max(0,Math.min(5,value)));layout();viewport.scrollTop=Math.max(0,Math.floor(index/cols)*cell-anchor);schedule()
 }
 async function inspect(index){
  if(index<0||index>=total)return;focus=index;
  const a=itemAt(index);if(!a){loadPage(pageAt(index));schedule();return}
  selected=a.asset_id;schedule();const generation=epoch;
  resetMediaCollection(detail);const status=el('p','','Loading persisted asset context…');detail.append(status);
  try{
   const r=await requestBridge('/api/media/card-context?asset_ids='+encodeURIComponent(a.asset_id));
   if(!active||generation!==epoch||selected!==a.asset_id)return;
   const data=r.assets?.[0];if(!data||data.revision!==a.revision)throw Error('Source changed; refresh grid');
   const asset={...a,...data},card=mediaAssetCard(asset);detail.replaceChildren(card);card.mediaVisible=true;enqueueMediaCard?.(card);
   // All providers use the shared media card inspector and verified playback path.
   const context=el('button','btn small','Context & privacy');context.onclick=()=>assetContextEditor(asset,card).catch(e=>summary.textContent=e.message);card.mediaBody.append(context);detail.scrollIntoView({block:'nearest',behavior:'smooth'})
    if(asset.media_type==='video'){
     const related=el('button','btn small','Find related footage'),panel=el('section');
     panel.setAttribute('aria-live','polite');
     const current=()=>active&&generation===epoch&&selected===a.asset_id&&detail.contains(card);
     const endpoint='/api/media/assets/'+encodeURIComponent(a.asset_id)+'/seed-discovery';
     related.onclick=async()=>{
      related.disabled=true;panel.replaceChildren(el('p','muted','Checking current visual evidence…'));
      try{
       const found=await requestBridge(endpoint+'?revision='+encodeURIComponent(a.revision));
       if(!current())return;
       if(found.seed_asset_id!==a.asset_id||found.seed_revision!==a.revision)throw Error('Seed source changed; refresh');
       panel.replaceChildren(el('p','muted',found.sources?.length?found.sources.length+' related recordings · '+found.scene_intervals.length+' review windows. Similarity is not proof of a shared event.':'No current related recordings. Existing evidence may still be processing.'));
       for(const source of found.sources||[]){
        const date=Number.isFinite(source.capture_time_ms)?new Date(source.capture_time_ms).toLocaleDateString():'Capture date unknown';
        panel.append(el('p','muted',date+' · '+(source.scene_intervals?.length||0)+' review windows · '+(source.evidence?.[0]?.excerpt||'Visual candidate')));
       }
       if(found.candidate_id&&found.sources?.length>=2){
        const save=el('button','btn small','Save reviewed group');
        save.onclick=async()=>{
         save.disabled=true;
         try{
          const saved=await requestBridge(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:a.revision,candidate_id:found.candidate_id,confirmed:true})});
          if(!current())return;
          const chapters=await requestBridge('/api/media/relationships/collections/'+encodeURIComponent(saved.relationship_id)+'/chapters');
          if(current())panel.append(el('p','muted','Saved to Projects · '+chapters.chapter_count+' chapters · '+chapters.scene_count+' review scenes. No render or upload authorized.'));
         }catch(e){if(current()){panel.append(el('p','muted',e.message));save.disabled=false}}
        };
        panel.append(save);
       }
      }catch(e){if(current())panel.replaceChildren(el('p','muted',e.message))}
      finally{if(current())related.disabled=false}
     };
     card.mediaBody.append(related,panel);
    }
  }catch(e){status.textContent=e.message}
 }
 function clear(){epoch++;for(const c of pending.values())c.abort();pending.clear();pages.clear();retry.clear();for(const k of [...images.keys()])evict(k);total=0;selected='';focus=0;viewport.scrollTop=0;resetMediaCollection(detail)}
 function show(){if(active){schedule();return}active=true;clear();viewport.hidden=false;summary.hidden=false;detail.hidden=false;filter.hidden=false;zoom.hidden=false;label.hidden=false;refresh.hidden=false;loadPage(0);schedule()}
 function hide(){active=false;clear();viewport.hidden=true;summary.hidden=true;detail.hidden=true;filter.hidden=true;zoom.hidden=true;label.hidden=true;refresh.hidden=true;}
 filter.onchange=()=>{clear();loadPage(0);schedule()};refresh.onclick=()=>{clear();loadPage(0);schedule()};zoom.oninput=()=>changeZoom(+zoom.value);
 viewport.addEventListener('scroll',()=>{focus=Math.floor(viewport.scrollTop/cell)*cols;schedule()},{passive:true});
 viewport.addEventListener('wheel',e=>{if(e.ctrlKey||e.metaKey){e.preventDefault();changeZoom(+zoom.value+(e.deltaY<0?1:-1),e.offsetY)}},{passive:false});
 viewport.addEventListener('touchstart',e=>{if(e.touches.length===2)pinch={distance:Math.hypot(e.touches[0].clientX-e.touches[1].clientX,e.touches[0].clientY-e.touches[1].clientY),value:+zoom.value}},{passive:true});
 viewport.addEventListener('touchmove',e=>{if(pinch&&e.touches.length===2){e.preventDefault();const d=Math.hypot(e.touches[0].clientX-e.touches[1].clientX,e.touches[0].clientY-e.touches[1].clientY);changeZoom(pinch.value+Math.round(Math.log2(d/Math.max(1,pinch.distance))*2))}},{passive:false});
 viewport.addEventListener('touchend',()=>{pinch=null},{passive:true});
 canvas.addEventListener('click',e=>{const r=canvas.getBoundingClientRect();inspect(Math.floor((e.clientY-r.top+viewport.scrollTop)/cell)*cols+Math.floor((e.clientX-r.left)/cell))});
 viewport.addEventListener('keydown',e=>{if(e.key==='Enter'){inspect(focus);return}const delta={ArrowRight:1,ArrowLeft:-1,ArrowDown:cols,ArrowUp:-cols}[e.key];if(delta){e.preventDefault();focus=Math.max(0,Math.min(total-1,focus+delta));viewport.scrollTop=Math.floor(focus/cols)*cell;schedule()}});
 new ResizeObserver(schedule).observe(viewport);
 new MutationObserver(()=>{if($('view-library').classList.contains('hidden')){if(active)hide()}else if(active)schedule()}).observe($('view-library'),{attributes:true,attributeFilter:['class']});
 setInterval(()=>{if(active&&!document.hidden)schedule()},2500);
 hide();
 window.CompanionLibraryGrid={get active(){return active},show,hide};
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mount,{once:true});else mount();
})();
