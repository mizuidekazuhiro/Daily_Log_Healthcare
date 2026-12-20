import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';

const src=readFileSync(new URL('../pfc-codex/daily.js',import.meta.url),'utf8');
const cfg={root:'test',page:'parent',log:'log',master:'master',log_db:'a',master_db:'b',
  log_view:'food',master_view:'meals',first_day:'2001-01-01',enabled:false};
const run=(tools={})=>vm.runInNewContext(src,{tools,load:key=>key==='mealConfig'?cfg:null,text:()=>{}});
test('restored runner is disabled; arithmetic and restart rehearsal need no connections', async()=>{
  const f=run();
  await f('test');
  await f('rehearse');
  for(const mode of ['scan','finish','publish'])await assert.rejects(f(mode),/disabled/);
});
test('read-only recovery accepts complete photos across pages and refuses partial data',async()=>{
  const saved=new Set(),hash='a'.repeat(64);
  let partial=true;
  const ok=body=>({content:[{text:JSON.stringify(body)}]});
  const f=run({
    exec_command:async({cmd})=>{
      assert.match(cmd,/stage\.py' (start|stop|checkpoint)$/);
      if(cmd.endsWith('checkpoint')){
        const data=JSON.parse(cmd.split("@'\n")[1].split("\n'@")[0]);
        assert.deepEqual(data,{hashes:[hash]});
        saved.add(data.hashes[0]);
      }
      return {output:'PFC_RESULT {}'};
    },
    mcp__codex_apps__notion_fetch:async({id})=>{
      const log=id===cfg.log_db;
      const title=log?'Meal Log':'Meal Master';
      const view=log?cfg.log_view:cfg.master_view;
      const opts={dataSourceUrl:'collection://'+(log?cfg.log:cfg.master),
        sorts:[{property:'集計日',direction:'descending'}]};
      return ok({text:'Database is: '+title+'\n/p/parent"\n<view url="view://'+view+'">'+JSON.stringify(opts)+'</view>'});
    },
    mcp__codex_apps__notion_query_data_sources:async({data})=>{
      const second=!!data.start_cursor;
      const id='codex-'+hash;
      return ok({results:[{'写真ID':id,'明細ID':id+(second?'-2':'-1'),'取込完了':partial&&second?'__NO__':'__YES__','明細数':2,'date:集計日:start':'2001-01-01'}],
        has_more:!second,next_cursor:second?null:'more'});
    }
  });
  await assert.rejects(f('recover'),/review_partial_photos/);
  assert.equal(saved.size,0);
  partial=false;
  await f('recover');
  await f('recover');
  assert.equal(saved.size,1);
});
