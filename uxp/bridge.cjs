'use strict';
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const str={type:'string',minLength:1},index={type:'integer',minimum:0},time={type:'number',minimum:0};
const specs=[];
function add(name,description,properties={},required=Object.keys(properties)){
 specs.push({name,description,inputSchema:{type:'object',properties,required,additionalProperties:false}})
}
const seq={project:str,sequence:str};
add('pr_connect','Check the Wotagei UXP panel in Premiere without launching or changing any project.');
add('pr_inspect','Inspect active project at absolute path. Include sequence name for track items, seconds and media status.',seq,['project']);
const requestId={type:'string',pattern:'^[a-zA-Z0-9_-]{8,80}$',description:'Unique operation ID. Reuse only for the identical request.'};
const edit={requestId,project:str},target={...edit,sequence:str};
add('pr_new_project','Create an isolated WOTA preview project. Returns generated project path. May change active project.',{requestId});
add('pr_import_media','Import trusted absolute local media paths into the managed root bin.',{...edit,files:{type:'array',items:str,minItems:1,maxItems:128}});
add('pr_import_xml','Experimental: import a trusted local FCP 7 XML and check for new sequences.',{...edit,xml:str});
add('pr_create_sequence','Create from one previously imported main source. Verify its format using pr_inspect.',{...target,media:str});
add('pr_insert_clip','Ripple insert a root item into managed sequence. Track indices zero-based. Use video-only files and separate music.',{...target,media:str,videoTrack:index,audioTrack:index,seconds:time});
const clip={...target,track:index,index,clip:str};
add('pr_set_motion','Set built-in Motion. Zero-based track and clip index, exact clip name. Scale in percent, normalized [x,y], optional at in source seconds.',{...clip,scale:{type:'number',minimum:0.01,maximum:1000},position:{type:'array',items:{type:'number'},minItems:2,maxItems:2},at:time},Object.keys(clip));
add('pr_set_audio','Set audio clip mute or native Level value (NOT dB); optional at in source seconds. Zero-based indices and exact clip name.',{...clip,mute:{type:'boolean'},level:{type:'number',minimum:0,maximum:1},at:time},Object.keys(clip));
add('pr_open_sequence','Open a named sequence in the active managed preview. Optional seconds for playhead.',{...target,seconds:time},Object.keys(target));
add('pr_save_project','Save only the active plugin-created preview project.',edit);

add('pr_list_projects','List visible project views and the active path, with management status. Read only.');
add('pr_delete_clip','Remove exactly one managed timeline item, non-ripple. Use zero-based track/index and exact seconds from pr_inspect. No source removal.',{...clip,kind:{type:'string',pattern:'^(video|audio)$'},start:time,end:time});
add('pr_save_as','Save active managed project as a new .prproj at an unused local absolute destination. Switches active project.',{...edit,destination:str});
add('pr_close_project','Close one managed project. Supply activeProject to guard against focus changes. Prompt if dirty. To preserve edits first call pr_save_as and close its returned path.',{...edit,activeProject:str});
const video={...clip,source:str,start:time,end:time};
const {requestId:unused,...inspect}=video;
const advanced=['pr_inspect_effects','pr_add_lumetri','pr_set_opacity','pr_set_lumetri','pr_replace_video'];
add('pr_inspect_effects','Read video effect chain and native values. Pass exact source path, timeline start/end and zero-based track/index from pr_inspect. at is optional source seconds.',{...inspect,at:time},Object.keys(inspect));
add('pr_add_lumetri','Append one default Lumetri only if absent. Inspect parameters before grading.',video);
const setting={...video,component:index,parameter:index,label:str,expected:{type:'number'},value:{type:'number'},at:time};
for(const name of ['pr_set_opacity','pr_set_lumetri']){
 add(name,'Set one native numeric control. Copy label, indices and expected raw value from pr_inspect_effects at the same source seconds. No percentage conversion. Omit at only for static values.',
  {...setting,value:name==='pr_set_opacity'?{type:'number',minimum:0,maximum:100}:{type:'number',minimum:-1000,maximum:1000}},
  Object.keys(setting).filter(k=>k!=='at'));
}
add('pr_replace_video','Overwrite one entire video clip with an imported equal-length video-only file. This resets clip effects. Requires explicit acceptance of effect loss.',{...video,media:str,acceptReset:{type:'boolean'}});
function checkStreams(file){
 const {execFileSync}=require('node:child_process');
 const sibling=path.resolve(__dirname,'..','ffprobe.exe');
 const probe=process.env.WOTA_FFPROBE||(fs.existsSync(sibling)?sibling:'ffprobe.exe');
 if(probe!=='ffprobe.exe')local(probe,/[/\\]ffprobe\.exe$/i);
 const data=execFileSync(probe,['-v','error','-protocol_whitelist','file','-format_whitelist','mov,avi,mxf','-show_entries','stream=codec_type,duration_ts,time_base,start_pts,nb_frames,r_frame_rate,avg_frame_rate','-of','json',file],
  {encoding:'utf8',timeout:10000,windowsHide:true});
 return streamInfo(JSON.parse(data).streams);
}
function streamInfo(streams){
 if(streams?.length!==1||streams[0].codec_type!=='video')throw Error('Expected exactly one video stream, no audio or data');
 const v=streams[0];
 function ratio(str){
  if(!/^\d+\/\d+$/.test(str))return NaN;
  const [n,d]=str.split('/').map(Number);return d>0?n/d:NaN;
 }
 const fps=ratio(v.avg_frame_rate),seconds=Number(v.duration_ts)*ratio(v.time_base);
 const frames=Number(v.nb_frames);
 // Do not infer a duration from a container's rounded display time.
 if(v.start_pts!==0||!Number.isSafeInteger(frames)||frames<1||!(fps>0)||!Number.isFinite(seconds)||
    fps!==ratio(v.r_frame_rate)||Math.abs(frames/fps-seconds)>1e-7)
  throw Error('Expected zero-start constant-rate video with consistent frame count and duration');
 return {fps,frames,seconds};
}

