"""Fresh animated sleeve and Japanese lyrics from supplied files. No network or editing app."""
import argparse, io, json, math, re, subprocess as sp, time
from fractions import Fraction as F
from pathlib import Path
import numpy as np
from PIL import Image,ImageFont,ImageDraw,ImageFilter

def ease(v):
    t=min(1,max(0,v))
    return t*t*(3-2*t)

def layer(p,name,size,stream):
    path=p.folder/(name+'.mov')
    with sp.Popen([p.ffmpeg,'-nostdin','-v','error','-n','-f','rawvideo','-pix_fmt','rgba',
             '-s','%dx%d'%size,'-framerate',str(p.fps),'-i','-','-an','-pix_fmt','argb',
             '-c:v','qtrle',str(path)],stdin=sp.PIPE) as proc:
        for frame in stream:
            proc.stdin.write(frame)
        proc.stdin.close()
        if proc.wait():raise ValueError('导出失败 '+name)

def words(p):
    rows={}
    for line in p.lrc.read_text('utf-8-sig').splitlines():
        stamps=re.findall(r'\[(\d+):(\d+(?:\.\d+)?)\]',line)
        if not stamps:continue
        text=line.rsplit(']',1)[-1].strip()
        if not text:continue
        for m,s in stamps:
            t=int(m)*60+F(s)+p.lrc_shift-p.offset
            rows.setdefault(t,[]).append(text)
    times=sorted(rows)
    cues=[]
    for k,t in enumerate(times):
        left=max(0,round(t*p.fps))
        right=min(p.frames,round(times[k+1]*p.fps) if k+1<len(times) else p.frames)
        if right<=left or t<0 and not p.carry:continue
        options=rows[t]
        chosen=next((s for s in options if re.search('[ぁ-んァ-ヺ]',s)),None)
        if not chosen and p.japanese_only:chosen=options[0]
        if not chosen:print('待核无假名行',float(t),options);continue
        cues.append((left,right,chosen))
    if not cues:raise ValueError('区间无匹配歌词，核对歌曲入点、语言和 LRC 时间')
    return cues

def lyrics(p,cues):
    size=(1920,120)
    blank=bytes(1920*120*4)
    frame=0
    for start,stop,text in cues:
        while frame<start:
            yield blank
            frame+=1
        font=ImageFont.truetype(str(p.font),p.size)
        advances=[font.getlength(c)+p.tracking for c in text]
        length=sum(advances)-p.tracking
        if length>1780:raise ValueError('该行太长，请调整字号或字距 '+text)
        hold=None
        for frame in range(start,stop):
            a=(frame-start+1)/float(p.fps)
            b=(stop-frame)/float(p.fps)
            duration=min(.48,(stop-start)/float(p.fps)*.32)
            if hold is None or a<=duration+.05 or b<=duration*.6:
                im=Image.new('RGBA',size);d=ImageDraw.Draw(im)
                x=(1920-length)/2
                for j,c in enumerate(text):
                    v=ease((a/duration-.45*j/max(len(text)-1,1))/.55)
                    fade=ease(b/(duration*.6))
                    d.text((x,58+round(11*(1-v))),c,font=font,anchor='lm',fill=(252,248,238,round(255*v*fade)))
                    x+=advances[j]
                hold=im.tobytes()
            yield hold
        frame=stop
    for _ in range(frame,p.frames):yield blank

