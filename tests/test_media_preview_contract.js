/* Deterministic media-preview lifecycle, cache, inflight and topic diversity contract. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const source=html.split('// BEGIN shared preview lifecycle')[1].split('// END shared preview lifecycle')[0];
async function run(){
 let reads=0,posts=0;
 const record={frames:[{seconds:1.5,jpeg:'Zm9v'}]};
 let respond=()=>record;
 const requestBridge=async(url,options)=>{if(options?.method==='POST'){posts++;return {state:'queued'}}reads++;return respond(url)};
 const document={hidden:false},setTimeout=(fn,ms)=>{fn();return 1};
 const wait=()=>Promise.resolve();
 const factory=new Function('requestBridge','document','setTimeout',source+';return {mediaPreviewKey,cachedPreview,retainPreview,sharedPreviewFrames,diversifySuggestions,mediaPreviewCache,mediaPreviewInflight}');
 const api=factory(requestBridge,document,setTimeout);
 assert.equal(api.mediaPreviewKey('storyboard','clip','rev'),'storyboard:clip:rev');
 const one=await api.sharedPreviewFrames('k','/story');
 assert.equal(one.frames[0].seconds,1.5);
 assert.equal((await api.sharedPreviewFrames('k','/story')).frames[0].jpeg,'Zm9v');
 assert.equal(reads,1);assert.equal(posts,0);
 // Pending assets schedule work once but must not hold the UI queue for a minute.
 reads=0;posts=0;respond=()=>({frames:[]});
 const pending=await api.sharedPreviewFrames('pending','/pending');
 assert.deepEqual(pending.frames,[]);
 assert.equal(reads,1);assert.equal(posts,1);
 await api.sharedPreviewFrames('pending','/pending');
 assert.equal(posts,1);
 const topics=[{asset_id:'a',review_topic:'food'},{asset_id:'a',review_topic:'food'},{asset_id:'b',review_topic:'food'},{asset_id:'c',review_topic:'travel'},{asset_id:'d',review_topic:'travel'}];
 assert.deepEqual(api.diversifySuggestions(topics,4).map(x=>x.asset_id),['a','c','b','d']);
 reads=0;
 let release;respond=()=>new Promise(resolve=>{release=()=>resolve(record)});
 const x=api.sharedPreviewFrames('new','/new'),y=api.sharedPreviewFrames('new','/new');
 assert.equal(reads,1);release();
 const both=await Promise.all([x,y]);
 assert.equal(both[0],both[1]);assert.equal(api.mediaPreviewInflight.size,0);
 api.mediaPreviewCache.set('stale',{data:record,at:Date.now()-9*60*1000,bytes:10});
 assert.equal(api.cachedPreview('stale'),null);
 assert.match(html,/intervalRenderedSignature/);assert.match(html,/relatedRenderedSignature/);
 console.log('12 shared preview lifecycle, pending-state and diversity checks passed')
}
run().catch(error=>{console.error(error);process.exitCode=1});
