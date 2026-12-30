const fs=require("node:fs"),p=require("node:path"),cr=require("node:crypto");
if(!process.env.APPDATA)throw Error("APPDATA unavailable");
const dest=p.join(process.env.APPDATA,"Adobe","UXP","Plugins","External","com.wotagei.preview");
const list=['host.js','index.html','manifest.json','panel.js'];
if(fs.existsSync(dest)){
 if(fs.lstatSync(dest).isSymbolicLink()||!fs.existsSync(p.join(dest,'pair.js'))||JSON.parse(fs.readFileSync(p.join(dest,'manifest.json'))).id!=='com.wotagei.preview')throw Error('Unknown plugin folder');
 if(list.some(f=>fs.lstatSync(p.join(dest,f)).isSymbolicLink()))throw Error('Unexpected link');
 if(list.every(f=>fs.readFileSync(p.join(dest,f)).equals(fs.readFileSync(p.join(__dirname,'panel',f))))){console.log("Already installed");process.exit(0)}
 fs.cpSync(dest,p.join(process.env.LOCALAPPDATA,"WotageiPreview","backup-"+Date.now()),{recursive:true,errorOnExist:true,force:false});
}
fs.mkdirSync(dest,{recursive:true});
for(const n of list)fs.copyFileSync(p.join(__dirname,'panel',n),p.join(dest,n));
if(!fs.existsSync(p.join(dest,'pair.js')))fs.writeFileSync(p.join(dest,'pair.js'),"module.exports='"+cr.randomBytes(32).toString('hex')+"';\n",{flag:'wx'});
console.log(dest);