function fresh(f){
 if(!/^[a-z]:[\\/]/i.test(f)||!/[.]prproj$/i.test(f)||f.slice(3).split(/[\\/]/).some(s=>!s||/[.:*?"<>| ]$|[:*?"<>|]/.test(s)||/^(con|prn|aux|nul|com[0-9]|lpt[0-9])([.]|$)/i.test(s)))throw Error('Expected new local .prproj path');
 const dir=path.dirname(f);
 if(!fs.statSync(dir).isDirectory()||fs.realpathSync.native(dir).toLowerCase()!==path.normalize(dir).toLowerCase())throw Error('Invalid or redirected folder');
 try{fs.lstatSync(f);throw Error('Destination already exists')}catch(e){if(e.code!=='ENOENT')throw e}
}
function validate(v,s){
 if(s.type==='object'){
  if(!v||Array.isArray(v)||typeof v!=='object'||s.required.some(k=>!Object.hasOwn(v,k)))throw Error('Missing arguments');
  for(const k of Object.keys(v)){if(!Object.hasOwn(s.properties,k))throw Error('Unknown argument '+k);validate(v[k],s.properties[k])}
 }else if(s.type==='array'){
  if(!Array.isArray(v)||v.length<s.minItems||v.length>s.maxItems)throw Error('Invalid array');
  v.forEach(x=>validate(x,s.items));
 }else if(s.type==='string'){
  if(typeof v!=='string'||!v.trim()||v.length>4096||/[\x00-\x1f]/.test(v)||(s.pattern&&!new RegExp(s.pattern).test(v)))throw Error('Invalid string')
 }else if(s.type==='boolean'?typeof v!=='boolean':!Number.isFinite(v)||(s.type==='integer'&&!Number.isInteger(v))||v<s.minimum||v>s.maximum)throw Error('Invalid value');
}
function local(f,re){
 if(!/^[a-z]:[\\/][^:*?"<>|\x00-\x1f]+$/i.test(f)||!re.test(f)||!fs.statSync(f).isFile()||!re.test(fs.realpathSync.native(f)))throw Error('Invalid local file');
}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
function find(dir,depth=0){
 if(depth>6||!fs.existsSync(dir)||fs.lstatSync(dir).isSymbolicLink())return [];
 if(path.basename(dir)==='PluginData'&&path.basename(path.dirname(dir))==='com.wotagei.preview')return [dir];
 if(path.basename(dir)==='PluginData')return [];
 return fs.readdirSync(dir,{withFileTypes:true}).filter(x=>x.isDirectory()&&!x.isSymbolicLink()&&(depth||/^PPRO|^premiere/i.test(x.name))).flatMap(x=>find(path.join(dir,x.name),depth+1));
}
const root=path.resolve(__dirname,'..');
const read=f=>JSON.parse(fs.readFileSync(f,'utf8'));
async function dispatch(name,args={},test){
 const schema=specs.find(s=>s.name===name).inputSchema;
 validate(args,schema);
 if(name==='pr_set_motion'&&args.scale===undefined&&!args.position)throw Error('Specify scale or position');
 if(name==='pr_set_audio'&&args.level===undefined&&args.mute===undefined)throw Error('Specify mute or level');
 if(advanced.includes(name)&&args.end<=args.start)throw Error('Invalid video range');
 if(name==='pr_replace_video'&&args.acceptReset!==true)throw Error('Replacement resets effects');
 const home=path.join(process.env.APPDATA||'','Adobe','UXP');
 const base=test?.base||path.join(home,'PluginsStorage');
 const keyfile=test?.keyfile||path.join(home,'Plugins','External','com.wotagei.preview','pair.js');
 const key=fs.existsSync(keyfile)&&fs.readFileSync(keyfile,'utf8').match(/'([a-f0-9]{64})'/)?.[1];
 const live=[];
 for(const dir of find(base)){
  try{const h=read(path.join(dir,'ready.json'));if(h.version===1&&!h.paused&&Math.abs(Date.now()-h.time)<10000)live.push({dir,h})}catch{}
 }
 if(!key||live.length!==1){
  const reason=live.length>1?'Multiple active panels':'Start Premiere and check Wotagei Preview installation. After updating, save your work before restarting Premiere.';
  if(name==='pr_connect')return {connected:false,installed:!!key,reason};
  throw Error(reason);
 }
 const {dir,h}=live[0];
 if(['pr_list_projects','pr_delete_clip','pr_save_as','pr_close_project'].includes(name)&&![2,3].includes(h.editVersion))throw Error('Reload Premiere to activate Wotagei Preview 1.1');
 if(advanced.includes(name)&&h.editVersion!==3)throw Error('Requires Wotagei Preview 1.2');
 if(args.activeProject)local(args.activeProject,/\.prproj$/i);
 if(name==='pr_delete_clip'&&args.end<=args.start)throw Error('Invalid clip range');
 const media=/\.(mp4|mov|mxf|avi|wav|aif|aiff|mp3|flac|m4a|png|jpe?g|tiff?|psd)$/i;
 for(const f of args.files||[])local(f,media);
 if(args.media)local(args.media,media);
 const probe=name==='pr_replace_video'?checkStreams(args.media):undefined;
 if(args.project)local(args.project,/\.prproj$/i);
 if(args.xml){
  local(args.xml,/\.xml$/i);
  if(fs.statSync(args.xml).size>16777216)throw Error('XML too large');
  const x=fs.readFileSync(args.xml,'utf8');
  if(!/<xmeml[\s>]/i.test(x)||/<!ENTITY|<!DOCTYPE[^>]+(?:SYSTEM|PUBLIC)|<pathurl>\s*(?!file:\/\/(?:localhost)?\/[A-Za-z]:\/)/i.test(x))throw Error('Expected local xmeml');
 }
 const state=test?.state||path.join(process.env.LOCALAPPDATA,'WotageiPreview','receipts');
 fs.mkdirSync(state,{recursive:true});
 const id=crypto.randomUUID(),hash=crypto.createHash('sha256').update(JSON.stringify([name,args],Object.keys(args).sort())).digest('hex');
 const receipt=args.requestId&&path.join(state,args.requestId+'.json');
 if(receipt){
  if(fs.existsSync(receipt)){
   const r=read(receipt);if(r.hash!==hash)throw Error('Operation ID conflict');
   if(r.done)return r.data;
   throw Error('Previous operation unresolved. Inspect before retrying.');
  }
  if(name==="pr_save_as")fresh(args.destination);
  fs.writeFileSync(receipt,JSON.stringify({hash,id}),{flag:'wx'});
 }
 if(name==='pr_new_project')args={...args,project:path.join(root,'WOTA-'+id+'.prproj')};
 const request=path.join(dir,'job-'+id+'.json'),response=path.join(dir,'reply-'+id+'.json');
 const deadline=Date.now()+(test?.timeout||(['pr_close_project','pr_save_as'].includes(name)?90000:20000));
 const job={id,name,args,probe,session:h.session,deadline,key};
 fs.writeFileSync(request+'.tmp',JSON.stringify(job),{flag:'wx'});
 fs.renameSync(request+'.tmp',request);
 while(Date.now()<deadline){
  await sleep(150);
  if(!fs.existsSync(response))continue;
  let result;try{result=read(response)}catch{continue}
  fs.unlinkSync(response);
  if(!result.ok)throw Error(result.error);
  if(name==="pr_save_as")local(args.destination,/\.prproj$/i);
  if(receipt)fs.writeFileSync(receipt,JSON.stringify({hash,done:true,data:result.data}));
  return result.data;
 }
 try{fs.unlinkSync(request)}catch{}
 throw Error('UXP timed out. Inspect project before retrying.');
}
module.exports={specs,dispatch,checkStreams,streamInfo};
