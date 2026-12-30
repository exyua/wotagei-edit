'use strict';
// No running Premiere, media files or user profile required.
const assert=require('node:assert/strict');
const vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const {dispatch,streamInfo}=require('./bridge.cjs');
const time=seconds=>({seconds});
function param(displayName,v){
 const keys=new Map();
 return {displayName, animated:false, isTimeVarying(){return this.animated},
  areKeyframesSupported:()=>true,
  getValueAtTime:async t=>({value:keys.get(t.seconds)??v}),
  createKeyframe:value=>({value}),
  createSetValueAction:k=>()=>{v=k.value},
  createSetTimeVaryingAction(b){return ()=>{this.animated=b}},
  createAddKeyframeAction:k=>()=>keys.set(k.position.seconds,k.value)};
}
const component=(match,...p)=>({getMatchName:()=>match,getParamCount:()=>p.length,getParam:i=>p[i]});
const fx=[component('AE.ADBE Opacity',param('不透明度',1))];
const chain={getComponentCount:()=>fx.length,getComponentAtIndex:i=>fx[i],createAppendComponentAction:f=>()=>fx.push(f)};
function item(file,start,duration){
 return {getName:()=>file.split('/').pop(),getStartTime:()=>time(start),getEndTime:()=>time(start+duration),
  getDuration:()=>time(duration),getFootageInterpretation:()=>({getFrameRate:()=>25}),getInPoint:()=>time(0),getOutPoint:()=>time(duration),
  getMediaFilePath:()=>file,isOffline:()=>false,isSequence:()=>false,getSpeed:()=>1,isAdjustmentLayer:()=>false,
  isSpeedReversed:()=>false,getProjectItem(){return this},getComponentChain:()=>chain};
}
const target=item('D:/test/old.mov',3,4);
target.getInPoint=()=>time(11);target.getOutPoint=()=>time(15);
const video=[target,item('D:/test/next.mov',7,2)],audio=[item('D:/test/music.wav',0,9)];
const src=item('D:/test/new.mov',0,4);
const s={name:'take',guid:'1',getFrameSize:()=>({width:3840,height:2160}),getTimebase:()=>1,
 getVideoTrackCount:()=>1,getAudioTrackCount:()=>1,
 getVideoTrack:()=>({getTrackItems:()=>video}),getAudioTrack:()=>({getTrackItems:()=>audio})};
const project='D:/test/work.prproj';
let transactions=0;
const p={path:project,getSequences:()=>[s],getRootItem:()=>({getItems:()=>[src]}),
 lockedAccess:fn=>fn(),executeTransaction:fn=>{transactions++;fn({addAction:op=>op()});return true}};
const match='AE.ADBE Lumetri';
const api={Project:{getActiveProject:()=>p},Constants:{TrackItemType:{CLIP:1},MediaType:{VIDEO:1}},
 ClipProjectItem:{cast:x=>x},TickTime:{createWithSeconds:time},
 VideoFilterFactory:{getMatchNames:()=>[match],createComponent:()=>component(match,param('Contrast',0),param('饱和度',100))},
 SequenceEditor:{getEditor:()=>({createOverwriteItemAction:(it,t,v,a)=>()=>{
  assert.equal(it,src);assert.deepEqual([t.seconds,v,a],[3,0,0]);video[0]=item(it.getMediaFilePath(),3,4);
 }})}};
const host={exports:{}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'panel','host.js'),'utf8'),{module:host,require:()=>api});
const base={project,sequence:'take',clip:'old.mov',source:target.getMediaFilePath(),start:3,end:7,index:0,track:0};
const info={codec_type:'video',nb_frames:'100',start_pts:0,time_base:'1/12800',duration_ts:51200,avg_frame_rate:'25/1',r_frame_rate:'25/1'};
const call=(name,args={},owned=[project.toLowerCase()])=>host.exports.perform({name,probe:streamInfo([info]),args:{...base,...args}},owned);
async function run(){
 const o={component:0,parameter:0,label:'不透明度',expected:1,value:.35};
 const r=await call('pr_inspect_effects',{},[]);
 assert.equal(r.at,11);assert.equal(r.components[0].params[0].raw,1);
 await assert.rejects(call('pr_set_opacity',o,[]),/仅允许/);
 for(const patch of [{source:'D:/wrong.mov'},{start:2},{label:'wrong'},{at:15},{at:3},{expected:0}]){
  await assert.rejects(call('pr_set_opacity',{...o,...patch}));
 }
 await assert.rejects(dispatch('pr_set_opacity',{...base,...o,requestId:'invalid1',value:-1}),/Invalid value/);
 await assert.rejects(dispatch('pr_replace_video',{...base,requestId:'invalid2',media:src.getMediaFilePath(),acceptReset:false}),/resets/);
 assert.equal(transactions,0);
 const result=await call('pr_set_opacity',{...o,at:12});
 assert.equal(result.components[0].params[0].raw,.35);
 await assert.rejects(call('pr_set_opacity',o),/关键帧/);
 await call('pr_add_lumetri');
 await assert.rejects(call('pr_add_lumetri'),/已有/);
 const color={component:1,parameter:1,label:'饱和度',expected:100,value:112};
 assert.equal((await call('pr_set_lumetri',color)).components[1].params[1].raw,112);
 await assert.rejects(call('pr_set_lumetri',color),/原值/);
 const replace={media:src.getMediaFilePath(),acceptReset:true};
 src.getOutPoint=()=>time(5);
 await assert.rejects(call('pr_replace_video',replace),/等时长/);
 src.getOutPoint=()=>time(4);
 await assert.rejects(call('pr_replace_video',{...replace,acceptReset:false}),/重置/);
 assert.throws(()=>streamInfo([info,{codec_type:'audio'}]));
 for(const patch of [{nb_frames:'99'},{start_pts:1},{avg_frame_rate:'24/1'},{time_base:'1/0'}]){
  assert.throws(()=>streamInfo([{...info,...patch}]));
 }
 src.getOutPoint=()=>time(-400000);
 await assert.rejects(call('pr_replace_video',replace),/等时长/);
 src.getInPoint=()=>time(-400000);
 src.getFootageInterpretation=()=>({getFrameRate:()=>24});
 await assert.rejects(call('pr_replace_video',replace),/帧率/);
 src.getFootageInterpretation=()=>({getFrameRate:()=>25});
 const changed=await call('pr_replace_video',replace);
 assert.equal(changed.replaced.path,replace.media);assert.equal(changed.ripple,false);
 assert.equal(transactions,4);
 console.log('PASS native controls, keyframe bounds, stale values, ownership, duplicate Lumetri, duration and non-ripple replacement');
}
run().catch(e=>{console.error(e);process.exitCode=1});
