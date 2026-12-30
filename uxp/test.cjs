const fs=require('fs'),path=require('path'),assert=require('assert/strict'),vm=require('vm');
const {specs,dispatch}=require('./bridge.cjs');
const test=async()=>{
 const home=fs.mkdtempSync(path.join(require('os').tmpdir(),'wota-uxp-test-'));
 const opt={base:home,keyfile:path.join(home,'pair.js'),state:path.join(home,'receipts'),timeout:1500};
 const dir=path.join(home,'PPRO','26','External','com.wotagei.preview','PluginData');
 const file=path.join(home,'WOTA-12345678-1234-1234-1234-123456789abc.prproj');
 const key='b'.repeat(64);
 let timer,done=false;
 try{
  assert.equal(specs.length,11);
  assert.equal((await dispatch('pr_connect',{},opt)).connected,false);
  await assert.rejects(dispatch('pr_new_project',{requestId:'bad'},opt));
  fs.mkdirSync(dir,{recursive:true});
  fs.writeFileSync(opt.keyfile,"module.exports='"+key+"'");
  fs.writeFileSync(file,'test');
  const api={Project:{getActiveProject:async()=>project,createProject:async p=>({path:p})}};
  let saves=0;
  const project={path:file,save:async()=>{saves++;return true},getSequences:async()=>[]};
  const host={exports:{}};
  const src=n=>fs.readFileSync(path.join(__dirname,'panel',n+'.js'),'utf8');
  vm.runInNewContext(src('host'),{module:host,require:()=>api});
  const entry=n=>({name:n,read:async()=>fs.readFileSync(path.join(dir,n),'utf8'),write:async t=>fs.writeFileSync(path.join(dir,n),t),delete:async()=>fs.unlinkSync(path.join(dir,n))});
  const folder={getEntries:async()=>fs.readdirSync(dir).map(entry),createFile:async n=>entry(n)};
  const uxp={storage:{localFileSystem:{getDataFolder:async()=>folder}}};
  const req=n=>n==='uxp'?uxp:n==='./host.js'?host.exports:key;
  vm.runInNewContext(src('panel'),{require:req,document:{getElementById:()=>({})},setTimeout:f=>{if(!done)timer=setTimeout(f,15)}});
  await new Promise(r=>setTimeout(r,50));
  assert.equal((await dispatch('pr_connect',{},opt)).connected,true);
  await assert.rejects(dispatch('pr_save_project',{requestId:'deny0001',project:file},opt),/插件新建/);
  assert.equal(saves,0);
  const created=await dispatch('pr_new_project',{requestId:'create01'},opt);
  assert.deepEqual(created,await dispatch('pr_new_project',{requestId:'create01'},opt));
  const owned=[file.replaceAll('\\','/').toLowerCase()];
  await host.exports.perform({name:'pr_save_project',args:{project:file}},owned);
  assert.equal(saves,1);
  await assert.rejects(host.exports.perform({name:'pr_save_project',args:{project:file+'x'}},owned),/目标工程/);
  await assert.rejects(dispatch('pr_new_project',{requestId:'deny0001'},opt),/conflict/);
  done=true;clearTimeout(timer);
  await assert.rejects(dispatch('pr_connect',{},{...opt,timeout:200}),/timed out/);
  assert(!fs.readdirSync(dir).some(x=>x.startsWith('job-')));
  console.log('PASS offline, schema, panel IPC, authorization, dedupe, replay conflict, wrong project, timeout cleanup');
 }finally{
  done=true;clearTimeout(timer);
  if(path.dirname(home)===require('os').tmpdir()&&path.basename(home).startsWith('wota-uxp-test-')&&!fs.lstatSync(home).isSymbolicLink())fs.rmSync(home,{recursive:true});
 }
};
test().catch(e=>{console.error(e);process.exitCode=1});
