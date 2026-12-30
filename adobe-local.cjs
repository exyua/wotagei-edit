const fs=require('fs'),cp=require('child_process'),path=require('path')
const root=__dirname.replaceAll('\\','/')+'/'
const hosts={pr:process.env.WOTA_PR || 'C:/Program Files/Adobe/Adobe Premiere Pro 2026/Adobe Premiere Pro.exe',ae:process.env.WOTA_AE || 'C:/Program Files/Adobe/Adobe After Effects 2026/Support Files/AfterFX.exe'}
if(/[\x00-\x1f]/.test(root))throw Error('Invalid installation directory')
const tools=[{name:'adobe_status',description:'List local Adobe applications, running state and generated projects',inputSchema:{type:'object',properties:{}}},{name:'adobe_assemble',description:'Start a new Premiere sequence or AE composition from ordered absolute local video paths. Premiere must be closed. AE uses an isolated instance. Check status for saved project.',inputSchema:{type:'object',properties:{host:{type:'string',enum:['pr','ae']},files:{type:'array',items:{type:'string'},minItems:1}},required:['host','files']}}]
function busy(h){return cp.execFileSync('C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',['-NoProfile','-NonInteractive','-Command',"if(Get-Process -Name '"+path.basename(hosts[h],'.exe')+"' -ErrorAction SilentlyContinue){'running'}else{'idle'}"],{windowsHide:true,encoding:'utf8'}).trim()!=='idle'}
tools.push({name:'ae_render',description:'Render Assembly from an adobe_assemble AEP basename in AdobeBridge using Adobe commandLineRenderer. Returns new MP4 path. Poll until file is complete.',inputSchema:{type:'object',properties:{project:{type:'string'}},required:['project']}})
const previewSchema={type:'object',properties:{project:{type:'string',description:'Absolute path to an existing local Premiere .prproj'}},required:['project'],additionalProperties:false}
tools.push({name:'pr_open_project',description:'Open or reuse a local .prproj for in-Premiere preview without closing, saving or replacing other projects. Checks the active Premiere window title. Does not import a sequence into another project.',inputSchema:previewSchema})
tools.push({name:'pr_preview_status',description:'Compare the active Premiere window title against a local preview project path, without launching the application.',inputSchema:previewSchema})
function preview(project,open){
 if(typeof project!=='string'||!/^[a-z]:[\\/][^:*?"<>|\x00-\x1f]+\.prproj$/i.test(project))throw Error('Expected an absolute local .prproj path')
 const file=path.resolve(project)
 if(!fs.statSync(file).isFile()||!(/^[a-z]:[\\/].+\.prproj$/i.test(fs.realpathSync.native(file))))throw Error('Expected a local Premiere project file')
 const titleScript="[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);$p=Get-Process -Name 'Adobe Premiere Pro' -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowHandle -ne 0} | Select-Object -First 1;if($p){$p.MainWindowTitle};exit 0"
 function title(){
  return cp.execFileSync('C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',['-NoProfile','-NonInteractive','-Command',titleScript],{windowsHide:true,encoding:'utf8',timeout:4000}).trim()
 }
 const match=t=>t.replace(/^Adobe Premiere(?: Pro)?(?: \d+)?\s*-\s*/i,'').replace(/\s*\*$/,'').toLowerCase()===file.toLowerCase()
 let current=title(),requested=false
 if(open&&!match(current)){
  if(!fs.existsSync(hosts.pr))throw Error('Premiere application missing')
  const child=cp.spawn(hosts.pr,[file],{stdio:'ignore',windowsHide:false,detached:true,shell:false})
  child.on('error',()=>{});if(!child.pid)throw Error('Unable to start Premiere')
  child.unref();requested=true
  const until=Date.now()+12000
  do{Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,650);current=title()}while(!match(current)&&Date.now()<until)
 }
 return {project:file,requested,active:match(current),windowTitle:current,verifiedBy:'window title',preview:'Premiere timeline'}
}
function run(name,{host:h,files,project}={}){
if(name==='pr_open_project'||name==='pr_preview_status')return preview(project,name==='pr_open_project')
if(name==='ae_render'){
 if(!fs.existsSync(hosts.ae))throw Error('After Effects application missing')
 if(typeof project!=='string'||!/^[a-f0-9-]{36}\.aep$/i.test(project)||!fs.statSync(root+project).isFile())throw Error('Expected generated project basename')
 const base=root+require('crypto').randomUUID(),out=base+'.mp4',script=base+'.jsx'
 fs.writeFileSync(script,'if(!app.project.file && !app.project.numItems && !app.project.dirty){gAECommandLineRenderer.Render("-project","'+root+project+'","-comp","Assembly","-output","'+out+'");app.exitAfterLaunchAndEval=true;}',{flag:'wx'})
 const p=cp.spawn(hosts.ae,['-noui','-m','-r',script],{windowsHide:true,stdio:'ignore',detached:true});p.unref();return {launched:p.pid,expected:out}
}
if(name==='adobe_status')return {pr:busy('pr'),ae:busy('ae'),prFound:fs.existsSync(hosts.pr),aeFound:fs.existsSync(hosts.ae),root,projects:fs.readdirSync(root).filter(f=>/\.(aep|prproj)$/i.test(f)).map(f=>[f,fs.statSync(root+f).size])}
if(name!=='adobe_assemble'||!['pr','ae'].includes(h)||!Array.isArray(files)||!files.length||files.some(f=>typeof f!=='string'|| !/^[a-z]:[\\/].+\.(mov|mp4|mxf|avi|m4v)$/i.test(f)||!fs.statSync(f).isFile()))throw Error('Invalid local video inputs')
if(!fs.existsSync(hosts[h]))throw Error('Adobe application missing')
if(h==='pr' && busy(h))throw Error('Premiere is running. Use pr_open_project for an existing preview project.')
let id=root+require('crypto').randomUUID(),out=id+(h==='pr'?'.prproj':'.aep'),script=id+'.jsx'
let body='(function(){var files='+JSON.stringify(files.map(f=>f.replaceAll('\\','/')))+',out="'+out+'",i,p,a=[],t=0,c,v,l;'+(h==='pr'?
'if(app.project && (app.project.path || (app.project.rootItem && app.project.rootItem.children.numItems)))return;app.newProject(out);p=app.project;for(i=0;i<files.length;i++){if(!p.importFiles([files[i]],true,p.rootItem,false))throw Error("import");a.push(p.rootItem.children[p.rootItem.children.numItems-1]);}p.createNewSequenceFromClips("Assembly",a,p.rootItem);p.save();':
'if(app.project && (app.project.numItems || app.project.file || app.project.dirty))return;p=app.project;for(i=0;i<files.length;i++){v=p.importFile(new ImportOptions(File(files[i])));a.push(v);t+=v.duration;}v=a[0];c=p.items.addComp("Assembly",v.width,v.height,v.pixelAspect,t,v.frameRate);t=0;for(i=0;i<a.length;i++){l=c.layers.add(a[i]);l.startTime=t;t+=a[i].duration;}p.save(File(out));app.exitAfterLaunchAndEval=true;')+'})();'
fs.writeFileSync(script,'\ufeff'+body,{flag:'wx'})
let child=cp.spawn(hosts[h],h==='pr'?['/C','es.processFile',script.replaceAll('/','\\')]:['-noui','-m','-r',script],{stdio:'ignore',detached:true,windowsHide:true});child.unref();return {launched:child.pid,expected:out}
}
const ux=require('./uxp/bridge.cjs');tools.push(...ux.specs);function route(name,args){return ux.specs.some(t=>t.name===name)?ux.dispatch(name,args):run(name,args)}
require('readline').createInterface({input:process.stdin}).on('line',async line=>{
let q;try{q=JSON.parse(line)}catch{return}if(q.id==null)return
let result;try{switch(q.method){case 'initialize':result={protocolVersion:q.params.protocolVersion,capabilities:{tools:{}},serverInfo:{name:'adobe-local',version:'1.3.0'}};break;case 'tools/list':result={tools};break;case 'tools/call':result={content:[{type:'text',text:JSON.stringify(await route(q.params.name,q.params.arguments))}]};break;case 'ping':result={};break;default:return console.log(JSON.stringify({jsonrpc:'2.0',id:q.id,error:{code:-32601,message:'Unknown method'}}))}}catch(e){result={isError:true,content:[{type:'text',text:String(e)}]}}console.log(JSON.stringify({jsonrpc:'2.0',id:q.id,result}))})




