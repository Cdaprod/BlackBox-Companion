const test=require('node:test');
const assert=require('node:assert/strict');
const {Scheduler,Generation,score,withDeadline,failureClass}=require('../bridge/playback_core.js');
const candidate=(key,prepare,extra={})=>({key,ready:true,likelihood:.8,savings:200,bytes:32768,prepare,...extra});
const tick=()=>new Promise(r=>setTimeout(r,0));

test('requests time out and propagate cancellation to their transport',async()=>{
 let aborted=false;
 await assert.rejects(withDeadline(signal=>new Promise(()=>signal.addEventListener('abort',()=>{aborted=true})),10),
  e=>e.code==='TRANSPORT_TIMEOUT');
 assert.equal(aborted,true);
 assert.equal(failureClass({status:401}),'authorization');
 assert.equal(failureClass({status:429}),'admission_denied');
 assert.equal(failureClass({status:410}),'expired');
 const controller=new AbortController();
 const pending=withDeadline(()=>new Promise(()=>{}),1000,controller.signal);
 controller.abort();await assert.rejects(pending,e=>e.code==='USER_CANCELLED');
});
test('utility favors likely, useful, inexpensive ready media',()=>{
 const c=candidate('a',()=>{});
 assert.ok(score(c)>score({...c,likelihood:.1}));
 assert.ok(score(c)>score({...c,bytes:200000}));
 assert.equal(score({...c,savings:-1}),0);
 assert.throws(()=>new Scheduler({bytes:-1}));
});
test('only one speculative flight, promotion joins and consumes once',async()=>{
 const s=new Scheduler({delay:60000});let calls=0,complete;
 const prepare=async ctx=>{calls++;ctx.reserve(100);ctx.consume(40);
  await new Promise(r=>{complete=r});ctx.consume(60);return {url:'a'}};
 s.update([candidate('a',prepare),candidate('b',prepare),candidate('unready',prepare,{ready:false})]);
 s.pump();await tick();assert.equal(s.snapshot().flights,1);
 const promoted=s.promote('a');complete();const lease=await promoted;
 assert.equal(lease.value.url,'a');assert.equal(calls,1);
 assert.equal(s.snapshot().consumed,100);assert.equal(s.snapshot().reserved,0);
 lease.release();s.finish('a');s.suspend();
});
test('cancellation charges consumed bytes and releases reservations',async()=>{
 const s=new Scheduler({delay:60000});
 s.update([candidate('a',async ctx=>{ctx.reserve(100);ctx.consume(25);
  await new Promise((_,reject)=>ctx.signal.addEventListener('abort',()=>reject(Error('aborted'))));})]);
 s.pump();await tick();const flight=s.flights.get('a').promise;s.update([]);await flight;s.suspend();
 assert.equal(s.snapshot().spent,25);assert.equal(s.snapshot().reserved,0);
 assert.equal(s.snapshot().wasted,25);assert.equal(s.snapshot().entries,0);
});
test('budget rejects oversize and no unready source is invoked',async()=>{
 const s=new Scheduler({bytes:32,delay:60000});let calls=0;
 s.update([candidate('no',()=>{throw Error('not ready')},{ready:false}),
  candidate('a',ctx=>{calls++;ctx.reserve(33);return {}})]);
 s.pump();await s.flights.get('a').promise;s.suspend();
 assert.equal(calls,1);assert.equal(s.snapshot().spent,0);assert.equal(s.snapshot().entries,0);
});
test('100 selections keep pinned entries and bound ownership after reset',()=>{
 const s=new Scheduler({cacheBytes:30,cacheEntries:3,delay:60000}),g=new Generation();
 let disposed=0;const first=g.next(),leaseValue={dispose:()=>disposed++};
 s.put('pinned',leaseValue,10);const pin=s.acquire('pinned');
 for(let i=0;i<100;i++){
  const current=g.next();assert.equal(g.current(first),false);assert.equal(g.current(current),true);
  s.put('v'+i,{dispose:()=>disposed++},10);
  const lease=s.acquire('v'+i);assert.ok(lease);lease.release();
  assert.ok(s.snapshot().cacheBytes<=30);assert.ok(s.snapshot().entries<=3);
 }
 assert.ok(s.acquire('pinned'));s.reset();assert.equal(s.snapshot().entries,1);
 pin.release(); // The second pin is independently owned.
 const extra=s.entries.get('pinned');assert.equal(extra.pins,1);
 extra.pins--;s.trim();assert.equal(s.snapshot().entries,0);assert.equal(disposed,101);
});
test('an older selection cannot finish or acquire a newer intent for the same asset',async()=>{
 const s=new Scheduler({delay:60000});
 const old=s.begin('a'),current=s.begin('a');
 s.finish('a',old);assert.equal(s.current('a',current),true);
 assert.equal(await s.promote('a',old),null);
 s.finish('a',current);s.suspend();assert.equal(s.current('a',current),false);
 assert.throws(()=>new Scheduler({policy:'unknown'}));
});
test('reset invalidates a late result without changing newer state',async()=>{
 const s=new Scheduler({delay:60000});let complete,disposed=0;
 s.update([candidate('a',async ctx=>{ctx.reserve(10);await new Promise(r=>complete=r);
  return {dispose:()=>disposed++}})]);
 s.pump();await tick();const flight=s.flights.get('a').promise;s.reset();complete();await flight;s.suspend();
 assert.equal(disposed,1);assert.equal(s.snapshot().entries,0);assert.equal(s.snapshot().reserved,0);
});
test('presentation requires a frame, handles blocked play, and cleans up',async()=>{
 const {observePresentation}=require('../bridge/playback_core.js');
 class Video extends EventTarget{
  requestVideoFrameCallback(fn){this.frame=fn;return 1}
  cancelVideoFrameCallback(){this.frame=null}
  async play(){if(this.blocked){const e=Error('gesture');e.name='NotAllowedError';throw e}}
 }
 const video=new Video(),states=[];
 const observer=observePresentation(video,state=>states.push(state),{timeout:20});
 video.blocked=true;await observer.play();assert.deepEqual(states,['manual']);
 video.blocked=false;await observer.play();video.dispatchEvent(new Event('playing'));
 assert.deepEqual(states,['manual']);
 video.frame();assert.deepEqual(states,['manual','presented']);
 observer.stop();assert.equal(video.frame,null);
});
test('missing frame fails within the deadline and stopped observers stay silent',async()=>{
 const {observePresentation}=require('../bridge/playback_core.js');
 class Video extends EventTarget{requestVideoFrameCallback(fn){this.frame=fn;return 1}async play(){}}
 const video=new Video(),states=[];
 const observer=observePresentation(video,state=>states.push(state),{timeout:10});
 await observer.play();await new Promise(r=>setTimeout(r,25));assert.deepEqual(states,['failed']);
 observer.stop();video.frame();assert.deepEqual(states,['failed']);
});
