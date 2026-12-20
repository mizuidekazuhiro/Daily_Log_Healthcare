import {test} from "node:test";
import assert from "node:assert/strict";
import {mealWidget} from "../workers/src/services/meal_widget.ts";

test("authenticated widget returns only verified aggregates, never a partial photo",async t=>{
  const env={PFC_MODE:"LIVE",PFC_CUTOVER_DATE:"2026-01-01",PFC_LOG_SOURCE:"1".repeat(32),PFC_READ_TOKEN:"test".repeat(10)};
  const req=new Request("https://example.org/",{headers:{Authorization:"Bearer "+env.PFC_READ_TOKEN}});
  const clock=Date.parse("2027-01-01T04:59:00+09:00");
  assert.equal((await mealWidget(new Request(req.url),env)).status,401);
  assert.equal((await mealWidget(req,{...env,PFC_MODE:"OFF"})).status,404);
  const report={day:"2026-12-31",count:1,values:{Kcal:625,Protein:56.5,Fat:15.2,Carb:65.2},estimated:null,held:0,last_sync:new Date(clock).toISOString(),private:"hidden"};
  t.mock.method(globalThis,"fetch",async()=>Response.json({has_more:false,results:[{properties:{"日次集計":{rich_text:[{plain_text:JSON.stringify(report)}]}}}]}));
  const r=await (await mealWidget(req,env,clock)).json();
  assert.equal(r.values.Kcal,625);
  assert.equal(r.private,undefined);
  report.count=2;
  assert.equal((await mealWidget(req,env,clock)).status,409);
});
