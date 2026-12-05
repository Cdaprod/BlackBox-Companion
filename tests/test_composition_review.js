/* Deterministic composition/source clock mapping. Run: node tests/test_composition_review.js */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const source=html.split('// BEGIN composition sample time mapping')[1].split('// END composition sample time mapping')[0];
const position=new Function(source+'\nreturn compositionSamplePosition')();
const segment={timeline_start:3000000,source_interval:{start:2000000,end:5000000}};
const captions=[{start_us:3500000,end_us:4500000,text:'First cue'},{start_us:4500000,end_us:6000000,text:'Second cue'}];
assert.deepEqual(position(segment,2.5,captions),{sourceUs:2500000,timelineUs:3500000,caption:'First cue'});
assert.equal(position(segment,3.5,captions).caption,'Second cue');
assert.equal(position(segment,2,captions).caption,'');
assert.equal(position(segment,5,captions),null);
assert.equal(position(segment,1.999,captions),null);
assert.equal(position(segment,NaN,captions),null);
assert.equal(position(segment,2.5000002,[]).timelineUs,3500000);
console.log('7 composition sample time mapping checks passed');
