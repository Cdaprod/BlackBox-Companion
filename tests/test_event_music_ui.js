/* Pure event-music DOM contract: no browser, acquisition or external URL. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'..','blackbox-portable-dashboard.html'),'utf8');
const start='   const sound=event.audio||{};';
const end='   if(candidates.length||pairs.length||validCoverage)variants.append(music);';
assert.equal(html.split(start).length,2);
const fragment=start+html.split(start)[1].split(end)[0]+end+'return {music,candidates,pairs};';
class E {
  constructor(tag){this.tag=tag;this.children=[];this.textContent='';this.className=''}
  append(...items){this.children.push(...items)}
}
const document={createElement:tag=>new E(tag)};
const duration=us=>{const s=Math.round(us/1e6);return Math.floor(s/60)+'m '+String(s%60).padStart(2,'0')+'s'};
const render=new Function('event','document','duration','variants',fragment);
const sources=[{asset_id:'source',revision:'r1',duration_seconds:20}];
const good={asset_id:'source',revision:'r1',start_us:3e6,end_us:8e6,
    requires_review:true,render_authorized:false,complete_passage_verified:false,
    alignment_verified:false,source_original_preserved:true};
const invalid=[
 {...good,render_authorized:true},
 {...good,asset_id:'foreign'},
 {...good,revision:'old'},
 {...good,end_us:25e6},
 {...good,start_us:-1},
 {...good,complete_passage_verified:true}];
let variants=new E('div');
const output=render({sources,audio:{music_passages:[good,...invalid]}},document,duration,variants);
assert.equal(output.candidates.length,1);
assert.equal(variants.children.length,1);
assert.match(output.music.children[0].textContent,/Music review.*1 unverified intervals/);
assert.match(output.music.children[1].textContent,/not verified complete musical passages/);
assert.match(output.music.children[2].children[0].textContent,/Recording 1.*0m 03s–0m 08s.*0m 05s observed/); // Checked below explicitly.
assert.match(output.music.children[2].children[0].textContent,/Listening review required/);
assert.equal(output.music.children[2].children[0].onclick,undefined);
variants=new E('div');
const none=render({sources,audio:{music_passages:invalid}},document,duration,variants);
assert.equal(none.candidates.length,0);
assert.equal(variants.children.length,0);
assert.equal(render({sources,audio:{}},document,duration,variants).candidates.length,0);
assert.equal(variants.children.length,0);
const pair={basis:'paired_music_overlap_listening_candidate',first_asset_id:'source',first_revision:'r1',
 second_asset_id:'other',second_revision:'r2',first_interval_us:[3e6,8e6],second_interval_us:[1e6,6e6],
 requires_review:true,render_authorized:false,alignment_verified:false,complete_passage_verified:false,source_original_preserved:true};
const coverage={basis:'provider_capture_window_union_not_music_continuity',gap_count:3,uncovered_us:12e6,continuity_verified:false,render_authorized:false};
variants=new E('div');
const paired=render({sources:[...sources,{asset_id:'other',revision:'r2',duration_seconds:20}],
 audio:{music_overlap_reviews:[pair,{...pair,second_revision:'stale'},{...pair,alignment_verified:true}],capture_coverage:coverage}},document,duration,variants);
assert.equal(paired.pairs.length,1);
assert.match(paired.music.children[3].textContent,/3 unrecorded gaps/);
assert.match(paired.music.children[4].children[0].textContent,/Recording 1.*Recording 2.*Alignment unverified/);
assert.equal(variants.children.length,1);
console.log('Event-music UI admission, gap coverage and paired listening checks passed');
