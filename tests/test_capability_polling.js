const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const code=html.split('// BEGIN capability status polling')[1].split('// END capability status polling')[0];
const {pollCapabilityStatus,capabilityPending}=new Function(code+'\nreturn {pollCapabilityStatus,capabilityPending}')();
async function tests(){
 let now=0,readCount=0,updates=[],visible=true;
 const config={clock:()=>now,alive:()=>visible,wait:async ms=>{now+=ms},read:async()=>({state:++readCount===3?'completed':'claimed'}),update:r=>updates.push(r.state)};
 assert.equal(await pollCapabilityStatus(config),'terminal');
 assert.deepEqual(updates,['claimed','claimed','completed']);
 now=0;readCount=0;updates=[];
 assert.equal(await pollCapabilityStatus({...config,read:async()=>{readCount++;return {state:'queued'}},maxReads:2}),'budget');
 assert.equal(readCount,2);
 now=0;updates=[];visible=true;
 assert.equal(await pollCapabilityStatus({...config,read:async()=>{visible=false;return {state:'completed'}}}),'stopped');
 assert.deepEqual(updates,[]);
 visible=true;now=0;updates=[];
 assert.equal(await pollCapabilityStatus({...config,read:async()=>({state:'queued'}),budgetMs:1000}),'budget');
 assert.equal(now,1000);
 assert.deepEqual(updates,['queued']);
 now=0;updates=[];
 assert.equal(await pollCapabilityStatus({...config,read:async()=>{now=120000;return {state:'completed'}}}),'budget');
 assert.deepEqual(updates,[]);
 await assert.rejects(pollCapabilityStatus({...config,read:async()=>{throw Error('offline')}}),/offline/);
 assert.equal(capabilityPending('cancelled'),false);
 console.log('7 bounded capability polling checks passed')
}
tests().catch(error=>{console.error(error);process.exitCode=1});
