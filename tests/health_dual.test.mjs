import test from 'node:test';
import assert from 'node:assert/strict';
import {parsePhoneInput,mergeSnapshots,updateSnapshot,readSnapshot,snapshotProperty} from '../workers/src/services/health_dual_pure.ts';
import {handleHealthDualPost} from '../workers/src/handlers/health_dual_post.ts';
const date='2026-12-20', ts='2026-12-21T01:00:00Z';
const input=(device,fields={})=>parsePhoneInput({date,device_id:device,...fields},ts);
test('max, no sum, order independence',()=>{
 const c=input('company',{steps:8583,active_energy:1143713.136,unit_profile:'verified_si_4'});
 const p=input('personal',{steps:6200,active_energy:100,units:{active_energy:'kcal'}});
 assert.deepEqual(mergeSnapshots(c,p,{}).properties,{Steps:{number:8583},'Active Energy Kcal':{number:273.354}});
 assert.equal(mergeSnapshots(null,p,{}).properties.Steps.number,6200);
});
test('unknown units retained only in snapshot, no false conversion',()=>{
 const c=input('company',{hrv:50,walking_running_distance:5723.39});
 assert.equal(c.entries.hrv.value,null);
 assert.deepEqual(mergeSnapshots(c,null,{}).properties,{});
 assert.deepEqual(mergeSnapshots(c,null,{}).pending,['hrv','walking_running_distance'].sort().reverse().sort((a,b)=>Object.keys(c.entries).indexOf(a)-Object.keys(c.entries).indexOf(b)));
});
test('blank no overwrite, genuine zero valid, lower same-device recalculation allowed',()=>{
 const a=input('personal',{steps:9000,protein:22});
 const b=input('personal',{steps:7000,protein:''});
 const c=updateSnapshot(a,b);assert.equal(c.entries.steps.value,7000);assert.equal(c.entries.protein.value,22);
 assert.equal(updateSnapshot(c,input('personal',{steps:0})).entries.steps.value,0);
});
test('latest measured and company priority; existing meal record unchanged',()=>{
 const c=input('company',{weight:80,weight_measured_at:'2026-12-20T05:00:00Z',resting_heart_rate:55,units:{resting_heart_rate:'bpm'},protein:99});
 const p=input('personal',{weight:79,weight_measured_at:'2026-12-20T08:00:00Z',resting_heart_rate:60,units:{resting_heart_rate:'bpm'},protein:75});
 const m=mergeSnapshots(c,p,{Protein:{number:110}});
 assert.equal(m.properties.Weight.number,79);assert.equal(m.properties['Resting Heart Rate'].number,55);assert.equal(m.properties.Protein,undefined);
});
test('snapshot round trip and invalid input rejected',()=>{
 const c=input('company',{steps:8583});assert.deepEqual(readSnapshot(snapshotProperty(c),'company',date),c);
 assert.throws(()=>input('personal',{steps:''}));assert.throws(()=>input('unknown',{steps:1}));assert.throws(()=>parsePhoneInput({date:'2026-02-30',device_id:'company',steps:2}));
});
test('personal alone creates one page, company later updates, legacy values preserved, repeat idempotent',async()=>{
 let rows=[],props={Protein:{number:110},'Sleep Duration Min':{number:234}};
 const env={NOTION_TOKEN:'fake',HEALTH_DB_ID:'test'};
 const io=async(e,path,init)=>{
  if(path.endsWith('/query'))return {results:rows};
  if(path==='/pages'){rows=[{id:'abc'}];props={...props,...JSON.parse(init.body).properties};return {id:'abc'};}
  if(init.method==='GET')return {properties:structuredClone(props)};
  if(init.method==='PATCH'){props={...props,...JSON.parse(init.body).properties};return {id:'abc'};}
  throw new Error('unexpected');
 };
 const send=async(device,values)=>handleHealthDualPost(new Request('https://example.invalid',{method:'POST',body:JSON.stringify({date,device_id:device,...values})}),env,io);
 assert.equal((await send('personal',{steps:6000,protein:20})).status,200);
 assert.equal((await send('company',{steps:8000})).status,200);
 assert.equal((await send('personal',{steps:6000})).status,200);
 assert.equal(rows.length,1);assert.equal(props.Steps.number,8000);assert.equal(props.Protein.number,110);assert.equal(props['Sleep Duration Min'].number,234);
 assert.ok(props['Company Health Snapshot']);assert.ok(props['Personal Health Snapshot']);
});

test('signed dual shortcut display units are not converted a second time; missing collection timestamp falls back',()=>{
 const p=input('personal',{steps:"8583",active_energy:"273.354",resting_energy:"1852.768",walking_running_distance:"5.72339000003412",unit_profile:"verified_display_4",collected_at:"",weight:"",protein:"",fat:"",kcal:""});
 const result=mergeSnapshots(null,p,{Protein:{number:110},Kcal:{number:2180}});
 assert.deepEqual(result.properties,{Steps:{number:8583},"Active Energy Kcal":{number:273.354},"Resting Energy Kcal":{number:1852.768},"Walking Running Distance Km":{number:5.72339}});
 assert.deepEqual(result.pending,[]);
 assert.equal(p.entries.steps.received_at,"2026-12-21T01:00:00.000Z");
 const c=input('company',{steps:8000,active_energy:1200000,resting_energy:7000000,walking_running_distance:6500,unit_profile:"verified_si_4"});
 const merged=mergeSnapshots(c,p,{}).properties;
 assert.equal(merged.Steps.number,8583);
 assert.equal(merged["Active Energy Kcal"].number,286.806883);
 assert.equal(merged["Resting Energy Kcal"].number,1852.768);
 assert.equal(merged["Walking Running Distance Km"].number,6.5);
});
test('display unit profile does not assume unrelated metrics or override explicit units',()=>{
 const p=input('personal',{unit_profile:"verified_display_4",active_energy:4184,units:{active_energy:"J"},hrv:42,exercise_minutes:40});
 assert.equal(p.entries.active_energy.value,1);
 assert.equal(p.entries.hrv.value,null);
 assert.equal(p.entries.exercise_minutes.value,null);
});
