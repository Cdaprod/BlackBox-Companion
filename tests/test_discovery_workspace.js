const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const start=html.indexOf('function discoverySectionVisible('),end=html.indexOf('function renderDiscoveryTopics(',start);
assert(start>=0&&end>start);
const {discoveryTopics,discoverySectionVisible}=new Function(html.slice(start,end)+';return {discoveryTopics,discoverySectionVisible}')();
const item=(asset,clip,topic,stale=false)=>({asset_id:asset,clip_id:clip,review_topic:topic,stale});
assert.deepEqual(discoveryTopics([item('a','a1','Tools'),item('b','b1','tools'),item('b','b1','tools'),item('a','a2','Tools'),item('c','c1','Tools',true),item('d','d1','Nature'),{asset_id:'e',clip_id:'e1',review_topic:'Nature'}]),[{label:'Tools',sources:2,clips:['a1','b1','a2']}]);
assert.deepEqual(discoveryTopics([item('a','a1','same'),item('a','a2','same')]),[]);
assert.deepEqual(discoveryTopics([null,item('a','a1',' ')]),[]);
assert.equal(discoverySectionVisible('asset-library','discoveries'),false);
for(const id of ['asset-intervals','asset-related-section','asset-narrative-section','asset-workbench'])assert.equal(discoverySectionVisible(id,'discoveries'),true);
assert.equal(discoverySectionVisible('asset-library','asset-library'),true);
assert.equal(discoverySectionVisible('asset-intervals','asset-library'),false);
assert.match(html,/selectAssetSection\('asset-discoveries'\)/);
assert.match(html,/card\.dataset\.selectionId=suggestion\.clip_id/);
assert.match(html,/card\.dataset\.selectionId=clip\.clip_id/);
assert.match(html,/c\.dataset\.selectionId===opportunity\.selection_id/);
console.log('Discovery topic grouping, current evidence, distinct source identities, workspace visibility and source-pinned review checks passed');

// Exact interval planning retains order and never silently truncates a source.
{
 const source=require('node:fs').readFileSync(require('node:path').join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
 const planner=new Function(source.slice(source.indexOf('function cutReviewWindows('),source.indexOf('function openCutReview('))+';return cutReviewWindows')();
 const check=require('node:assert/strict');
 const windows=planner([{asset_id:'a',revision:'r1',start_us:1250000,end_us:62250000},{asset_id:'b',revision:'r2',start_us:2000000,end_us:5000000}]);
 check.deepEqual(windows.map(w=>[w.asset,w.revision,w.start,w.end]),[['a','r1',1.25,31.25],['a','r1',31.25,61.25],['a','r1',61.25,62.25],['b','r2',2,5]]);
 check.throws(()=>planner([{start_us:0,end_us:0}]),/Invalid/);
 check.throws(()=>planner([{start_us:0,end_us:Number.MAX_SAFE_INTEGER}]),/budget/);
 console.log('Cut exact-window ordering and preview budget passed');
}
