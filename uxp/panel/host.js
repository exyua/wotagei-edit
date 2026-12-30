'use strict';
const P = require('premierepro');
function clean(x){const p=String(x).replace(/\\/g,'/');return p.startsWith('//?/')?p.slice(4):p}
const norm=x=>clean(x).toLowerCase();
function check(ok,reason){if(!ok)throw Error(reason)}
function same(x,y){return norm(x)===norm(y)}
const tick = n=>P.TickTime.createWithSeconds(n);
async function active(path){
 const p=await P.Project.getActiveProject();
 check(p&&same(p.path,path),'目标工程没有激活，已停止');return p;
}
async function sequence(p,name){
 const found=(await p.getSequences()).filter(x=>x.name===name);
 check(found.length===1,'序列不存在或重名');return found[0];
}
async function clips(s,a,i){
 const t=await (a?s.getAudioTrack(i):s.getVideoTrack(i));
 return await t.getTrackItems(P.Constants.TrackItemType.CLIP,false);
}
async function describe(s,deep){
 const size=await s.getFrameSize();
 const out={name:s.name,frameTicks:String(await s.getTimebase()),size:{width:size.width??size.right-size.left,height:size.height??size.bottom-size.top},video:await s.getVideoTrackCount(),audio:await s.getAudioTrackCount()};
 if(deep){
  out.clips=[];
  for(const a of [false,true])for(let i=0;i<(a?out.audio:out.video);i++){
   let index=0;for(const item of await clips(s,a,i)){
    const x={index:index++,track:(a?'A':'V')+(i+1),name:await item.getName(),start:(await item.getStartTime()).seconds,end:(await item.getEndTime()).seconds};
    try{const media=P.ClipProjectItem.cast(await item.getProjectItem());x.offline=await media.isOffline();x.path=clean(await media.getMediaFilePath())}catch(_){x.offline=null}
    out.clips.push(x);
   }
  }
 }
 return out;
}
async function locate(p,path){
 const items=await (await p.getRootItem()).getItems();
 const found=[];
 for(const it of items){
  try{const obj=P.ClipProjectItem.cast(it);if(same(await obj.getMediaFilePath(),path))found.push({it,obj})}catch(_){}
 }
 check(found.length===1,'请先导入唯一的根目录素材');return found[0];
}

