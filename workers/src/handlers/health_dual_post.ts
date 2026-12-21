import type { Env } from "../types";
import { notionFetch } from "../services/notion_client.ts";
import { jsonResponse } from "../utils/http.ts";
import { parsePhoneInput, readSnapshot, updateSnapshot, snapshotProperty, mergeSnapshots, SNAPSHOT_PROPS } from "../services/health_dual_pure.ts";
// Existing legacy route and all existing Notion fields remain untouched.
type IO = (env:Env,path:string,init:RequestInit)=>Promise<any>;
const body=(method:string,data:unknown):RequestInit=>({method,body:JSON.stringify(data)});
export async function handleHealthDualPost(request:Request,env:Env,io:IO=notionFetch):Promise<Response>{
  let input:ReturnType<typeof parsePhoneInput>;
  try{input=parsePhoneInput(await request.json());}catch{ return jsonResponse(422,{ok:false,error:"invalid_health_input"});}
  const db=env.HEALTH_DB_ID??env.DAILY_LOG_DB_ID;if(!db)return jsonResponse(503,{ok:false,error:"health_db_not_configured"});
  const dateProp=env.HEALTH_DATE_PROP??"Date", titleProp=env.HEALTH_TITLE_PROP??"Name";
  const query=async()=> (await io(env,`/databases/${db}/query`,body("POST",{filter:{property:dateProp,date:{equals:input.date}},page_size:2}))).results??[];
  try{
    let rows=await query();
    if(rows.length>1)return jsonResponse(409,{ok:false,error:"duplicate_date_rows"});
    if(!rows.length){
      // Either phone can operate alone. Recheck immediately before create to narrow races.
      rows=await query();
      if(rows.length>1)return jsonResponse(409,{ok:false,error:"duplicate_date_rows"});
      if(!rows.length){
      await io(env,"/pages",body("POST",{parent:{database_id:db},properties:{[titleProp]:{title:[{text:{content:`Daily Log | ${input.date}`}}]},[dateProp]:{date:{start:input.date}}}}));
      rows=await query();
      }
      if(rows.length!==1)return jsonResponse(409,{ok:false,error:"daily_page_conflict",retry:true});
    }
    const id=rows[0].id;const load=async()=>await io(env,`/pages/${id}`,{method:"GET"});
    const before=(await load()).properties??{};
    const prop=SNAPSHOT_PROPS[input.device];
    const prior=readSnapshot(before[prop],input.device,input.date);
    const updated=updateSnapshot(prior,input);
    // PATCH only own device snapshot; never overwrite other device or legacy data.
    await io(env,`/pages/${id}`,body("PATCH",{properties:{[prop]:snapshotProperty(updated)}}));
    // Refresh and reconcile concurrent sends, bounded, idempotent. No aggregate writes if snapshots conflict continuously.
    for(let attempt=0;attempt<3;attempt++){
      const current=(await load()).properties??{};
      const c=readSnapshot(current[SNAPSHOT_PROPS.company],"company",input.date);
      const p=readSnapshot(current[SNAPSHOT_PROPS.personal],"personal",input.date);
      const signature=JSON.stringify([c,p]);
      const merged=mergeSnapshots(c,p,current);
      if(Object.keys(merged.properties).length)await io(env,`/pages/${id}`,body("PATCH",{properties:merged.properties}));
      const after=(await load()).properties??{};
      if(signature===JSON.stringify([readSnapshot(after[SNAPSHOT_PROPS.company],"company",input.date),readSnapshot(after[SNAPSHOT_PROPS.personal],"personal",input.date)])){
        return jsonResponse(200,{ok:true,date:input.date,device:input.device,updated_fields:Object.keys(merged.properties),pending_unit_fields:merged.pending});
      }
    }
    return jsonResponse(409,{ok:false,error:"concurrent_update_retry",retry:true});
  }catch(err){console.error("HEALTH_DUAL_UPSERT_FAILED",{date:input.date,error:err instanceof Error?err.name:"unknown"});return jsonResponse(502,{ok:false,error:"health_dual_upsert_failed",retry:true});}
}
