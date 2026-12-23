(async (action, decisions={})=>{
const cfg=load("mealConfig");
const {root,page,log,master}=cfg;
if(!root||/['\r\n]/.test(root))throw Error("invalid_root");
if(["scan","finish","publish"].includes(action)&&!cfg.enabled)throw Error("disabled");

const guard=(condition,why)=>{if(!condition)throw Error(why)};
const keys=["Kcal","Protein","Fat","Carb"];
const py="$env:PYTHONUTF8='1';$env:PYTHONDONTWRITEBYTECODE='1';[Console]::OutputEncoding=[Text.Encoding]::UTF8;$OutputEncoding=[Text.UTF8Encoding]::new($false);Set-Location -LiteralPath '"+root+"';";
async function local(op,info){
  const tty=op==="io";
  const input=op==="checkpoint"?"@'\n"+JSON.stringify(info)+"\n'@ | ":"";
  const cmd=py+input+"& '.\\env\\Scripts\\python.exe' '.\\stage.py' "+op;
  let a=await tools.exec_command({cmd,tty,yield_time_ms:tty?100:30000,max_output_tokens:40000});
  let output=a.output;
  if(tty){
    guard(a.session_id,"input_unavailable");
    a=await tools.write_stdin({session_id:a.session_id,chars:JSON.stringify(info).replace(/[^\x20-\x7e]/g,c=>"\\u"+c.charCodeAt(0).toString(16).padStart(4,"0"))+"\r",yield_time_ms:1000});
    output=a.output
  }
  while(a.session_id){a=await tools.write_stdin({session_id:a.session_id,chars:"",yield_time_ms:20000});output+=a.output}
  const r=output.match(/PFC_RESULT ([^\r\n\x1b]+)/);guard(r,"stage_"+op);return JSON.parse(r[1])
}
async function notion(method,p){
 const ans=await tools["mcp__codex_apps__notion_"+method](p);
 guard(!ans.isError,"notion_"+method);
 const body=ans.content.map(x=>x.text||"").join("\n");
 try{return JSON.parse(body)}catch{return body}
}
function eq(name,value){
 return {type:"property",property:name,propertyType:"text",operator:"string_is",value:{type:"exact",value}}
}
let pageCache=null;
const vid={ [log]:cfg.log_view,[master]:cfg.master_view };
async function query(ds,f){
 const floor=[dayAt(Date.now()-33*86400000),...(load("pfcBatch")?.photos||[]).map(x=>x.day)].sort()[0];
 let all=ds===log?pageCache:null;
 if(!all){
  all=[];let cursor;
  do{
   const data={mode:"view",view_url:"view://"+vid[ds],page_size:100,filter_properties:"all"};
   if(cursor)data.start_cursor=cursor;
   const result=await notion("query_data_sources",{data});
   guard(Array.isArray(result.results),"query_failed");
   all.push(...result.results);
   if(ds===log&&action!=="recover"&&all.some(row=>row["date:集計日:start"]&&row["date:集計日:start"]<floor))break;
   cursor=result.next_cursor;guard(!result.has_more||cursor,"cursor_missing")
  }while(cursor);
  if(ds===log)pageCache=all
 }
 if(!f)return all;
 if(f.property==="集計日")return all.filter(x=>x["date:集計日:start"]===f.value.value);
 if(f.property==="使用中")return all.filter(x=>x["使用中"]==="__YES__");
 return all.filter(x=>x[f.property]===f.value.value)
}
async function verify(){
 for(const [db,ds,title] of [[cfg.log_db,log,"Meal Log"],[cfg.master_db,master,"Meal Master"]]){
  const r=await notion("fetch",{id:db}), s=r.text||r;
  const section=s.split('<view url="view://'+vid[ds]+'">')[1];
  guard(section,"index_missing");
  const config=JSON.parse(section.split("</view>")[0].trim());
  guard(config.dataSourceUrl==="collection://"+ds&&!config.advancedFilter&&!config.filter,"index_filtered");
  if(ds===log)guard(config.sorts?.[0]?.property==="集計日"&&config.sorts[0].direction==="descending","index_sort");
  guard(s.includes("/p/"+page+'"')&&s.includes("collection://"+ds)&&s.includes("Database is: "+title+"\n"),"wrong_database")
 }
}
const dayFilter=day=>({type:"property",property:"集計日",propertyType:"date",operator:"date_is",value:{type:"exact",value:day}});
const dayAt=t=>new Date(t+4*3600000).toISOString().slice(0,10);
function target(row){const id=row.url?.match(/\/p\/([a-f0-9]{32})/i)?.[1];guard(id,"missing_id");return id}
async function patch(row,properties){pageCache=null;return await notion("notion_update_page",{page_id:target(row),command:"update_properties",properties})}
async function source(path,after,until){
 const found=[];let p={path,object_types:["file"],recursive:false,max_results:600};
 do{
  const res=await tools.mcp__codex_apps__dropbox_list_folder(p),q=res.structuredContent;
  guard(!res.isError&&q?.entries,"dropbox_listing");
  for(const x of q.entries){
   const t=Date.parse(x.modified_time);guard(Number.isFinite(t),"dropbox_time");
   if(t<after||t>=until||!/\.(jpe?g|heic|heif|png|webp)$/i.test(x.name))continue;
   guard(x.path_display.toLowerCase()===path+"/"+x.name.toLowerCase(),"unexpected_path");found.push(x)
  }
  p=q.has_more?{cursor:q.cursor}:null
 }while(p);return found
}
async function scan(){
 const state=await local("start");store("pfcActive",true);store("pfcBatch",null);store("pfcIntakeFailures",null);
 try{
  await verify();
  const until=Date.parse(state.until),after=Math.max(Date.parse(state.cutover),Date.parse(state.last)-48*3600000);
  guard(after<=until,"clock");
  const year=t=>new Date(t+32400000).getUTCFullYear();
  let list=[];
  for(let y=year(after);y<=year(until);y++)list.push(...await source("/"+y+"_meal",after,until));
  if(year(after)===year(until)&&new Date(until+32400000).getUTCMonth()===0)list.push(...await source("/"+(year(until)-1)+"_meal",after,until));
  const pending=[], previews={}, failures=[], seen=new Set(state.done);
  list.sort((a,b)=>a.modified_time.localeCompare(b.modified_time));
  for(let start=0;start<list.length;start+=9){
   const group=list.slice(start,start+9);
   const r=await tools.mcp__codex_apps__dropbox_download_link({entries:group.map(f=>f.file_id),expiration_in_sec:600});
   const inputs=[];
   guard(!r.isError&&r.structuredContent?.entries?.length===group.length,"dropbox_links");
   for(const [j,x] of r.structuredContent.entries.entries()){
     const hash=x.content_hash;guard(/^[0-9a-f]{64}$/.test(hash),"hash_missing");
     if(seen.has(hash))continue;
     guard(!x.path_display||x.path_display===group[j].path_display,"photo_moved");
     seen.add(hash);
     inputs.push({hash,url:x.download_url,path:group[j].path_display,client:group[j].client_modified,server:group[j].modified_time})
   }
   if(!inputs.length)continue;
   guard((await local("io",{action:"download",list:inputs})).ok,"download_stage");
   const result=await local("result");
   guard(result.length===inputs.length&&result.every((r,j)=>r.hash===inputs[j].hash),"batch_mismatch");
   for(const x of result){
    if(x.error){guard(/^[a-z_]{1,32}$/.test(x.error),"invalid_error");failures.push({hash:x.hash,reason:x.error});continue}
    guard(x.preview,"photo_unreadable");previews[x.hash]=x.preview;delete x.preview;pending.push(x)
   }
  }
  pending.sort((a,b)=>a.time.localeCompare(b.time));
  store("pfcPreviews",previews);
  store("pfcIntakeFailures",failures);
  store("pfcBatch",{until:state.until,photos:pending});
  text({newPhotos:pending.length,skipped:list.length-pending.length-failures.length,unreadable:failures.length,reasons:failures.map(x=>x.reason),days:[...new Set(pending.map(x=>x.day))]});
  if(pending.length){
    const masters=await query(master,{type:"property",property:"使用中",propertyType:"checkbox",operator:"checkbox_is",value:{type:"exact",value:true}});
    store("pfcCompareMasters",masters.map(m=>Object.fromEntries(["料理名","別名","規格","ブランド","基準量","単位","根拠","調理状態",...keys].map(k=>[k,m[k]]))));
    text(masters.map(m=>Object.fromEntries(["url","料理名","別名","規格","ブランド","基準量","単位","根拠",...keys].map(k=>[k,m[k]]))));
    for(const [i,x] of pending.entries()){
      text({photo:i+1,time:x.time,day:x.day,source:x.source});
      image((await tools.view_image({path:root+"\\work\\"+x.hash+".jpg"})).image_url)
    }
  }
 }catch(e){await stop();throw e}
}
async function stop(){store("pfcPreviews",null);if(load("pfcActive")){await local("stop");store("pfcActive",false)}}
function complete(rows){
 if(!rows.length)return false;
 const n=rows[0]["明細数"],pid=rows[0]["写真ID"];
 return Number.isInteger(n)&&n>0&&rows.length===n&&rows.every(r=>r["明細数"]===n&&r["写真ID"]===pid)&&
   rows.every((_,i)=>rows.some(r=>r["明細ID"]===pid+"-"+(i+1)))
}
function stats(rows,day){
 const groups=new Map(),total=[0,0,0,0];let accepted=0,estimated=0,hold=0;
 for(const r of rows){
  const pid=r["写真ID"];if(!/^codex-[a-f0-9]{64}$/.test(pid))continue;
  if(!groups.has(pid))groups.set(pid,[]);groups.get(pid).push(r)
 }
 for(const group of groups.values()){
  const relevant=day?group.filter(r=>r["date:集計日:start"]===day):group;
  if(!relevant.length)continue;
  if(!complete(group)||group.some(r=>r["取込完了"]!=="__YES__")){hold++;continue}
  for(const r of relevant){
   if(r["状態"]==="除外")continue;
   if(!["採用","暫定"].includes(r["状態"])){hold++;continue}
   const values=keys.map(k=>r["修正"+k]??(r["基準"+k]!=null&&r["倍率"]!=null?r["基準"+k]*r["倍率"]:NaN));
   if(!values.every(v=>Number.isFinite(v)&&v>=0)){hold++;continue}
   values.forEach((v,i)=>total[i]+=v);accepted++;if(r["状態"]==="暫定")estimated++
  }
 }
 return {total,accepted,estimated,hold}
}

function linkIndex(rows,todo){
 const groups=new Map(),days={};
 for(const row of rows){
  const pid=row["写真ID"];
  if(!/^codex-[0-9a-f]{64}$/.test(pid))continue;
  if(!groups.has(pid))groups.set(pid,[]);
  groups.get(pid).push(row)
 }
 for(const group of groups.values()){
  if(!complete(group)||!group.every(r=>r["取込完了"]==="__YES__"))continue;
  for(const r of group){
   const day=r["date:集計日:start"],url=r["写真リンク"];
   if(!Object.hasOwn(todo,day)||!["採用","暫定"].includes(r["状態"])||!url||!r["取込情報"]?.endsWith(" / Dropboxリンク"))continue;
   const urls=days[day]??=[];
   if(!urls.includes(url))urls.push(url)
  }
 }
 return days
}
async function prepareLinks(todo){
 try{
  const days=linkIndex(await query(log),todo);
  if(!Object.keys(days).length)return;
  const reply=await local("io",{action:"link_index",days});
  guard(reply.ok,"link_index")
 }catch{text({photoLinks:"link_index_pending"})}
}
function properties(x,d,i,n){
 const pid="codex-"+x.hash;
 const state=d.state||"暫定";
 guard(["暫定","採用","保留","除外"].includes(state)&&d.name&&d.basis&&d.reason&&d.portion,"dish");
 const p={"料理名":d.name,"写真ID":pid,"明細ID":pid+"-"+(i+1),"明細数":n,"取込完了":"__NO__","取込情報":"Codex / "+x.source,
   "date:食事日時:start":x.time,"date:食事日時:is_datetime":1,"date:集計日:start":x.day,"date:集計日:is_datetime":0,
   "状態":state,"根拠":d.basis,"分量":d.portion,"理由":d.reason,"倍率":d.mult??1,"非公開参照":"Dropbox / "+x.hash.slice(0,16),"規格":d.spec||""};
 guard(Number.isFinite(p["倍率"])&&p["倍率"]>=0&&p["倍率"]<=100,"multiplier");
 if(d.master){guard(/^https:\/\/app\.notion\.com\/p\/[0-9a-f]{32}$/.test(d.master),"master");p.Master=JSON.stringify([d.master])}
 if(d.source){guard(/^https:\/\/[a-z0-9.-]+\/[A-Za-z0-9._/-]+$/.test(d.source),"source");p["出典URL"]=d.source}
 if(d.checked){guard(/^\d{4}-\d\d-\d\d$/.test(d.checked),"checked");p["date:確認日:start"]=d.checked;p["date:確認日:is_datetime"]=0}
 if(state==="採用")guard(d.master||d.source||d.basis.includes("表示"),"evidence");
 if(state==="暫定"||state==="採用"){
  guard(d.v?.length===4,"values");
  keys.forEach((k,j)=>{const v=d.v[j];guard(Number.isFinite(v)&&v>=0&&v<=[15000,1000,1000,3000][j],"range");p["基準"+k]=v})
 }
 return p
}
async function savePhoto(x,d){
 const pid="codex-"+x.hash,read=()=>query(log,eq("写真ID",pid));
 const old=await read();
 if(complete(old)&&old.every(r=>r["取込完了"]==="__YES__"))return 0;
 guard(d&&Array.isArray(d.items)&&d.items.length>0&&d.items.length<=30,"decision");
 const all=d.items.map((item,i)=>properties(x,item,i,d.items.length));
 guard(old.every(o=>o["明細数"]===all.length&&all.some(p=>p["明細ID"]===o["明細ID"]&&p["料理名"]===o["料理名"])),"changed_incomplete");
 const preview=action==="rehearse"?x.sampleLink:load("pfcPreviews")?.[x.hash];
 guard(typeof preview==="string"&&preview.startsWith("https://www.dropbox.com/preview/"),"link_missing");
 for(const p of all){p["写真リンク"]=preview;p["取込情報"]+=" / Dropboxリンク"}
 const missing=all.filter(p=>!old.some(o=>o["明細ID"]===p["明細ID"]));
 if(missing.length){
   pageCache=null;const inserted=await notion("notion_create_pages",{parent:{data_source_id:log},pages:missing.map(properties=>({properties}))});
   guard(inserted.pages?.length===missing.length,"creation_unknown")
 }
 const allRows=await read();
 guard(complete(allRows),"incomplete");
 guard(allRows.every(r=>!r["取込情報"]?.endsWith(" / Dropboxリンク")||r["写真リンク"]===preview),"link_changed");
 for(const p of missing){
  const row=allRows.find(r=>r["明細ID"]===p["明細ID"]);
  guard(row&&row["写真リンク"]===preview&&row["date:集計日:start"]===x.day&&row["料理名"]===p["料理名"]&&row["倍率"]===p["倍率"]&&row["状態"]===p["状態"]&&keys.every(k=>(row["基準"+k]??null)===(p["基準"+k]??null)),"readback")
 }
 for(const row of allRows)if(row["取込完了"]!=="__YES__")await patch(row,{"取込完了":"__YES__"});
 const final=await read();
 guard(complete(final)&&final.every(r=>r["取込完了"]==="__YES__"),"not_committed");
 return missing.length
}
async function diary(todo,mode){
  guard(["publish","plan","adopt"].includes(mode),"mode");
  if(!Object.keys(todo).length)return;
  const body=JSON.stringify(todo);
  guard(/^[0-9{}\[\]",:.\-nul]+$/.test(body)&&body.length<12000,"invalid_totals");
  const credentials="$ErrorActionPreference='Stop';$dir='.\\secrets';$env:PFC_DIARY_NOTION=[Net.NetworkCredential]::new('',(Import-Clixml -LiteralPath (Join-Path $dir 'NOTION_TOKEN.clixml'))).Password;$env:PFC_DIARY_WORKER=[Net.NetworkCredential]::new('',(Import-Clixml -LiteralPath (Join-Path $dir 'WORKERS_BEARER_TOKEN.clixml'))).Password;";
  const cmd=py+credentials+"'"+body+"' | & '.\\env\\Scripts\\python.exe' '.\\diary_sync.py' "+mode;
  let a=await tools.exec_command({cmd,yield_time_ms:30000}),out=a.output;
  while(a.session_id){a=await tools.write_stdin({session_id:a.session_id,chars:"",yield_time_ms:30000});out+=a.output}
  const match=out.match(/PFC_RESULT ([^\r\n]+)/);
  guard(a.exit_code===0&&match,"diary_runner");
  const status=JSON.parse(match[1]);
  const {_links,...nutrition}=status;
  text({diary:nutrition,...(_links?{photoLinks:_links}:{})});
  guard(Object.keys(todo).every(day=>["verified","synced","cleared","untracked","unchanged",...(mode==="plan"?["ready"]:[])].includes(status[day])),"diary_pending")
}
async function syncExisting(mode){
  const state=await local("start");
  try{
    await verify();
    const days=new Set(),todo={};
    for(let n=0;n<=31;n++)days.add(dayAt(Date.parse(state.until)-n*86400000));
    if(mode==="adopt"){
      guard(!cfg.enabled&&Array.isArray(decisions)&&decisions.length>0&&decisions.every(day=>days.has(day)),"review_dates");
      for(const day of decisions){
        await reconcile(day,state.until,todo,true);
        guard(todo[day]&&todo[day][0]!==null,"missing_meal")
      }
    }else for(const day of days)await reconcile(day,state.until,todo,mode==="plan");
    await diary(todo,mode)
  }finally{await local("stop")}
}
async function reconcile(day,at,todo={},dry=false){
 const rows=(await query(log,dayFilter(day))).filter(r=>/^codex-[0-9a-f]{64}$/.test(r["写真ID"]));
 if(!rows.length)return;
 const result=stats(await query(log),day),[k,p,f,c]=result.total.map(x=>Math.round((x+1e-9)*10)/10);
 if(day>=cfg.first_day){
   if(result.accepted)todo[day]=[k,p,f,c];
   else if(!result.hold&&rows.every(r=>r["状態"]==="除外"))todo[day]=[null,null,null,null];
 }
 if(dry)return;
 const sum=result.accepted?k+" kcal   /   P "+p+" g   F "+f+" g   C "+c+" g　｜　"+result.accepted+"品（暫定"+result.estimated+"品）"+(result.hold?"　保留 "+result.hold:""):"";
 const prev=rows.filter(r=>r["日次集計"]),first=prev[0]||rows.find(r=>r["取込完了"]==="__YES__"&&["暫定","採用"].includes(r["状態"]));
 if(first&&(first["日次集計"]||"").replace(/[\\\s]/g,"")!==sum.replace(/[\\\s]/g,"")){
   await patch(first,{"日次集計":sum,"date:最終同期:start":at,"date:最終同期:is_datetime":1});
   const after=await query(log,eq("明細ID",first["明細ID"]));
   const norm=s=>(s||"").replace(/[\\\s]/g,"");
   guard(after.length===1&&norm(after[0]["日次集計"])===norm(sum),"daily_readback")
 }
 for(const x of prev.slice(1))await patch(x,{"日次集計":""});
 if(result.accepted||result.hold)text({day,summary:sum,hold:result.hold})
}
async function finish(){
 guard(load("pfcActive"),"scan_first");
 const batch=load("pfcBatch"),days=new Set(),hashes=[];let added=0,fail=0;
 try{
  await verify();
  for(let i=0;i<batch.photos.length;i++){
    const x=batch.photos[i],d=decisions[i+1];
    try{
      if(d?.skip==="nonfood"||d?.skip==="exact_duplicate"){hashes.push(x.hash);continue}
      days.add(x.day);added+=await savePhoto(x,d);hashes.push(x.hash)
    }catch(e){fail++;text({photo:i+1,problem:String(e.message).match(/^[a-z_]+$/)?.[0]||"check_photo"})}
  }
  const todo={};
  for(let n=0;n<=31;n++)days.add(dayAt(Date.parse(batch.until)-n*86400000));
  for(const day of days)await reconcile(day,batch.until,todo);
  await prepareLinks(todo);
  await diary(todo,"publish");
  await local("checkpoint",{until:fail||load("pfcIntakeFailures")?.length?null:batch.until,hashes});
  const unreadable=load("pfcIntakeFailures")||[];
  text({received:batch.photos.length+unreadable.length,readable:batch.photos.length,added,failed:fail,unreadable:unreadable.length,reasons:unreadable.map(x=>x.reason),updated:!fail&&!unreadable.length});
  guard(!fail,"pending_photos")
 }finally{await stop()}
}
if(action==="rehearse"){
const rows=[],x={hash:"0".repeat(64),sampleLink:"https://www.dropbox.com/preview/2001_meal/example.jpg",day:dayAt(Date.now()),source:"EXIF",time:new Date().toISOString()},d={items:[[550,50,10,65],[75,6.5,5.2,0.2]].map((v,i)=>({name:"sample"+i,v,portion:"1",reason:"test",basis:"推定"}))};
let inserts=0,crash=true;
notion=async(method,args)=>{
 if(method==="query_data_sources")return {results:rows.map(x=>({...x}))};
 if(method==="notion_create_pages"){
  for(const p of args.pages){
    inserts++;
    rows.push({...p.properties,url:"https://app.notion.com/p/"+String(inserts).padStart(32,"0")});
    if(crash){crash=false;throw Error("lost")}
  }
  return {pages:args.pages}
 }
 if(method==="notion_update_page"){
  const row=rows.find(r=>target(r)===args.page_id);Object.assign(row,args.properties);return {}
 }
 throw Error("mock_only")
};
try{await savePhoto(x,d)}catch(e){guard(e.message==="lost","interruption")}
guard(rows.length===1&&stats(rows).accepted===0,"partial");
const today={[x.day]:true};
guard(!linkIndex(rows,today)[x.day],"partial_links");
pageCache=null;
guard(await savePhoto(x,d)===1,"resume");
guard(await savePhoto(x,d)===0&&inserts===2,"duplicate");
guard(rows.every(r=>r["写真リンク"]===x.sampleLink&&!r["写真"]),"private_links");
const shared=linkIndex(rows,today)[x.day];
guard(shared?.length===1&&shared[0]===x.sampleLink,"dedup_links");
guard(!linkIndex(rows.map(r=>({...r,"取込情報":"Codex / EXIF"})),today)[x.day],"legacy_links");
await reconcile(x.day,x.time);guard(rows[0]["日次集計"].startsWith("625 kcal"),"total");
pageCache=null;rows[0]["倍率"]=.5;
await reconcile(x.day,x.time);guard(rows[0]["日次集計"].startsWith("350 kcal"),"half");
rows[0]["修正Kcal"]=0;pageCache=null;await reconcile(x.day,x.time);guard(rows[0]["日次集計"].startsWith("75 kcal"),"zero");
pageCache=null;rows[0]["状態"]="除外";rows[1]["状態"]="除外";await reconcile(x.day,x.time);guard(!rows[0]["日次集計"],"exclude");
guard(!linkIndex(rows,today)[x.day],"excluded_links");
text({inserts,final:rows.length,verified:true,privateLinks:true});return
}
// Explicit offline-operator recovery. Read Notion only, rebuild the local de-dup list.
if(action==="recover"){
 guard(!cfg.enabled,"stop_before_recovery");
 await local("start");
 try{
  await verify();
  const groups=new Map();
  for(const row of await query(log)){
   const id=row["写真ID"];
   if(!/^codex-[a-f0-9]{64}$/.test(id))continue;
   if(!groups.has(id))groups.set(id,[]);
   groups.get(id).push(row)
  }
  const done=[];
  for(const [id,rows] of groups){
   guard(complete(rows)&&rows.every(r=>r["取込完了"]==="__YES__"),"review_partial_photos");
   done.push(id.slice(6))
  }
  guard(done.length>0,"empty_history");
  for(let i=0;i<done.length;i+=40)await local("checkpoint",{hashes:done.slice(i,i+40)});
  text({recoveredPhotos:done.length})
 }finally{await local("stop")}
 return
}
if(["plan","publish","adopt"].includes(action))return syncExisting(action);
if(action==="scan")return scan();
if(action==="finish")return finish();
if(action==="stop")return stop();
if(action==="verify"){
 await verify();
 const rows=await query(log,dayFilter(dayAt(Date.now())));
 const masters=await query(master,{type:"property",property:"使用中",propertyType:"checkbox",operator:"checkbox_is",value:{type:"exact",value:true}});
 text({rows:rows.length,masters:masters.length,verified:true});return
}
if(action==="test"){
 const x={hash:"a".repeat(64),time:"2001-01-01T22:00:00+09:00",day:"2001-01-01",source:"EXIF"};
 const rows=[[550,50,10,65],[75,6.5,5.2,0.2]].map((v,i)=>({...properties(x,{name:"test",v,basis:"推定",reason:"test",portion:"1"},i,2),"取込完了":"__YES__"}));
 guard(dayAt(Date.parse("2002-01-01T04:59:00+09:00"))==="2001-12-31"&&dayAt(Date.parse("2002-01-01T05:00:00+09:00"))==="2002-01-01","date");
 guard(stats(rows).total[0]===625&&stats([rows[0]]).accepted===0&&stats([...rows,rows[0]]).accepted===0,"sum");
 rows[0]["倍率"]=0.5;guard(stats(rows).total[0]===350,"half");rows[0]["修正Kcal"]=0;guard(stats(rows).total[0]===75,"zero");
 rows[1]["状態"]="除外";guard(stats(rows).accepted===1,"exclude");text("offline checks passed");return
}
throw Error("unknown_action")
})