async function views(){
 const list=[];
 for(const id of await P.ProjectUtils.getProjectViewIds()){
  const p=await P.ProjectUtils.getProjectFromViewId(id);
  if(p&&p.path&&!list.some(q=>same(q.path,p.path)))list.push(p);
 }
 return list;
}
async function removeOne(p,s,a){
 const audio=a.kind==='audio';
 const before=(await describe(s,true)).clips;
 const row=before.find(x=>x.track===(audio?'A':'V')+(a.track+1)&&x.index===a.index);
 check(row&&row.name===a.clip&&row.start===a.start&&row.end===a.end,'片段已变化，请重新检查');
 const item=(await clips(s,audio,a.track))[a.index];
 check(item&&await item.getName()===a.clip&&(await item.getStartTime()).seconds===a.start&&(await item.getEndTime()).seconds===a.end,'目标不匹配');
 const editor=P.SequenceEditor.getEditor(s);
 const type=P.Constants.MediaType[audio?'AUDIO':'VIDEO'];
 check(type!==undefined,'缺少媒体类型');
 await active(a.project);
 let ok=false;
 p.lockedAccess(()=>{
  P.TrackItemSelection.createEmptySelection(sel=>{
   check(sel.addItem(item,false),'无法选中片段');
   ok=p.executeTransaction(group=>{
    group.addAction(editor.createRemoveItemsAction(sel,false,type,false));
   },'Wotagei • Remove one clip');
  });
 });
 check(ok,'删除事务未提交');
 const after=(await describe(s,true)).clips;
 const shape=items=>JSON.stringify(items.map(x=>[x.track,x.name,x.start,x.end,x.path]));
 check(shape(after)===shape(before.filter(x=>x!==row)),'操作已提交，但回读差异超出目标。请检查时间线，勿重试');
 return {removed:row,remaining:after.length,ripple:false};
}
// Inspect numeric controls by name. Never depend on Lumetri's parameter order.
const controls = {
 opacity: /^(Opacity|不透明度)$/i,
 contrast: /^(Contrast|对比度)$/i,
 saturation: /^(Saturation|饱和度)$/i,
 exposure: /^(Exposure|曝光度?)$/i,
 highlights: /^(Highlights|高光)$/i,
 shadows: /^(Shadows|阴影)$/i,
 whites: /^(Whites|白色|白色色阶)$/i,
 blacks: /^(Blacks|黑色|黑色色阶)$/i
};
const lumetri = /^(?:AE\.|PR\.)?ADBE Lumetri(?: Color)?$/i;
async function videoTarget(s,a){
 const item=(await clips(s,false,a.track))[a.index];
 check(item && await item.getName()===a.clip &&
  (await item.getStartTime()).seconds===a.start && (await item.getEndTime()).seconds===a.end,
  '画面片段或剪点已变化，请回读');
 const media=P.ClipProjectItem.cast(await item.getProjectItem());
 check(!await media.isOffline() && same(await media.getMediaFilePath(),a.source),'素材路径已变化或离线');
 return item;
}
async function valueAt(q,at){
 const result=await q.getValueAtTime(tick(at));
 const raw=result?.value??result;
 check(Number.isFinite(raw),'无法读取原生数值');return raw;
}
async function effects(item,at){
 const chain=await item.getComponentChain(),rows=[];
 for(let i=0;i<chain.getComponentCount();i++){
  const comp=chain.getComponentAtIndex(i),match=await comp.getMatchName();
  const type=lumetri.test(match)?'lumetri':/^(?:(?:AE\.|PR\.)?ADBE )?Opacity$/i.test(match)?'opacity':null;
  const params=[];
  if(type)for(let j=0;j<comp.getParamCount();j++){
   const q=comp.getParam(j),label=q.displayName;
   const key=Object.keys(controls).find(k=>(k==='opacity')===(type==='opacity')&&controls[k].test(label));
   if(!key)continue;
   let raw=null;
   try{raw=await valueAt(q,at)}catch(_){}
   params.push({index:j,key,label,raw,animated:q.isTimeVarying()});
  }
  rows.push({index:i,match,type,params});
 }
 return rows;
}
function transact(p,label,actions){
 let ok=false;
 p.lockedAccess(()=>{ok=p.executeTransaction(group=>{
  for(const fn of actions)group.addAction(fn());
 },label)});
 check(ok,'事务未提交');
}
async function guard(p,s,a){
 await active(a.project);
 check(String((await sequence(p,a.sequence)).guid)===String(s.guid),'序列已变化');
 return videoTarget(s,a);
}
async function changeEffect(name,p,s,a){
 const item=await videoTarget(s,a);
 const start=(await item.getInPoint()).seconds,end=(await item.getOutPoint()).seconds;
 const at=a.at??start;
 check(at>=start&&at<end,'at 必须在素材入点和出点之间，不含出点');
 const rows=await effects(item,at);
 if(name==='pr_inspect_effects'){
  const media=P.ClipProjectItem.cast(await item.getProjectItem());
  const input={};
  for(const key of ['getInputLUTID','getEmbeddedLUTID']){
   try{input[key]=await media[key]()}catch(_){input[key]=null}
  }
  return {sourceIn:start,sourceOut:end,at,input,components:rows};
 }
 const chain=await item.getComponentChain();
 if(name==='pr_add_lumetri'){
  check(!rows.some(r=>r.type==='lumetri'||/lumetri/i.test(r.match)),'已有 Lumetri，请先回读');
  const names=(await P.VideoFilterFactory.getMatchNames()).filter(n=>lumetri.test(n));
  check(names.length===1,'无法确定唯一 Lumetri 滤镜');
  const filter=await P.VideoFilterFactory.createComponent(names[0]);
  const current=await guard(p,s,a);
  const fresh=await current.getComponentChain();
  check(fresh.getComponentCount()===rows.length && !(await effects(current,at)).some(r=>/lumetri/i.test(r.match)),'效果链已变化');
  await active(a.project);
  transact(p,'Wotagei • Lumetri',[()=>fresh.createAppendComponentAction(filter)]);
 }else{
  const type=name==='pr_set_opacity'?'opacity':'lumetri';
  const row=rows[a.component],param=row?.params.find(x=>x.index===a.parameter);
  check(row?.type===type && param && param.label===a.label && param.raw===a.expected,'参数或原值已变化，请先回读');
  const q=chain.getComponentAtIndex(a.component).getParam(a.parameter);
  const actions=[];
  if(a.at===undefined)check(!param.animated,'已有关键帧，须指定素材秒数');
  else{
   check(await q.areKeyframesSupported(),'不支持关键帧');
   if(!param.animated)actions.push(()=>q.createSetTimeVaryingAction(true));
  }
  actions.push(()=>{
   const key=q.createKeyframe(a.value);
   if(a.at===undefined)return q.createSetValueAction(key);
   key.position=tick(at);return q.createAddKeyframeAction(key);
  });
  await guard(p,s,a);
  check(q.displayName===a.label && q.isTimeVarying()===param.animated && await valueAt(q,at)===a.expected,'目标已变化');
  await active(a.project);
  transact(p,'Wotagei • '+param.key,actions);
 }
 try{
  const after=await effects(await guard(p,s,a),at);
  if(name==='pr_add_lumetri')check(after.length===rows.length+1&&after[rows.length].type==='lumetri','添加后未发现 Lumetri');
  else{
   const read=after[a.component]?.params.find(x=>x.index===a.parameter);
   check(read?.label===a.label&&Number.isFinite(read.raw)&&Math.abs(read.raw-a.value)<0.0001&&
    (a.at===undefined||read.animated),'参数回读不符');
  }
  return {committed:true,at,components:after};
 }catch(e){throw Error('已提交，核对效果后再继续，勿重复写入。'+e.message)}
}
async function replaceVideo(p,s,a,probe){
 check(a.acceptReset===true,'替换需确认重置效果');
 const before=await describe(s,true),target=await videoTarget(s,a);
 check(before.clips.some(c=>c.track==='V'+(a.track+1)&&c.index===a.index&&!c.offline&&same(c.path,a.source)),'无法核对旧素材');
 const source=await locate(p,a.media),type=P.Constants.MediaType.VIDEO;
 check(!same(a.source,a.media)&&!await source.obj.isOffline()&&!await source.obj.isSequence(),'替换来源无效');
 const time=await target.getStartTime(),duration=(await target.getDuration()).seconds;
 const srcIn=(await source.obj.getInPoint(type)).seconds,srcOut=(await source.obj.getOutPoint(type)).seconds;
 // Premiere 26.0.2 returns the unset TickTime sentinel for both unmarked bounds.
 // Allow only an untrimmed file, never silently discard one explicit source mark.
 const unmarked=srcIn===-400000&&srcOut===-400000;
 const explicit=srcIn===0&&Math.abs(srcOut-duration)<1e-7;
 check((unmarked||explicit)&&Math.abs(duration-(a.end-a.start))<1e-7&&
  probe&&Math.abs(probe.seconds-duration)<1e-7,'仅允许零入点、等时长替换');
 const interpretation=await source.obj.getFootageInterpretation();
 const fps=await interpretation.getFrameRate();
 check(Number.isFinite(fps)&&fps>0&&Math.abs(probe.frames/fps-duration)<1e-6,
  '素材解释帧率不匹配 '+fps+' / '+probe.fps);
 check(await target.getSpeed()===1&&!await target.isSpeedReversed()&&!await target.isAdjustmentLayer(),'不替换变速或调整图层');
 const ed=P.SequenceEditor.getEditor(s);
 await guard(p,s,a);
 await active(a.project);
 transact(p,'Wotagei • Replace video',[()=>ed.createOverwriteItemAction(source.it,time,a.track,0)]);
 try{
  await active(a.project);
  const after=await describe(s,true);
  const row=after.clips.find(x=>x.track==='V'+(a.track+1)&&x.index===a.index);
  const expected=before.clips.map(x=>x.track==='V'+(a.track+1)&&x.index===a.index?{...x,name:row?.name,path:row?.path}:x);
  check(row&&!row.offline&&same(row.path,a.media)&&JSON.stringify(after)===JSON.stringify({...before,clips:expected}),'时间线与预期不符');
  return {replaced:row,ripple:false};
 }catch(e){throw Error('覆盖已提交，请检查时间线，勿重试。'+e.message)}
}

