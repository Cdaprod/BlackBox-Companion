/* PhotoKit poster transport must coalesce browser consumers and never infer on browse. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const begin=html.indexOf('const photoPosterInflight=new Map()');
const end=html.indexOf('function mediaPreviewKey(',begin);
assert(begin>0&&end>begin);
let calls=[],release=null;
let pending=null;
function requestBridge(url){
 calls.push(url);
 return pending || Promise.resolve({state:'ready',jpeg:'some-real-jpeg-base64'});
}
const fn=new Function('requestBridge',html.slice(begin,end)+';return {photoPoster,photoPosterCache,photoPosterInflight}');
const {photoPoster,photoPosterCache,photoPosterInflight}=fn(requestBridge);
(async()=>{
 const asset='a'.repeat(64);
 const r1='v1';
 pending=new Promise(resolve=>{release=resolve});
 const first=photoPoster(asset,r1);
 const second=photoPoster(asset,r1);
 assert.equal(calls.length,1,'identical subscribers share one network request');
 release({state:'ready',jpeg:'source-poster'});
 const results=await Promise.all([first,second]);
 assert.deepEqual(results[0],results[1]);
 assert.equal(calls.length,1);
 pending=null;
 assert.equal((await photoPoster(asset,r1)).jpeg,'source-poster');
 assert.equal(calls.length,1,'resolved result is retained');
 assert.equal(photoPosterInflight.size,0);
 assert(photoPosterCache.has(asset+':'+r1));
 assert.equal((await photoPoster(asset,'v2')).state,'ready');
 assert.equal(calls.length,2,'changed source revision uses another key');
 assert(calls.every(x=>x.includes('/thumbnail?revision=')));
 const mediaStart=html.indexOf('function mediaAssetCard(');
 const mediaEnd=html.indexOf('lazyMediaObserver.observe(card);return card',mediaStart);
 const media=html.slice(mediaStart,mediaEnd);
 const intervalStart=html.indexOf('async function loadIntervalSuggestions(');
 const intervalEnd=html.indexOf(';lazyMediaObserver.observe(card)',intervalStart);
 assert(media.includes('await photoPoster('));
 assert(!media.includes('await sharedPreviewFrames('));
 assert(intervalEnd>intervalStart);
 const galleryPath=html.slice(intervalStart,intervalEnd);
 assert(galleryPath.includes('await photoPoster('));
 assert(galleryPath.includes('const found=await showFrames(true)'), 'explicit temporal selection stays available');
 assert(html.includes('existingSampledPoster('),'read-only sampled evidence fallback remains');
 console.log('PhotoKit poster de-duplication, revision, cache and read-only gallery contracts passed');
})().catch(err=>{console.error(err);process.exitCode=1});
