const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const code=html.split('// BEGIN native metadata inspector')[1].split('// END native metadata inspector')[0];
async function tests(code,assert,print,Encoder){
 const asset={asset_id:'a'.repeat(64),revision:'r1',source:'apple_photos',context:{description:'Existing context'}};
 const flags={live_provider_verified:false,writeback_allowed:false,media_written:false,render_authorized:false,publishing_allowed:false};
 const projection={...flags,schema_version:1,asset_id:asset.asset_id,source_revision:'r1',state:'registered_observation',authority:{native:{authority:'apple_photos'},semantic:{authority:'companion',merged_into_native:false},commercial:{authority:'companion_destination_workflow',merged_into_native:false}},native_fields:{}};
 const missing={...flags,state:'not_requested',observation:null};
 const hash=c=>c.repeat(64),ref={record_id:'sample:1',record_fingerprint:hash('e'),kind:'sampled_description',start_seconds:0,end_seconds:2};
 const candidate=value=>({value,basis:'repeated_inferred_visual_concept',evidence:[ref]});
 const empty={state:'empty',value:null};
 const original=['Workshop','WORKSHOP','Hand Tools'];
 const p={...flags,media_accessed:false,inference_invoked:false,review_required:true,schema_version:1,policy:'metadata-comparison-v1',authority:'companion_local_comparison',asset_id:asset.asset_id,source_revision:'r1',comparison_id:hash('b'),proposal_id:hash('c'),evidence_snapshot_id:hash('d'),checked_at:100,native_observation_id:hash('f'),native_metadata_fingerprint:hash('a'),native_observed_at:100,native_expires_at:400,caption:{native:empty,proposal:{state:'proposed',reason:'verbatim_sampled_description',value:'<b>Literal proposed caption</b>',evidence:[ref]},action:'review_addition'},keywords:{native:{state:'observed',value:original},proposals:{state:'proposed',reason:'attributed_existing_evidence',items:[candidate('workshop'),candidate('fabrication'),candidate('electronics')]},additions:[candidate('fabrication'),candidate('electronics')],duplicates:[candidate('workshop')],remaining_capacity:61},caption_candidates:[],operator_context:[],warnings:[]};
 let now=100000,mono=0,timers=new Map(),serial=0,calls=[],replies=[];
 const nodes=[];
 function node(tag){const n={tag,children:[],textContent:'',checked:false,disabled:false,isConnected:true,dataset:{},append(...v){this.children.push(...v)},replaceChildren(...v){for(const child of this.children)detach(child);this.children=v},remove(){detach(this)},setAttribute(){}};nodes.push(n);return n}
 function detach(n){n.isConnected=false;for(const c of n.children||[])detach(c)}
 const document={hidden:false,documentElement:{classList:{contains:()=>false}},createElement:node,createTextNode:s=>({textContent:s}),addEventListener(){}};
 const $=()=>({classList:{contains:()=>false}});
 const setTimeout=(fn,ms)=>{const id=++serial;timers.set(id,{fn,ms});return id},clearTimeout=id=>timers.delete(id);
 class AbortController{constructor(){this.signal={aborted:false}}abort(){this.signal.aborted=true}}
 class TestDate extends Date{static now(){return now}}
 const requestBridge=async(url,opts={})=>{calls.push({url,opts});if(!replies.length)throw Error('Unexpected request');const r=replies.shift();if(r instanceof Error)throw r;return await r};
 const {comparisonView,comparisonPreview,comparisonFresh,nativeMetadataInspector,closeMetadataInspector}=new Function('document','$','requestBridge','AbortController','setTimeout','clearTimeout','performance','Date','TextEncoder',code+'\nreturn {comparisonView,comparisonPreview,comparisonFresh,nativeMetadataInspector,closeMetadataInspector}')(document,$,requestBridge,AbortController,setTimeout,clearTimeout,{now:()=>mono},TestDate,Encoder);
 assert.equal(comparisonView(p,asset),p);
 assert.deepEqual(comparisonPreview(p,{caption:false,keywords:[]}),{caption:null,keywords:original,writeback_allowed:false});
 assert.deepEqual(comparisonPreview(p,{caption:true,keywords:['electronics']}),{caption:p.caption.proposal.value,keywords:[...original,'electronics'],writeback_allowed:false});
 assert.throws(()=>comparisonPreview(p,{caption:false,keywords:['workshop']}));
 assert.throws(()=>comparisonPreview(p,{caption:false,keywords:['electronics','electronics']}));
 assert.throws(()=>comparisonPreview({...p,keywords:{...p.keywords,remaining_capacity:0}},{caption:false,keywords:['electronics']}));
 const preserved={...p,caption:{...p.caption,native:{state:'observed',value:'Exact existing caption'},action:'preserve_existing'}};
 assert.equal(comparisonView(preserved,asset),preserved);
 assert.equal(comparisonPreview(preserved,{caption:false,keywords:[]}).caption,'Exact existing caption');
 assert.throws(()=>comparisonPreview(preserved,{caption:true,keywords:[]}));
 const unknown={state:'unsupported',value:null};
 const blocked={...p,caption:{...p.caption,native:unknown,action:'blocked'},keywords:{...p.keywords,native:unknown,additions:[],duplicates:[],remaining_capacity:0}};
 assert.equal(comparisonView(blocked,asset),blocked);assert.deepEqual(comparisonPreview(blocked,{caption:false,keywords:[]}),{caption:null,keywords:null,writeback_allowed:false});
 for(const change of [{source_revision:'r2'},{writeback_allowed:true},{native_expires_at:399},{checked_at:400},{native_observation_id:null},{caption:{...preserved.caption,action:'review_addition'}},{keywords:{...p.keywords,remaining_capacity:64}}])assert.throws(()=>comparisonView({...p,...change},asset));
 assert.equal(comparisonFresh(p,100000,0,0),true);assert.equal(comparisonFresh(p,400000,0,0),false);assert.equal(comparisonFresh(p,99999,0,0),false);assert.equal(comparisonFresh(p,100000,15000,0),false);assert.equal(comparisonFresh(p,100000,0,60000),false);
 const flush=async()=>{for(let i=0;i<40;i++)await Promise.resolve()};
 const text=n=>[n.textContent||'',...(n.children||[]).map(text)].join(' ');
 const card=node('article');card.mediaBody=node('div');replies.push(missing,projection);
 const inspector=nativeMetadataInspector(asset,card);await flush();
 const btn=nodes.find(n=>n.tag==='button'&&n.textContent==='Check metadata comparison');
 assert.equal(btn.disabled,false);assert.equal(calls.length,2);
 replies.push(p);await btn.onclick();await flush();
 const choice=name=>nodes.filter(n=>n.tag==='label'&&n.isConnected&&text(n).includes(name)).at(-1)?.children[0];
 const caption=choice('Review proposed caption addition');assert.equal(caption.checked,false);caption.checked=true;caption.onchange();
 const keyword=choice('Review addition: fabrication');keyword.checked=true;keyword.onchange();
 assert.equal(text(inspector.panel).includes('Workshop · WORKSHOP · Hand Tools · fabrication'),true);
 assert.equal(text(inspector.panel).includes('not saved or authorized'),true);
 // Same evidence keeps selection; changed evidence clears and does not adopt new proposal.
 const tick=async(reply)=>{const pair=[...timers].find(([,v])=>v.ms===10000);assert.equal(!!pair,true);timers.delete(pair[0]);mono+=10000;now+=10000;replies.push(reply);pair[1].fn();await flush()};
 await tick({...p,checked_at:110});assert.equal(choice('Review addition: fabrication').checked,true);
 await tick({...p,checked_at:120,comparison_id:hash('9')});assert.equal(text(inspector.panel).includes('Evidence changed; all review selections cleared'),true);assert.equal(choice('Review addition: fabrication'),undefined);
 replies.push({...p,checked_at:120});await btn.onclick();assert.equal(choice('Review addition: fabrication').checked,false);
 await tick({...p,checked_at:130,caption:{...p.caption,proposal:{...p.caption.proposal,value:'Changed without changing ID'}}});assert.equal(text(inspector.panel).includes('Evidence changed; all review selections cleared'),true);replies.push({...p,checked_at:130});await btn.onclick();
 const expiry=[...timers].find(([,v])=>v.ms===15000);assert.equal(!!expiry,true);expiry[1].fn();assert.equal(choice('Review addition: fabrication'),undefined);
 let timed;replies.push(new Promise(resolve=>{timed=resolve}));const timedRead=btn.onclick();await flush();const pendingTimeout=[...timers.values()].find(t=>t.ms===5000);assert.equal(!!pendingTimeout,true);pendingTimeout.fn();timed(p);await timedRead;assert.equal(text(inspector.panel).includes('Comparison unavailable'),true);
 let late;replies.push(new Promise(resolve=>{late=resolve}));const reading=btn.onclick();await flush();const signal=calls.at(-1).opts.signal;closeMetadataInspector();late(p);await reading;
 assert.equal(signal.aborted,true);assert.equal(inspector.panel.children.length,0);assert.equal(calls.every(c=>!c.opts.method),true);assert.equal(replies.length,0);
 print('Comparison identity, preservation, local selection, recheck, expiry and close checks passed')
}
tests(code,assert,console.log,TextEncoder).catch(error=>{console.error(error);process.exitCode=1});
