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
assert.match(timeline.children[2].textContent,/13.64 seconds selected/);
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