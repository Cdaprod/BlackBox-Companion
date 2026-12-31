// Deterministic workload model; not measured user behavior or browser latency.
const {score}=require('../bridge/playback_core.js');
let state=719;function random(){state=(1664525*state+1013904223)>>>0;return state/4294967296}
const sessions=Array.from({length:2000},()=>{
 const items=Array.from({length:8},(_,rank)=>{
  const visible=rank<4,focus=random(),bytes=(32+Math.floor(random()*13)*16)*1024;
  const likelihood=(visible?.7:.12)/(rank+1)+focus*.10;
  return {rank,visible,bytes,likelihood,savings:120+Math.floor(random()*200),reuse:1,deadline:1}
 });
 const weights=items.map(x=>x.likelihood),total=weights.reduce((a,b)=>a+b,0);
 let n=random()*total,selected=items.length-1;
 for(const item of items){n-=item.likelihood;if(n<=0){selected=item.rank;break}}
 return {items,selected}
});
const policies={
 none:()=>[],
 sequential:items=>items,
 rank:items=>items.slice().sort((a,b)=>a.rank-b.rank),
 viewport:items=>items.filter(x=>x.visible).sort((a,b)=>b.likelihood-a.likelihood),
 utility:items=>items.slice().sort((a,b)=>score(b)-score(a))
};
function percentile(a,p){return a.slice().sort((x,y)=>x-y)[Math.ceil(a.length*p)-1]}
const results={};
for(const [name,order] of Object.entries(policies)){
 let bytes=0,waste=0,hits=0;const ttff=[];
 for(const {items,selected} of sessions){
  let budget=512*1024,chosen=[];
  for(const item of order(items)){
   if(chosen.length===3)break;
   if(item.bytes<=budget){chosen.push(item);budget-=item.bytes}
  }
  const spent=chosen.reduce((a,x)=>a+x.bytes,0),hit=chosen.find(x=>x.rank===selected);
  bytes+=spent;waste+=spent-(hit?.bytes||0);if(hit)hits++;
  // Hypothetical cold startup 400ms; savings supplied by the workload.
  ttff.push(400-(hit?.savings||0));
 }
 results[name]={sessions:sessions.length,hit_rate:hits/sessions.length,
  mean_speculative_bytes:Math.round(bytes/sessions.length),mean_wasted_bytes:Math.round(waste/sessions.length),
  modeled_ttff_ms:{p50:percentile(ttff,.5),p95:percentile(ttff,.95),p99:percentile(ttff,.99)}}
}
console.log(JSON.stringify({scope:'synthetic equal-budget model; 3 candidates, 512 KiB; no network timing',seed:719,results},null,2));
