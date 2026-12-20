(async (launch, decisions, finish) => {
  // launch is the locally pinned PowerShell command, never from a photo or Notion.
  const batch = load("pfcBatch");
  let sid, output = "", error = false, ready = false;
  const consume = (r) => { sid = r.session_id; output += r.output || ""; };
  try {
    if (batch?.photos?.length && load("pfcActive")) {
      const data = {batch, masters:load("pfcCompareMasters")||[], decisions:{}};
      for (let i = 1; i <= batch.photos.length; i++) {
        const d=decisions[i] || {};
        const {photo, masks, api_safe, category, skip}=d;
        data.decisions[i]={photo,masks,api_safe,category,skip,
          items:(d.items||[]).map(({name,state,basis,mult,v,master}) =>
            ({name,state,basis,mult,v,master:Boolean(master)}))};
      }
      const payload=JSON.stringify(data).replace(/[^\x20-\x7e]/g,c=>"\\u"+c.charCodeAt(0).toString(16).padStart(4,"0"));
      if (payload.length > 200000) throw Error("size");
      consume(await tools.exec_command({cmd:launch,tty:true,yield_time_ms:200,max_output_tokens:200}));
      for(let n=0;sid && !output.includes("PRIVATE_INPUT:") && n<3;n++)
        consume(await tools.write_stdin({session_id:sid,chars:"",yield_time_ms:1000,max_output_tokens:200}));
      if(!sid || !output.includes("PRIVATE_INPUT:")){
        if(sid) await tools.write_stdin({session_id:sid,chars:"{}\r",yield_time_ms:1000});
        throw Error("unavailable");
      }
      consume(await tools.write_stdin({session_id:sid,chars:payload+"\r",yield_time_ms:2000,max_output_tokens:300}));
      for(let n=0;sid && !output.includes("PFC_READY") && n<3;n++)
        consume(await tools.write_stdin({session_id:sid,chars:"",yield_time_ms:1000,max_output_tokens:300}));
      ready=output.includes("PFC_READY");
      if(!ready) throw Error("prepare");
    }
  } catch {error=true;}
  finally {
    // Always release the production writer, even if the comparison is unavailable.
    await finish();
  }
  if(!batch?.photos?.length) return {calls:0,scored:0};
  if(error||!ready) return {error:"comparison_preparation"};
  while(sid)consume(await tools.write_stdin({session_id:sid,chars:"",yield_time_ms:20000,max_output_tokens:1000}));
  const clean=output.replace(/\x1b\[[0-9;?]*[a-zA-Z]/g,"").replace(/[\r\n]/g,"");
  const found=clean.match(/PFC_RESULT (\{.*\})/);
  if(!found) return {error:clean.match(/PFC_ERROR ([a-z_]+)/)?.[1]||"comparison_failed"};
  return JSON.parse(found[1]);
})
