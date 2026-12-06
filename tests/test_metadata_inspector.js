const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const code=html.split('// BEGIN native metadata inspector')[1].split('// END native metadata inspector')[0];
async function tests(code,assert,print,Encoder){
 const asset={asset_id:'a'.repeat(64),revision:'r1',source:'apple_photos',privacy:{visibility:'private'},context:{description:'Derived description',concept_candidates:['workshop']}};
 const flags={live_provider_verified:false,writeback_allowed:false,media_written:false,render_authorized:false,publishing_allowed:false};
 const missing={...flags,state:'not_requested',observation:null};
 const queued={...flags,state:'queued',asset_id:asset.asset_id,source_revision:'r1',request_id:'b'.repeat(32),scope:['caption','favorite'],expires_at:220,observation:null};
 const observed={...queued,state:'completed',observation:{schema_version:1,basis:'assigned_agent_reported_photokit_read',observation_id:'c'.repeat(64),metadata_fingerprint:'d'.repeat(64),observed_at:100,fields:{caption:{state:'observed',value:'<b>Literal caption</b>'},favorite:{state:'observed',value:false}}}};
 const projection={...flags,schema_version:1,asset_id:asset.asset_id,source_revision:'r1',state:'registered_observation',authority:{native:{authority:'apple_photos'},semantic:{authority:'companion',merged_into_native:false},commercial:{authority:'companion_destination_workflow',merged_into_native:false}},native_fields:{display_filename:{state:'observed',value:'clip.mov'},pixel_width:{state:'partial',value:1080}}};
 const nodes=[];let now=100000,mono=0,timers=new Map(),counter=0,calls=[],replies=[];
 function node(tag){const n={tag,children:[],textContent:'',className:'',checked:false,disabled:false,isConnected:true,dataset:{},append(...x){this.children.push(...x)},replaceChildren(...x){this.children=x},remove(){this.isConnected=false},setAttribute(){}};nodes.push(n);return n}
 const document={hidden:false,documentElement:{classList:{contains:()=>false}},createElement:node,createTextNode:s=>({textContent:s}),addEventListener(){}};
 const $=()=>({classList:{contains:()=>false}});
 class AbortController{constructor(){this.signal={aborted:false}}abort(){this.signal.aborted=true}}
 const requestBridge=async(url,opts={})=>{calls.push({url,opts});const r=replies.shift();if(r===undefined)throw Error('Unexpected request '+url);if(r instanceof Error)throw r;return await r};
 const setTimeout=(fn,ms)=>{const key=++counter;timers.set(key,{fn,ms});return key};const clearTimeout=key=>timers.delete(key);
 class TestDate extends Date{static now(){return now}}
 const {metadataObservationView,metadataProjectionView,metadataScope,metadataTyped,metadataEvidenceRemaining,pollMetadataObservation,nativeMetadataInspector,closeMetadataInspector}=new Function('document','$','requestBridge','AbortController','setTimeout','clearTimeout','performance','Date','TextEncoder',code+'\nreturn {metadataObservationView,metadataProjectionView,metadataScope,metadataTyped,metadataEvidenceRemaining,pollMetadataObservation,nativeMetadataInspector,closeMetadataInspector}')(document,$,requestBridge,AbortController,setTimeout,clearTimeout,{now:()=>mono},TestDate,Encoder);
 assert.equal(metadataScope(['caption']),true);assert.equal(metadataScope(['caption','caption']),false);assert.equal(metadataScope(['location']),false);
 assert.equal(metadataTyped('favorite',false),true);assert.equal(metadataTyped('favorite',0),false);assert.equal(metadataTyped('original_filename','../a.mov'),false);assert.equal(metadataTyped('keywords',['a','a']),false);assert.equal(metadataTyped('caption','é'.repeat(2049)),false);
 assert.equal(metadataTyped('caption','bad\uD800'),false);assert.equal(metadataTyped('keywords',['bad\uDC00']),false);assert.equal(metadataTyped('original_filename','broken\uD800.mov'),false);assert.equal(metadataTyped('caption','valid 😀'),true);
 assert.equal(metadataProjectionView(projection,asset),projection);assert.throws(()=>metadataProjectionView({...projection,source_revision:'r2'},asset));
 assert.equal(metadataObservationView(observed,asset).observation.fields.favorite.value,false);
 assert.throws(()=>metadataObservationView({...observed,writeback_allowed:true},asset));assert.throws(()=>metadataObservationView({...observed,scope:['caption']},asset));assert.throws(()=>metadataObservationView({...queued,observation:observed.observation},asset));assert.throws(()=>metadataObservationView({...queued,request_id:'f'.repeat(32)},asset,queued));
 assert.equal(metadataEvidenceRemaining(observed.observation,100000),300000);assert.equal(metadataEvidenceRemaining(observed.observation,400000),0);assert.equal(metadataEvidenceRemaining(observed.observation,99999),0);
 let alive=true,reads=0,updates=[];
 const config={clock:()=>mono,alive:()=>alive,wait:async ms=>{mono+=ms},read:async()=>({state:++reads===2?'completed':'claimed'}),update:r=>updates.push(r.state)};
 assert.equal(await pollMetadataObservation(config),'terminal');assert.deepEqual(updates,['claimed','completed']);
 mono=0;reads=0;updates=[];assert.equal(await pollMetadataObservation({...config,read:async()=>{reads++;return {state:'queued'}},maxReads:2}),'budget');assert.equal(reads,2);
 mono=0;updates=[];assert.equal(await pollMetadataObservation({...config,read:async()=>{alive=false;return {state:'completed'}}}),'stopped');assert.deepEqual(updates,[]);
 const card=node('article');card.mediaBody=node('div');
 const flush=async()=>{for(let i=0;i<40;i++)await Promise.resolve()};
 const text=n=>[n.textContent||'',...(n.children||[]).map(text)].join(' ');
 replies.push(missing,projection);const inspector=nativeMetadataInspector(asset,card);await flush();
 const button=name=>nodes.find(n=>n.tag==='button'&&n.textContent===name);
 const start=button('Request selected fields'),recover=button('Check / recover metadata'),cancel=button('Cancel / clear observation');
 const inputs=nodes.filter(n=>n.tag==='input'),caption=inputs[5],favorite=inputs[3],consent=inputs[7];
 assert.equal(start.disabled,true);assert.equal(calls.filter(x=>x.opts.method==='POST').length,0);
 caption.checked=true;caption.onchange();consent.checked=true;consent.onchange();assert.equal(start.disabled,false);
 favorite.checked=true;favorite.onchange();assert.equal(start.disabled,true);consent.checked=true;consent.onchange();
 replies.push(new Error('offline'));await start.onclick();assert.equal(start.disabled,true);assert.deepEqual(JSON.parse(calls.at(-1).opts.body).fields,['favorite','caption']);
 await start.onclick();assert.equal(calls.filter(x=>x.opts.method==='POST').length,1);
 let late;const pending=new Promise(resolve=>{late=resolve});
 replies.push(queued,projection,pending);await recover.onclick();await flush();assert.equal(cancel.disabled,false);const signal=calls.at(-1).opts.signal;
 replies.push({...queued,state:'cancelled'});await cancel.onclick();assert.equal(signal.aborted,true);
 late(observed);await flush();assert.equal(text(inspector.panel).includes('<b>'),false);
 replies.push(observed,projection);await recover.onclick();assert.equal(text(inspector.panel).includes('<b>Literal caption</b>'),true);
 assert.equal(text(inspector.panel).includes('No'),true);
 const expiry=[...timers.values()].find(t=>t.ms===300000);assert.equal(!!expiry,true);expiry.fn();assert.equal(text(inspector.panel).includes('<b>'),false);
 let slowResolve;replies.push(new Promise(resolve=>{slowResolve=resolve}));const beforeSlow=calls.length;const slowRecovery=recover.onclick();await flush();const slowTimeout=[...timers.values()].find(t=>t.ms===5000);assert.equal(!!slowTimeout,true);slowTimeout.fn();slowResolve(observed);await slowRecovery;assert.equal(calls.length,beforeSlow+1);assert.equal(text(inspector.panel).includes('Registry or status unavailable'),true);
 let finish;replies.push(new Promise(resolve=>{finish=resolve}));const recovery=recover.onclick();await flush();
 closeMetadataInspector();finish(observed);await recovery;assert.equal(inspector.panel.children.length,0);assert.equal(inspector.panel.isConnected,false);assert.equal(calls.filter(x=>x.opts.method==='DELETE').length,1);assert.equal(replies.length,0);
 print('Metadata inspector: scope, typed evidence, authority flags, recovery, cancel race, expiry and close checks passed')
}
tests(code,assert,console.log,TextEncoder).catch(error=>{console.error(error);process.exitCode=1});