def album(p,art):
    size=(960,840)
    y,x=np.mgrid[-1:1:400j,-1:1:400j]
    a=np.arctan2(y,x);r=np.hypot(x,y)
    l=173+45*np.sin(a*4)+15*np.cos(a*9)+5*np.cos(r*600)
    rgb=np.stack([l+38*np.sin(a*6+r*2+s) for s in (0,2.1,4.2)],axis=2)
    disc=Image.fromarray(np.uint8(np.clip(rgb,0,255))).convert('RGBA')
    disc.putalpha(Image.fromarray(np.uint8((r<.994)*255)))
    d=ImageDraw.Draw(disc)
    for radius,color in [(198,'white'),(192,'#555766'),(187,'#eceef4'),(85,'#363f52')]:
        d.ellipse((200-radius,200-radius,200+radius,200+radius),outline=color,width=2)
    for deg in range(0,360,4):
        h=math.radians(deg)
        d.line([(200+math.cos(h)*m,200+math.sin(h)*m) for m in (169,178 if deg%20==0 else 173)],fill='white',width=1)
    mask=Image.new('L',(164,164));ImageDraw.Draw(mask).ellipse((0,0,163,163),fill=255)
    disc.paste(art.resize(mask.size), (118,118), mask)
    d.ellipse((170,170,230,230),fill='#27303e',outline='white',width=2)
    d.ellipse((179,179,221,221),fill=(0,0,0,0))
    sleeve=art.resize((420,420),Image.Resampling.LANCZOS)
    bg=Image.new('RGBA',size,(8,15,24,0))
    bg.putalpha(Image.fromarray(np.tile(np.uint8(198*(1-(np.arange(960)/960)**3)**2),(840,1))))
    sh=Image.new('RGBA',(540,540));ImageDraw.Draw(sh).rectangle((60,60,480,480),fill=(0,0,0,185))
    sh=sh.filter(ImageFilter.GaussianBlur(19))
    title=Image.new('RGBA',(750,166));d=ImageDraw.Draw(title)
    for text,pt,y,track,font in [(p.title,54,46,7,p.font),(p.artist,30,121,4,p.artist_font or p.font)]:
        ft=ImageFont.truetype(str(font),pt)
        x=2
        for c in text:
            d.text((x,y),c,font=ft,anchor='lm',fill='#fffaf2',stroke_width=1,stroke_fill=(30,38,52,125))
            x+=ft.getlength(c)+track
        if x>744:raise ValueError('标题过长，请另行排版')
        if y==121 and x<392:d.line((x+28,y,420,y),fill=(241,237,219,180))
    for i in range(p.intro):
        f=float(p.fps);t=(i+1)/f;op=ease(t/.38)*ease((p.intro-i)/f/.42)
        im=bg.copy()
        x=174;y=123+int(22*(1-ease(t/.6)))
        im.alpha_composite(disc.rotate(-t*p.spin,Image.Resampling.BICUBIC),(x+10+round(210*ease((t-.12)/1.15)),y+10))
        im.alpha_composite(sh,(x-60,y-60));im.paste(sleeve,(x,y))
        im.alpha_composite(title,(x,y+448))
        im.putalpha(im.getchannel('A').point(lambda a:round(a*op)))
        yield im.tobytes()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for flag in ('music','lrc','folder','font'):parser.add_argument(flag,type=Path)
    for key,kind in [('title',str),('artist',str),('frames',int),('intro',int),('offset',F),('fps',F)]:
        parser.add_argument('--'+key,type=kind,required=True)
    parser.add_argument('--ffmpeg',default='ffmpeg')
    parser.add_argument('--carry',action='store_true',help='保留剪入点前已开始的上一行')
    parser.add_argument('--japanese-only',action='store_true',help='仅用于已人工核准的纯日文 LRC，允许无假名行')
    parser.add_argument('--artist-font',type=Path)
    parser.add_argument('--lrc-shift',type=F,default=F(0))
    parser.add_argument('--spin',type=float,default=74)
    parser.add_argument('--size',type=int,default=36)
    parser.add_argument('--tracking',type=int,default=5)
    p=parser.parse_args()
    if not (0<p.fps<=120 and 0<p.intro<=p.frames and 12<=p.size<=60 and 0<=p.tracking<=40 and p.offset>=0):
        parser.error('检查帧率、入点、开场与全片帧数、字号、字距')
    for path in (p.music,p.lrc,p.font,p.artist_font):
        if path is not None and not path.is_file():parser.error('找不到本地文件 '+str(path))
    start=time.monotonic()
    cues=words(p)
    art=Image.open(io.BytesIO(sp.check_output([p.ffmpeg,'-v','error','-nostdin','-i',str(p.music),'-map','0:v:0','-frames:v','1','-c:v','png','-f','image2pipe','-']))).convert('RGB')
    if art.width!=art.height:parser.error('嵌入图非方形，另行排版以免变形')
    p.folder.mkdir()
    layer(p,'album',(960,840),album(p,art))
    layer(p,'lyrics',(1920,120),lyrics(p,cues))
    result=dict(frames=p.frames,intro=p.intro,fps=str(p.fps),offset=str(p.offset),cues=cues,seconds=round(time.monotonic()-start,3))
    (p.folder/'layers.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf8')
    print(json.dumps(result,ensure_ascii=False))

if __name__=='__main__':main()
