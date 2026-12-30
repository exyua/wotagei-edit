'use strict';
const storage=require('uxp').storage.localFileSystem;
const {perform}=require('./host.js');
const key=require('./pair.js');
let folder,paused=false,owned=[],session='',last=0;
const msg=s=>document.getElementById('status').textContent=s;
const write=async(n,x)=>{const f=await folder.createFile(n,{overwrite:true});await f.write(JSON.stringify(x))};
document.getElementById('pause').onclick=function(){
 paused=!paused;last=0;this.textContent=paused?'恢复接收':'暂停接收';
};
async function poll(){
 try{
  if(!folder){
   folder=await storage.getDataFolder();
   session=Date.now().toString(36)+'-'+Math.random().toString(36).slice(2);
   const files=await folder.getEntries();
   const reg=files.find(x=>x.name==='projects.json');
   if(reg)owned=JSON.parse(await reg.read());
  }
  const now=Date.now();
  if(now-last>2500){
   await write('ready.json',{session,paused,time:now,version:1,editVersion:3});
   last=now;
  }
  msg(paused?'已暂停':'已就绪 · 本机通信');
  if(!paused){
   const entries=await folder.getEntries();
   const req=entries.find(x=>/^job-[a-f0-9-]+\.json$/.test(x.name));
   if(req){
    const id=req.name.slice(4,-5);
    const j=JSON.parse(await req.read());
    await req.delete();
    if(j.key!==key||j.session!==session||j.id!==id||j.deadline<Date.now())return;
    let result;
    try{
     const data=await perform(j,owned);
     if(j.name==='pr_new_project'||j.name==='pr_save_as')await write('projects.json',owned);
     result={ok:true,data};
    }catch(e){result={ok:false,error:String(e.message||e)}}
    document.getElementById('op').textContent=j.name+(result.ok?' ✓':' · '+result.error);
    await write('reply-'+id+'.json',result);
   }
  }
 }catch(e){msg(String(e.message||e))}
 finally{setTimeout(poll,paused?1200:450)}
}
poll();
