"""Single-camera 25 fps SDR album edit. Inspect first, choose framing and cues, then render."""
import argparse,json,math,re,subprocess as sp,sys,time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from PIL import Image,ImageDraw

def require(ok,msg):
    if not ok: raise ValueError(msg)

def run(*args):
    return sp.check_output([p.ffmpeg,'-v','error','-nostdin',*map(str,args)])

def helper(name,*args):
    return json.loads(sp.check_output([sys.executable,'-B','-X','utf8',Path(__file__).with_name(name+'.py'),*map(str,args),'--ffmpeg',p.ffmpeg]))

def info(path):
    log=sp.run([p.ffmpeg,'-hide_banner','-i',str(path)],capture_output=True).stderr.decode('utf8','replace')
    row=next(x for x in log.splitlines() if 'Video:' in x)
    require(' 25 fps' in row and not re.search('smpte2084|arib-std-b67|bt2020',row),'需要确认 25 fps SDR 输入')
    return tuple(map(int,re.search(r'\b(\d{3,5})x(\d{3,5})\b',row).groups()))

def sheets(path,groups):
    wanted=sorted(set(i for ids in groups.values() for i in ids))
    require(0<=wanted[0] and wanted[-1]<p.frames,'检查帧越界')
    select='+'.join('eq(n\\,%d)'%i for i in wanted)
    raw=run('-i',path,'-map','0:v:0','-an','-vf',f'select={select},scale=480:270','-fps_mode','passthrough','-frames:v',len(wanted),'-pix_fmt','rgb24','-f','rawvideo','-')
    a=np.frombuffer(raw,np.uint8).reshape(-1,270,480,3)
    require(len(a)==len(wanted),'原片或成片不足指定帧数')
    frames=dict(zip(wanted,a))
    for name,ids in groups.items():
        im=Image.new('RGB',(1920,270*((len(ids)+3)//4)))
        draw=ImageDraw.Draw(im)
        for j,i in enumerate(ids):
            x,y=j%4*480,j//4*270
            im.paste(Image.fromarray(frames[i]),(x,y))
            draw.text((x+4,y+3),str(i),fill='white',stroke_width=1,stroke_fill='black')
        im.save(p.out/(name+'.jpg'),quality=95)
    return int(frames[p.frames-1].max())

def inspect():
    def sync():
        result=helper('sync',p.video,p.music,'--picture-zero','--refine','--camera-limit',p.frames/25,'--limit',p.music_limit)
        save('sync',result)
        return result
    with ThreadPoolExecutor(2) as pool:
        task=pool.submit(sync)
        groups={'source':sorted(set([*range(0,min(150,p.frames),10),*range(0,p.frames,max(1,p.frames//12)),p.frames-1]))}
        for i,(lo,hi) in enumerate(p.focus or []):
            require(0<=lo<=hi<p.frames and hi-lo<40,'每组重点范围最多 40 帧，含首尾')
            groups[f'focus{i}']=list(range(lo,hi+1))
        sheets(p.video,groups)
        data=task.result()
    print(data.get('refinement',{}).get('picture_offset_s'),data['diagnostics'].get('warnings'), 'Inspect source.jpg and sync.json before choosing parameters.')

def save(name,obj):
    (p.out/(name+'.json')).write_text(json.dumps(obj,ensure_ascii=False,indent=2),'utf8')

def render():
    c=p.cut
    intro=p.intro or c
    require(6<=c<p.frames-25 and 10<=intro<=c and math.isfinite(p.offset) and p.offset>=0,'检查切点、封面退场、音频入点')
    require(all(.7<=g<=1.5 for g in p.gamma),'检查 gamma')
    for w,h,x,y in [p.close,p.wide]:
        require(min(w,h)>0 and min(x,y)>=0 and x+w<=W and y+h<=H and all(v%2==0 for v in (w,h,x,y)) and abs(w/h-16/7)<.01,'裁框需要在画内、偶数像素、16:7')
    layers=p.out/'layers'
    meta=helper('album_layers',p.music,p.lrc,layers,p.font,'--title',p.title,'--artist',p.artist,'--fps',25,'--frames',p.frames,'--intro',intro,'--offset',p.offset,'--size',p.size,'--tracking',p.tracking,*(['--carry'] if p.carry else []))
    require(meta['cues'],'没有歌词，请核对 LRC 和入点')
    def crop(rect,g):
        return 'crop='+':'.join(map(str,rect))+f',scale=1920:840:flags=lanczos,setsar=1,format=yuv420p,eq=gamma={g}'
    flash=''.join(f",drawbox=color=0xFFCC8A@{v}:t=fill:enable='eq(n,{c+i-1})'" for i,v in enumerate([.13,.44,.26,.12,.05]) if p.flash)
    n=p.frames
    graph=(f'[0:v]trim=end_frame={n},setpts=PTS-STARTPTS,split[h][b];'
           f'[h]trim=end_frame={c},{crop(p.close,p.gamma[0])}[z];'
           f'[b]trim=start_frame={c},setpts=PTS-STARTPTS,{crop(p.wide,p.gamma[1])}[w];'
           '[z][w]concat=n=2[v];[v][2:v]overlay=eof_action=pass:repeatlast=0'
           f'{flash},pad=1920:1080:0:120[m];[m][3:v]overlay=0:960:eof_action=pass:repeatlast=0,fade=t=out:s={n-20}:n=19[out];'
           f'[1:a:0]atrim=start={p.offset}:duration={n/25},asetpts=PTS-STARTPTS,aresample=48000,afade=t=out:st={(n-20)/25}:d=0.8[a]')
    (p.out/'graph.txt').write_text(graph,'utf8')
    dest=p.out/'final.mp4'
    t=time.monotonic()
    run('-n','-i',p.video,'-i',p.music,'-i',layers/'album.mov','-i',layers/'lyrics.mov','-filter_complex',graph,'-map','[out]','-map','[a]','-c:v','libx264','-preset','veryfast','-crf',16,'-threads:v',8,'-pix_fmt','yuv420p','-c:a','aac','-b:a','320k','-ac',2,'-movflags','+faststart',dest)
    render_time=time.monotonic()-t
    require(info(dest)==(1920,1080),'成片尺寸错误')
    def pcm(path,start):
        return np.frombuffer(run('-ss',start,'-i',path,'-t',n/25,'-ac',1,'-ar',24000,'-vn','-f','f32le','-'),'<f4')
    a,b=pcm(dest,0),pcm(p.music,p.offset)
    require(min(len(a),len(b))>=n*960-48,'音轨长度不足')
    length=min(72000,(n-25)*240)
    corr=[float(np.corrcoef(a[k:k+length],b[k:k+length])[0,1]) for k in np.linspace(0,n*960-length-22000,3,dtype=int)]
    gray=np.frombuffer(run('-i',dest,'-an','-vf','scale=160:90','-fps_mode','passthrough','-pix_fmt','gray','-f','rawvideo','-'),np.uint8).reshape(-1,90,160)
    require(len(gray)==n,'输出帧数不符')
    dark=np.where(gray[c+6:n-20,12:78].max(axis=(1,2))<60)[0]+c+6
    cue_frames=[(start+end)//2 for start,end,*_ in meta['cues']]
    tail=sheets(dest,{'transition':list(range(c-6,c+10)),'overview':sorted(set([intro//3,intro*2//3,intro-1,*cue_frames,*range(c,n,max(1,(n-c)//8)),n-20,n-10,n-1]))})
    ok=all(v>.96 for v in corr) and not len(dark) and tail<10
    result=dict(frames=n,cut=c,offset=p.offset,corr=corr,render_s=render_time,elapsed_s=time.monotonic()-start_time,dark=dark.tolist(),tail_max=tail,numeric_ok=ok,visual_audio_review='pending')
    save('checks',result)
    print(result)
    require(ok,'请复核暗帧、尾帧与音频相关性')

if __name__=='__main__':
    start_time=time.monotonic()
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('video','music','out'):parser.add_argument(name,type=Path)
    parser.add_argument('--frames',type=int,required=True)
    parser.add_argument('--ffmpeg',default='ffmpeg')
    modes=parser.add_subparsers(dest='mode',required=True)
    ins=modes.add_parser('inspect')
    ins.add_argument('--music-limit',type=float,default=600)
    ins.add_argument('--focus',nargs=2,type=int,action='append',metavar=('FIRST','LAST'))
    r=modes.add_parser('render')
    for name,kind in [('offset',float),('cut',int),('title',str),('artist',str),('font',Path),('lrc',Path)]:
        r.add_argument('--'+name,type=kind,required=True)
    for name in ('close','wide'):r.add_argument('--'+name,nargs=4,type=int,required=True,metavar=('W','H','X','Y'))
    r.add_argument('--intro',type=int)
    r.add_argument('--gamma',type=float,nargs=2,default=[1,1])
    r.add_argument('--flash',action='store_true')
    r.add_argument('--carry',action='store_true')
    r.add_argument('--size',type=int,default=36)
    r.add_argument('--tracking',type=int,default=5)
    p=parser.parse_args()
    require(100<=p.frames<=3000 and p.video.is_file() and p.music.is_file(),'仅支持本地素材 4–120 秒')
    W,H=info(p.video)
    p.out.mkdir(exist_ok=False)
    save('args',{k:str(v) if isinstance(v,Path) else v for k,v in vars(p).items()})
    inspect() if p.mode=='inspect' else render()
