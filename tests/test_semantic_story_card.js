/* Browser-free interaction contracts for semantic story cards, using real dashboard helpers. */
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const head=source.indexOf('function makeStoryTimeline(');
const tail=source.indexOf('async function loadIntervalSuggestions(',head);
assert(head>0&&tail>head);
class FakeElement{
 constructor(tag){this.tagName=tag;this.children=[];this.style={};this.attributes={};this.textContent='';this.className='';this.title='';}
 append(...items){this.children.push(...items)}
 setAttribute(key,value){this.attributes[key]=value}
}
const document={createElement(tag){return new FakeElement(tag)}};
const search={value:'',focus(){this.focused=true}};
const queries=[];
const impl=new Function('document','loadIntervalSuggestions','$',
 source.slice(head,tail)+'return {makeStoryTimeline,makeStoryConceptChips}')(document,(query)=>{queries.push(query)},()=>search);
const sample={start:2.70,end:16.34,duration:19.7,context:{concept_candidates:['outdoors','vehicles','travel','people','food']}};
const timeline=impl.makeStoryTimeline(sample);
assert.equal(timeline.className,'story-timeline');
assert.match(timeline.attributes['aria-label'],/Measured source interval/);
const selection=timeline.children[1].children[0];
assert.equal(selection.style.left,'13.71%');
assert.equal(selection.style.width,'69.24%');
assert.match(timeline.children[2].textContent,/13.64s selected/);
const full=impl.makeStoryTimeline({start:0,end:19.7,duration:19.7,full_source:true});
assert.match(full.children[2].textContent,/no clip selected/);
assert.equal(full.children[1].children[0].style.width,'100.00%');
const generated=impl.makeStoryConceptChips({context:{keywords:['tool','workbench'],concept_candidates:['unverified']}});
assert.equal(generated.children[0].textContent,'Generated descriptive keywords');
assert.equal(generated.children[1].textContent,'tool');
const chips=impl.makeStoryConceptChips(sample);
assert.equal(chips.children.length,5); // provenance label + four chips
assert.equal(chips.children[1].textContent,'outdoors');
assert.match(chips.children[1].attributes['aria-label'],/inferred concept outdoors/);
chips.children[3].onclick();
assert.equal(search.value,'travel');
assert.equal(search.focused,true);
assert.deepEqual(queries,['travel']);
assert.equal(impl.makeStoryConceptChips({context:{concept_candidates:[]}}).children.length,0);
const injection='<img src=x onerror=alert(1)>';
const unsafe=impl.makeStoryConceptChips({context:{concept_candidates:[injection]}});
assert.equal(unsafe.children[1].textContent,injection);
assert(!source.includes('innerHTML=concept'));
assert(source.includes('story-card')&&source.includes('prefers-reduced-motion'));
console.log('9 V04 semantic card timecode, provenance and interaction checks passed');
const evidenceSource=source.slice(source.indexOf('function renderIntelligenceEvidence('),source.indexOf('function mediaAssetCard('));
const renderEvidence=new Function('document',evidenceSource+'return renderIntelligenceEvidence')(document);
FakeElement.prototype.replaceChildren=function(...items){this.children=items};
const host=new FakeElement('details');
const evidence={revision:'r1',basis:'current_revision_vector_presence',layers:{L0:{vectors:0,synced:0},L1:{vectors:1,synced:1},video_sequence:{vectors:1,synced:0}},sequence_state:'available',motion_state:'measured',manifest_snapshot:{temporal:{perception:{expected:3,completed:1}}}};
renderEvidence(host,evidence,'r1');
assert.equal(host.hidden,false);
assert.match(host.children[0].textContent,/2\/6 evidence types present/);
assert(host.children[1].children.some(el=>el.textContent==='1 vector · sync pending'));
assert(host.children.some(el=>el.textContent.includes('1/3')));
assert(host.children[1].children.some(el=>el.textContent==='Not verified'));
renderEvidence(host,evidence,'r2');
assert.equal(host.hidden,true);
assert.equal(host.children.length,0);
console.log('Intelligence card evidence, sync state and revision invalidation verified');