async function perform(job,owned){
 const {name,args:a}=job;
 if(name==='pr_connect'){
  let p;try{p=await P.Project.getActiveProject()}catch(_){}
  return {connected:true,editVersion:3,project:p?clean(p.path):null,managed:!!(p&&owned.includes(norm(p.path)))};
 }
 if(name==='pr_new_project'){
  check(/[/\\]WOTA-[a-f0-9-]{36}\.prproj$/i.test(a.project),'工程名无效');
  const p=await P.Project.createProject(a.project);
  check(p&&same(p.path,a.project),'未创建目标工程');
  owned.push(norm(p.path));return {project:clean(p.path)};
 }
 if(name==='pr_list_projects'){
  const current=await P.Project.getActiveProject();
  const all=await views();
  if(current&&current.path&&!all.some(x=>same(x.path,current.path)))all.push(current);
  return {active:current?clean(current.path):null,projects:all.map(x=>({project:clean(x.path),managed:owned.includes(norm(x.path))}))};
 }
 if(name==='pr_close_project'){
  const current=await active(a.activeProject);
  const target=same(a.project,current.path)?current:(await views()).find(x=>same(x.path,a.project));
  check(target&&owned.includes(norm(target.path)),'仅可关闭指定的受管工程');
  const options=new P.CloseProjectOptions();
  options.setPromptIfDirty(true);
  options.setShowCancelButton(true);
  options.setIsAppBeingPreparedToQuit(false);
  await active(a.activeProject);
  check(same(target.path,a.project)&&await target.close(options),'关闭取消或失败');
  const now=await P.Project.getActiveProject();
  check(!(now&&same(now.path,a.project))&&!(await views()).some(x=>same(x.path,a.project)),'仍可见该工程，请检查');
  return {closed:clean(a.project),active:now?clean(now.path):null};
 }
 const p=await active(a.project);
 if(name==='pr_inspect'){
  const list=[];
  for(const s of (a.sequence?[await sequence(p,a.sequence)]:await p.getSequences()))list.push(await describe(s,!!a.sequence));
  return {project:clean(p.path),managed:owned.includes(norm(p.path)),sequences:list};
 }
 if(name==='pr_inspect_effects')return changeEffect(name,p,await sequence(p,a.sequence),a);
 check(owned.includes(norm(p.path)),'仅允许操作插件新建的独立工程');
 if(name==='pr_save_as'){
  check(!same(a.destination,p.path)&&/\.prproj$/i.test(a.destination),'另存路径无效');
  check(await p.saveAs(a.destination),'另存失败');
  const next=await active(a.destination);
  if(!owned.includes(norm(next.path)))owned.push(norm(next.path));
  return {saved:clean(next.path),project:clean(next.path),previous:clean(a.project)};
 }
 if(name==='pr_save_project'){check(await p.save(),'保存失败');return {saved:clean(p.path)}}
 if(name==='pr_import_media'||name==='pr_import_xml'){
  const xml=name==='pr_import_xml';
  const before=(await p.getSequences()).map(x=>String(x.guid));
  const root=await p.getRootItem();
  await active(a.project);
  check(await p.importFiles(xml?[a.xml]:a.files,true,root,false),'PR 拒绝导入');
  if(!xml)return {imported:a.files.length};
  const added=(await p.getSequences()).filter(x=>!before.includes(String(x.guid)));
  check(added.length>0,'没有检测到新增序列，先检查工程再决定是否重试');
  return {added:added.map(x=>x.name)};
 }
 if(name==='pr_create_sequence'){
  check(!(await p.getSequences()).some(x=>x.name===a.sequence),'序列重名');
  const source=await locate(p,a.media);
  await active(a.project);
  const s=await p.createSequenceFromMedia(a.sequence,[source.obj]);
  return describe(s,true);
 }
 const s=await sequence(p,a.sequence);
 if(name==='pr_replace_video')return replaceVideo(p,s,a,job.probe);
 if(['pr_set_opacity','pr_add_lumetri','pr_set_lumetri'].includes(name))return changeEffect(name,p,s,a);
 if(name==='pr_delete_clip')return removeOne(p,s,a);
 if(name==='pr_open_sequence'){
  await active(a.project);
  check(await p.openSequence(s),'打开失败');
  if(a.seconds!==undefined)check(await s.setPlayerPosition(tick(a.seconds)),'定位失败');
  return describe(s,false);
 }
 const actions=[];
 if(name==='pr_insert_clip'){
  const source=await locate(p,a.media);
  const ed=P.SequenceEditor.getEditor(s);
  actions.push(()=>ed.createInsertProjectItemAction(source.it,tick(a.seconds),a.videoTrack,a.audioTrack,true));
 }else{
  const audio=name==='pr_set_audio';
  check(audio||name==='pr_set_motion','不支持的任务');
  const item=(await clips(s,audio,a.track))[a.index];
  check(item&&await item.getName()===a.clip,'片段名或索引已改变');
  if(audio&&a.mute!==undefined)actions.push(()=>item.createSetDisabledAction(a.mute));
  if(!audio||a.level!==undefined){
   const chain=await item.getComponentChain();let comp;
   for(let i=0;i<chain.getComponentCount();i++){
    const c=chain.getComponentAtIndex(i);
    if((audio?/^(AE\.ADBE |ADBE )?Volume$|^音量$/i:/^(AE\.ADBE |ADBE )?Motion$|^运动$/i).test(await c.getMatchName())||
       (audio?/^(Volume|音量)$/:/^(Motion|运动)$/).test(await c.getDisplayName())){comp=c;break}
   }
   check(comp,'找不到内置组件');
   function set(idx,val,pattern){
    const q=comp.getParam(idx);
    check(q&&pattern.test(q.displayName),'参数名称不匹配，已停止');
    const dynamic=q.isTimeVarying();
    check(!dynamic||a.at!==undefined,'已有关键帧，请指定素材时间 at');
    if(a.at!==undefined&&!dynamic)actions.push(()=>q.createSetTimeVaryingAction(true));
    actions.push(()=>{
     const k=q.createKeyframe(val);
     if(a.at===undefined)return q.createSetValueAction(k);
     k.position=tick(a.at);return q.createAddKeyframeAction(k);
    });
   }
   if(audio)set(0,a.level,/^(Level|级别|电平|音量)$/i);
   else{
    if(a.scale!==undefined)set(1,a.scale,/^(Scale|缩放)$/i);
    if(a.position)set(0,new P.PointF(a.position[0],a.position[1]),/^(Position|位置)$/i);
   }
  }
 }
 check(actions.length,'无修改项');await active(a.project);
 let ok=false;
 p.lockedAccess(()=>{ok=p.executeTransaction(group=>{for(const fn of actions)group.addAction(fn())},'Wotagei Preview')});
 check(ok,'事务未提交');return {committed:true,sequence:s.name};
}
module.exports={perform};
