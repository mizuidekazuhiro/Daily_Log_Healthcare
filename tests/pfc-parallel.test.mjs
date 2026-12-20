import {readFileSync} from "node:fs";
import {test} from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";

const source=readFileSync(new URL("../pfc-codex/parallel.js",import.meta.url),"utf8");
function loadBridge(tools,photos=[{}]){
  return vm.runInNewContext(source,{tools,load:k=>({pfcBatch:{photos},pfcActive:true})[k]});
}
test("no photo or failed preparation never prevents the normal writer",async()=>{
  let count=0, calls=0;
  for(const photos of [[],[{}]]){
    const f=loadBridge({exec_command(){calls++;throw Error("no api")}},photos);
    const result=await f("mock",{},async()=>{count++});
    assert.ok(result.calls===0 || result.error==="comparison_preparation");
  }
  assert.equal(count,2);assert.equal(calls,1);
});
test("prepare before finish, score after finish, never forward private notes",async()=>{
  let writes=0;
  const f=loadBridge({
    exec_command:async()=>({session_id:1,output:"COMPARE_PRIVATE_INPUT:"}),
    write_stdin:async({chars})=>{
      if(chars){
        assert.equal(writes,0);
        assert.ok(!chars.includes("private"));
        return {session_id:1,output:"PFC_READY"};
      }
      assert.equal(writes,1);
      return {output:'PFC_RESULT {"scored":1,"calls":1}'};
    }
  });
  const result=await f("mock",{1:{photo:true,masks:[],api_safe:true,items:[{name:"meal",reason:"private",master:"private"}]}},async()=>{writes++});
  assert.equal(result.scored,1);assert.equal(writes,1);
});
test("a writer failure propagates and is not retried",async()=>{
  let writes=0;
  await assert.rejects(loadBridge({},[])("mock",{},async()=>{writes++;throw Error("write");}),/write/);
  assert.equal(writes,1);
});
