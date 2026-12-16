/* Shared full-bleed media-surface interaction and source-authenticity contract. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const helper=html.split('// BEGIN immersive media surface:')[1].split('// END immersive media surface')[0];
assert(helper.includes('function attachImmersiveMedia('));
let pending=[],intervals=[],nextId=0;
function setTimeoutFake(fn,ms){const id=++nextId;pending.push({id,fn,ms});return id}
function clearTimeoutFake(id){pending=pending.filter(x=>x.id!==id)}
function setIntervalFake(fn,ms){const id=++nextId;intervals.push({id,fn,ms});return id}
function clearIntervalFake(id){intervals=intervals.filter(x=>x.id!==id)}
const pump=()=>{const run=pending.slice();pending=[];for(const x of run)x.fn()};
class E{
 constructor(tag){this.tagName=tag;this.children=[];this.listeners={};this.attributes={};this.dataset={};this.style={};this.hidden=false;this.src='';this.isConnected=true;this.paused=true;this.textContent='';this.classList={add:(name)=>{this.className=((this.className||'')+' '+name).trim()}}}
 append(...parts){this.children.push(...parts);for(const p of parts)p.parent=this}
 setAttribute(k,v){this.attributes[k]=String(v);if(k==='src')this.src=String(v)}
 getAttribute(k){return this.attributes[k]??null}
 hasAttribute(k){return k in this.attributes}
 removeAttribute(k){delete this.attributes[k];if(k==='src')this.src=''}
 addEventListener(k,fn){(this.listeners[k]??=[]).push(fn)}
 dispatch(k,e={}){for(const fn of this.listeners[k]||[])fn({target:this,pointerType:'mouse',detail:1,...e})}
 querySelector(){return null}
 querySelectorAll(){return []}
 closest(){return null}
 play(){this.paused=false;return Promise.resolve()}
 pause(){this.paused=true}
 load(){}
 showModal(){this.open=true}
 close(){this.open=false;this.dispatch('close')}
 remove(){this.isConnected=false}
 click(){this.dispatch('click',{target:this})}
}
const document={hidden:false,body:new E('body'),createElement(tag){return new E(tag)}};
const create=new Function('document','setTimeout','clearTimeout','setInterval','clearInterval',
 'sharedSampleOwner','activeInlineMedia','spatialSceneState','mediaHostVisible',
 'function attachImmersiveMedia'+helper.split('function attachImmersiveMedia')[1]+';return attachImmersiveMedia')(
 document,setTimeoutFake,clearTimeoutFake,setIntervalFake,clearIntervalFake,null,null,()=>{},()=>true);
const card=new E('article'),visual=new E('div'),image=new E('img');
card.append(visual);
create(card,visual,image,{variant:'timeline',label:'IMG_8626.MOV'});
assert.equal(card.dataset.variant,'timeline');
assert.equal(card.dataset.previewMotion,'idle');
assert.equal(card.children.length,2);
assert.equal(card.setPreviewFrames([{seconds:1,jpeg:'AAA='},{seconds:2,jpeg:'BBB='},{seconds:3,jpeg:'CCC='}]),3);
assert.match(image.src,/AAA=/);
card.dispatch('pointerenter',{pointerType:'mouse'});pump();
assert.equal(card.dataset.previewMotion,'sampled');
assert.match(image.src,/BBB=/);
assert.equal(intervals.length,1);
card.dispatch('pointerleave');
assert.equal(card.dataset.previewMotion,'idle');
assert.match(image.src,/AAA=/);
assert.equal(intervals.length,0);
card.selectPreviewFrame(2);
assert.match(image.src,/CCC=/);
card.dispatch('pointerdown',{pointerType:'touch'});pump();
assert.equal(card.dataset.previewMotion,'sampled');
card.dispatch('pointerup',{pointerType:'touch'});
assert.equal(card.dataset.previewMotion,'idle');
assert.equal(card.setAuthorizedStream('https://unapproved.example/movie.mp4',true),false);
assert.equal(card.setAuthorizedStream('/api/media/streams/approved_123',false),false);
assert.equal(card.setAuthorizedStream('/api/media/streams/approved_123',true),true);
card.clearImmersive();
assert.equal(card.dataset.previewMotion,'idle');
assert.equal(card.selectPreviewFrame(1),false);
card.setPreviewFrames([{seconds:1,jpeg:'AAA='},{seconds:2,jpeg:'BBB='}]);
let finished=0,cancelled=0;
assert.equal(card.startSharedSamples(()=>finished++,()=>cancelled++),true);
assert.equal(image.dataset.sourceSeconds,'1');
intervals[0].fn();assert.equal(image.dataset.sourceSeconds,'2');
intervals[0].fn();assert.equal(finished,1);assert.equal(cancelled,0);assert.equal(intervals.length,0);
assert.equal(card.startSharedSamples(()=>finished++,()=>cancelled++),true);
card.stopImmersive();assert.equal(cancelled,1);assert.equal(intervals.length,0);
assert.match(html,/\.media-visual\{position:relative/);
assert.match(html,/object-fit:contain;object-position:center;background:#080809;pointer-events:auto/);
assert.match(html,/prefers-reduced-motion/);
console.log('15 immersive media-surface interactions, containment and provenance checks passed');
