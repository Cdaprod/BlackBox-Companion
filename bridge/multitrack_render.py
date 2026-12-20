"""Revision-bound multitrack lowering for the existing admitted render executor.

Picture edits are lowered to exact contiguous intervals. Dialogue is separately
concatenated, so B-roll never replaces or contributes to the spoken soundtrack.
This module grants no acquisition, execution, or publication authority.
"""
import hashlib
import json


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def build_track_render_plan(draft,output=None):
    output=output or {'container':'mp4','width':1280,'height':720,'fit':'contain'}
    if set(output)!={'container','width','height','fit'} or output['container']!='mp4' or output['fit']!='contain':
        raise ValueError('Supported output is MP4 contain')
    if any(type(output[k]) is not int or not 16<=output[k]<=1920 or output[k]%2 for k in ('width','height')):
        raise ValueError('Invalid output geometry')
    if min(output['width'],output['height'])>1080:raise ValueError('Initial profile supports at most 1920 by 1080')
    content=draft['content'];tracks=content['tracks'];duration=content['duration_us']
    # Timeline identity crosses the browser boundary as a JSON integer. Resource
    # limits belong to the selected executor and acquisition grant.
    if content.get('kind')!='editorial_multitrack_draft' or content.get('rate')!=1000000 or type(duration) is not int or not 0<duration<=2**53-1:
        raise ValueError('Valid multitrack draft and timeline duration required')
    if any(type(draft.get(k)) is not str or not draft[k] for k in ('draft_id','revision_id')):raise ValueError('Missing draft identity')
    def checked(items,contiguous=False):
        cursor=0
        for s in items:
            values=[s.get(k) for k in ('start_us','end_us','timeline_start_us','duration_us')]
            if any(type(v) is not int for v in values):raise ValueError('Integer track timing required')
            a,b,t,n=values
            if not 0<=a<b or n!=b-a or not 0<=t<t+n<=duration or t<cursor or (contiguous and t!=cursor):raise ValueError('Invalid track timing')
            if any(type(s.get(k)) is not str or not s[k] for k in ('asset_id','revision','evidence_id')):raise ValueError('Missing source evidence')
            cursor=t+n
        if contiguous and cursor!=duration:raise ValueError('Incomplete track coverage')
    checked(tracks['picture'],True);checked(tracks['dialogue'],bool(tracks['dialogue']));checked(tracks['broll'])
    if tracks['broll'] and not tracks['dialogue']:raise ValueError('B-roll requires dialogue support')
    parents={}
    for s in tracks['dialogue']:parents.setdefault(s['evidence_id'],s)
    for overlay in tracks['broll']:
        parent=parents.get(overlay.get('supports_evidence_id'))
        if not parent or not parent['timeline_start_us']<=overlay['timeline_start_us']<overlay['timeline_start_us']+overlay['duration_us']<=parent['timeline_start_us']+parent['duration_us']:
            raise ValueError('B-roll outside its supported dialogue passage')
    def segment(source,left,right):
        start=source['start_us']+left-source['timeline_start_us']
        return {'source':{k:source[k] for k in ('asset_id','revision')},'source_interval':{'start':start,'end':start+right-left},'timeline_start':left,'duration':right-left,'evidence_id':source['evidence_id'],**({'expected_source_sha256':source['expected_source_sha256']} if 'expected_source_sha256' in source else {})}
    picture=[];overlays=tracks['broll'];j=0
    for base in tracks['picture']:
        left=base['timeline_start_us'];right=left+base['duration_us']
        cursor=left
        while j<len(overlays) and overlays[j]['timeline_start_us']+overlays[j]['duration_us']<=left:j+=1
        while j<len(overlays) and overlays[j]['timeline_start_us']<right:
            overlay=overlays[j];a=max(left,overlay['timeline_start_us'])
            end=overlay['timeline_start_us']+overlay['duration_us'];b=min(right,end)
            if cursor<a:picture.append(segment(base,cursor,a))
            if a<b:picture.append(segment(overlay,a,b))
            cursor=b
            if end>right:break
            j+=1
        if cursor<right:picture.append(segment(base,cursor,right))
    dialogue=[segment(s,s['timeline_start_us'],s['timeline_start_us']+s['duration_us']) for s in tracks['dialogue']]
    captions=[{'start_us':s['timeline_start_us'],'end_us':s['timeline_start_us']+s['duration_us'],'text':s.get('receipt_text',''),'provenance':'machine_transcript'} for s in tracks['dialogue'] if s.get('receipt_text')]
    plan={'schema_version':1,'kind':'editorial_multitrack_render','composition_revision':draft['revision_id'],'draft_id':draft['draft_id'],'duration':duration,'rate':1000000,'output':dict(output),'audio':'preserve' if dialogue else 'remove','captions':captions,'segments':picture,'dialogue_segments':dialogue,'tracks':tracks,'audio_policy':content['audio_policy'] if content.get('splice_review') else ('independent_dialogue_only' if dialogue else 'silent_visual_review'),**({'splice_review':content['splice_review']} if content.get('splice_review') else {})}
    plan_id=digest(plan)
    return {'plan_id':plan_id,'request_id':digest({'kind':'multitrack_render_request','plan_id':plan_id}),'plan':plan,'execution_authorized':False,'publishing_allowed':False}


def picture_filter(index, segment, width, height, previous_frame):
    """Use absolute timeline boundaries so fractional cuts cannot accumulate drift."""
    start=segment['source_interval']['start']/1000000
    duration=segment['duration']/1000000
    boundary=((segment['timeline_start']+segment['duration'])*30+500000)//1000000
    frames=boundary-previous_frame
    if frames<1:raise ValueError('Source interval too short for a video frame')
    return (f'[{index}:v:0]trim=start={start:.6f}:duration={duration:.6f},setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,tpad=stop_mode=clone:stop=2,trim=end_frame={frames},setpts=N/(30*TB),format=yuv420p[v{index}]',boundary)


def filter_graph(plan,infos):
    """Return FFmpeg graph for independent picture/dialogue tracks."""
    width=plan['output']['width'];height=plan['output']['height'];filters=[];videos=[];audios=[];previous_frame=0
    for i,s in enumerate(plan['segments']):
        graph,previous_frame=picture_filter(i,s,width,height,previous_frame)
        filters.append(graph);videos.append(f'[v{i}]')
    filters.append(''.join(videos)+f'concat=n={len(videos)}:v=1:a=0,setpts=N/(30*TB)[v]')
    for j,s in enumerate(plan['dialogue_segments']):
        i=len(videos)+j;start=s['source_interval']['start']/1000000;duration=s['duration']/1000000
        if len([v for v in infos[i]['streams'] if v['codec_type']=='audio'])!=1:raise ValueError('Dialogue requires exactly one measured audio stream')
        filters.append(f'[{i}:a:0]atrim=start={start:.6f}:duration={duration:.6f},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,apad,atrim=duration={duration:.6f}[d{j}]');audios.append(f'[d{j}]')
    if audios:filters.append(''.join(audios)+f'concat=n={len(audios)}:v=0:a=1[a]')
    return ';'.join(filters)
