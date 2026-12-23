import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';

test('partial photo scan persists valid hashes and retains failed intake for retry',async()=>{
 const source=readFileSync(new URL('../pfc-codex/daily.js',import.meta.url),'utf8');
 const config={root:'mock',first_day:'2001-01-01',page:'a'.repeat(32),log:'log',master:'master',log_db:'logdb',master_db:'masterdb',log_view:'lv',master_view:'mv',views:{log:'lv',master:'mv'},enabled:true};
 // The configured views use keys of data-source IDs.
 config.views={log:'lv',master:'mv'};
 const data=new Map([['mealConfig',config]]);
 const logs=[], writes=[], rows=[];
 const ids=['1'.repeat(64),'2'.repeat(64),'3'.repeat(64)];
 let retry=false,done=[],checkpoint,last='2026-12-22T15:00:00+09:00';
 const all=ids.map((hash,i)=>({hash,id:'id:'+i,file_id:'id:'+i,name:i+'.jpg',path_display:'/2026_meal/'+i+'.jpg',modified_time:'2026-12-23T14:00:00Z',client_modified:'2026-12-23T14:00:00Z'}));
 const json=(value)=>({content:[{text:JSON.stringify(value)}]});
 const tools={
  exec_command:async({cmd,tty})=>{
   if(cmd.includes('diary_sync.py')){writes.push('diary');return {exit_code:0,output:'PFC_RESULT {"2026-12-23":"synced"}'}}
   if(tty)return {session_id:1,output:''};
   let op=cmd.match(/stage\.py'\s+(\w+)/)?.[1], value;
   if(op==='start')value={done,cutover:'2026-12-20T21:55:07+09:00',last,until:'2026-12-24T03:00:00+09:00'};
   else if(op==='result'){value=all.filter(x=>!done.includes(x.hash)).map(x=>x.hash===ids[1]&&!retry?{hash:x.hash,error:'changed'}:{hash:x.hash,preview:'https://www.dropbox.com/preview/2026_meal/'+x.name,day:'2026-12-23',time:'2026-12-23T23:00:00+09:00',source:'client_modified'});}
   else if(op==='checkpoint'){checkpoint=JSON.parse(cmd.split("@'\n")[1].split("\n'@")[0]);done=[...new Set([...done,...checkpoint.hashes])];if(checkpoint.until)last=checkpoint.until;value={ok:true};}
   else if(op==='stop')value={ok:true};
   else throw Error('unexpected local command');
   return {exit_code:0,output:'PFC_RESULT '+JSON.stringify(value)}
  },
  write_stdin:async()=>({exit_code:0,output:'PFC_RESULT {"ok":true}'}),
  mcp__codex_apps__dropbox_list_folder:async()=>({structuredContent:{entries:all,has_more:false}}),
  mcp__codex_apps__dropbox_download_link:async()=>({structuredContent:{entries:all.map(x=>({content_hash:x.hash,download_url:'https://test.dropbox.com/private',path_display:x.path_display}))}}),
  view_image:async()=>({image_url:'unused'}),
  mcp__codex_apps__notion_fetch:async({id})=>{
   const ds=id==='logdb'?'log':'master',v=ds==='log'?'lv':'mv';
   return json({text:'Database is: '+(ds==='log'?'Meal Log':'Meal Master')+'\n/p/'+config.page+'"'+
   '<view url="view://'+v+'">'+JSON.stringify({dataSourceUrl:'collection://'+ds,sorts:[{property:'集計日',direction:'descending'}]})+'</view>'});
  },
  mcp__codex_apps__notion_query_data_sources:async()=>json({results:rows.map(x=>({...x}))}),
  mcp__codex_apps__notion_notion_create_pages:async({pages})=>{
    for(const p of pages)rows.push({...p.properties,url:'https://app.notion.com/p/'+String(rows.length+1).padStart(32,'0')});
    return json({pages})
  },
  mcp__codex_apps__notion_notion_update_page:async({page_id,properties})=>{
    Object.assign(rows.find(x=>x.url.endsWith(page_id)),properties);return json({})
  }
 };
 const run=()=>vm.runInNewContext(source,{tools,load:k=>data.get(k),store:(k,v)=>data.set(k,v),text:x=>logs.push(x),image:()=>{},Date});
 await run()('scan');
 assert.equal(data.get('pfcBatch').photos.length,2);
 assert.equal(data.get('pfcIntakeFailures')[0].reason,'changed');
 const dish={name:'synthetic',v:[100,10,2,10],basis:'推定',reason:'synthetic',portion:'1'};
 await run()('finish',{1:{items:[dish]},2:{items:[dish]}});
 assert.deepEqual(done.sort(),[ids[0],ids[2]]);
 assert.equal(checkpoint.until,null);
 assert.equal(rows.length,2);
 assert.equal(writes.length,1);
 retry=true;
 await run()('scan');
 assert.equal(data.get('pfcBatch').photos.length,1);
 await run()('finish',{1:{items:[dish]}});
 assert.equal(rows.length,3);
 assert.equal(done.length,3);
 assert.equal(last,'2026-12-24T03:00:00+09:00');
 assert.equal(data.get('pfcActive'),false);
});