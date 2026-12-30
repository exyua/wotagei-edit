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
   for(const item of await clips(s,a,i)){
    const x={track:(a?'A':'V')+(i+1),name:await item.getName(),start:(await item.getStartTime()).seconds,end:(await item.getEndTime()).seconds};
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
async function perform(job,owned){
 const {name,args:a}=job;
 if(name==='pr_connect'){
  let p;try{p=await P.Project.getActiveProject()}catch(_){}
  return {connected:true,project:p?clean(p.path):null,managed:!!(p&&owned.includes(norm(p.path)))};
 }
 if(name==='pr_new_project'){
  check(/[/\\]WOTA-[a-f0-9-]{36}\.prproj$/i.test(a.project),'工程名无效');
  const p=await P.Project.createProject(a.project);
  check(p&&same(p.path,a.project),'未创建目标工程');
  owned.push(norm(p.path));return {project:clean(p.path)};
 }
 const p=await active(a.project);
 if(name==='pr_inspect'){
  const list=[];
  for(const s of (a.sequence?[await sequence(p,a.sequence)]:await p.getSequences()))list.push(await describe(s,!!a.sequence));
  return {project:clean(p.path),managed:owned.includes(norm(p.path)),sequences:list};
 }
 check(owned.includes(norm(p.path)),'仅允许操作插件新建的独立工程');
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
