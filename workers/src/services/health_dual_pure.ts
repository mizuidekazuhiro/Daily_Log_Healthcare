/** Two phones, one daily record: simple max/priority policy, no raw time-series history. */
export type Phone = "company" | "personal";
type MetricRule = { property: string; rule: "max" | "latest" | "company" | "nutrition"; unit: string };
export const METRICS: Record<string, MetricRule> = {
  weight: {property:"Weight",rule:"latest",unit:"kg"},
  protein: {property:"Protein",rule:"nutrition",unit:"g"},
  fat: {property:"Fat",rule:"nutrition",unit:"g"},
  carb: {property:"Carb",rule:"nutrition",unit:"g"},
  kcal: {property:"Kcal",rule:"nutrition",unit:"kcal"},
  steps: {property:"Steps",rule:"max",unit:"count"},
  active_energy: {property:"Active Energy Kcal",rule:"max",unit:"kcal"},
  resting_energy: {property:"Resting Energy Kcal",rule:"max",unit:"kcal"},
  resting_heart_rate: {property:"Resting Heart Rate",rule:"company",unit:"bpm"},
  respiratory_rate: {property:"Respiratory Rate",rule:"company",unit:"breaths/min"},
  body_fat_percentage: {property:"Body Fat Percent",rule:"latest",unit:"percent"},
  blood_pressure_systolic: {property:"Systolic Blood Pressure",rule:"latest",unit:"mmHg"},
  blood_pressure_diastolic: {property:"Diastolic Blood Pressure",rule:"latest",unit:"mmHg"},
  vo2_max: {property:"VO2 Max",rule:"company",unit:"ml/kg/min"},
  oxygen_saturation: {property:"Blood Oxygen Percent",rule:"company",unit:"percent"},
  wrist_temperature: {property:"Wrist Temperature C",rule:"company",unit:"C"},
  exercise_minutes: {property:"Exercise Minutes",rule:"max",unit:"min"},
  time_in_daylight: {property:"Daylight Minutes",rule:"max",unit:"min"},
  lean_body_mass: {property:"Lean Body Mass Kg",rule:"latest",unit:"kg"},
  hrv: {property:"Daily HRV Ms",rule:"company",unit:"ms"},
  walking_running_distance: {property:"Walking Running Distance Km",rule:"max",unit:"km"},
};
export const SNAPSHOT_PROPS: Record<Phone,string>={company:"Company Health Snapshot",personal:"Personal Health Snapshot"};
export type Entry = {raw:number; unit:string|null; value:number|null; at:string|null; received_at:string};
export type Snapshot = {device:Phone; date:string; entries:Record<string,Entry>};
type Obj=Record<string,unknown>;
const obj=(v:unknown):Obj=>v&&typeof v==="object"&&!Array.isArray(v)?v as Obj:{};
export function unwrap(v:unknown):unknown {
  for(let i=0;i<6;i++){const o=obj(v);if(!Object.prototype.hasOwnProperty.call(o,""))break;v=o[""];}return v;
}
const asString=(v:unknown):string=>typeof unwrap(v)==="string"?String(unwrap(v)).trim():"";
const number=(v:unknown):number|null=>{
  v=unwrap(v);if(v===null||v===undefined||typeof v==="boolean"||typeof v==="object"||(typeof v==="string"&&!v.trim()))return null;
  if(typeof v!=="number"&&typeof v!=="string")return null;
  const n=Number(v);return Number.isFinite(n)?n:null;
};
const iso=(v:unknown):string|null=>{ const s=asString(v);return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(s)&&Number.isFinite(Date.parse(s))?new Date(s).toISOString():null;};
const validDate=(s:string):boolean=>/^\d{4}-\d{2}-\d{2}$/.test(s)&&Number.isFinite(Date.parse(s+"T00:00:00Z"))&&new Date(s+"T00:00:00Z").toISOString().slice(0,10)===s;
export function canonicalValue(key:string,n:number,unit:string|null):number|null {
  const spec=METRICS[key]; if(!spec||!unit)return null;
  let v:number|null=null;
  if(unit===spec.unit)v=n;
  else if(spec.unit==="kcal"&&unit==="J")v=n/4184;
  else if(spec.unit==="km"&&unit==="m")v=n/1000;
  else if(spec.unit==="percent"&&unit==="fraction")v=n*100;
  else if(spec.unit==="min"&&unit==="s")v=n/60;
  else if(spec.unit==="ms"&&unit==="s")v=n*1000;
  else if(spec.unit==="kg"&&unit==="g")v=n/1000;
  if(v===null||!Number.isFinite(v)||(key!=="wrist_temperature"&&v<0))return null;
  if(spec.unit==="percent"&&v>100)return null;
  return Math.round(v*1e6)/1e6;
}
export function parsePhoneInput(raw:unknown, now=new Date().toISOString()):Snapshot {
  const p=obj(unwrap(raw));const date=asString(p.date);const device=asString(p.device_id);
  if(!validDate(date))throw new Error("invalid date");
  if(device!=="company"&&device!=="personal")throw new Error("invalid device_id");
  const units=obj(unwrap(p.units));const times=obj(unwrap(p.measured_at));
  const profile=asString(p.unit_profile);
  const entries:Record<string,Entry>={};
  const receipt=iso(now);if(!receipt)throw new Error("invalid receipt");
  const collected=iso(p.collected_at)??receipt;
  for(const key of Object.keys(METRICS)){
    const n=number(p[key]);if(n===null)continue;
    let unit=asString(units[key])||asString(p[key+"_unit"])||null;
    // Legacy nutrition/weight actions use the established legacy contract. Explicit overrides permitted.
    if(!unit&&["weight","protein","fat","carb","kcal","steps"].includes(key))unit=METRICS[key].unit;
    if(!unit&&profile==="verified_si_4"&&["active_energy","resting_energy"].includes(key))unit="J";
    if(!unit&&profile==="verified_si_4"&&key==="walking_running_distance")unit="m";
    // Confirmed on the signed dual-phone shortcut: statistics output is kcal/km.
    if(!unit&&profile==="verified_display_4"&&["active_energy","resting_energy","walking_running_distance"].includes(key))unit=METRICS[key].unit;
    entries[key]={raw:n,unit,value:canonicalValue(key,n,unit),at:iso(times[key]??p[key+"_measured_at"]),received_at:collected};
  }
  if(!Object.keys(entries).length)throw new Error("no measurements");
  return {date,device,entries};
}
export function updateSnapshot(prev:Snapshot|null,next:Snapshot):Snapshot {
  if(!prev||prev.date!==next.date||prev.device!==next.device)return next;
  const entries={...prev.entries};
  for(const [k,v] of Object.entries(next.entries)){
    const old=entries[k];
    if(old&&Date.parse(old.received_at)>Date.parse(v.received_at))continue;
    // Missing readings never delete previous observations; a delayed older measurement cannot replace a newer one.
    if(old&&METRICS[k].rule==="latest"&&old.at&&(!v.at||Date.parse(old.at)>Date.parse(v.at)))continue;
    if(old&&old.value!==null&&v.value===null)continue;
    entries[k]=v;
  }
  return {...next,entries};
}
export function readSnapshot(prop:unknown,device:Phone,date:string):Snapshot|null{
  const parts=obj(prop).rich_text;if(!Array.isArray(parts)||!parts.length)return null;
  const text=parts.map(p=>{const s=obj(p);return typeof s.plain_text==="string"?s.plain_text:asString(obj(s.text).content)}).join("");
  if(!text)return null;
  const candidate=obj(JSON.parse(text));if(candidate.device!==device||candidate.date!==date)throw new Error("snapshot identity mismatch");
  const entries:Record<string,Entry>={};for(const[k,e]of Object.entries(obj(candidate.entries))){
    if(!METRICS[k])continue;const x=obj(e);const n=number(x.raw),received=iso(x.received_at);
    if(n===null||!received)throw new Error("invalid snapshot entry");
    const unit=asString(x.unit)||null;entries[k]={raw:n,unit,value:canonicalValue(k,n,unit),at:iso(x.at),received_at:received};
  }return{device,date,entries};
}
export const snapshotProperty=(s:Snapshot)=>{
  const chars=JSON.stringify(s);const parts=chars.match(/[\s\S]{1,1800}/g)??[];
  return {rich_text:parts.map(content=>({type:"text",text:{content}}))};
};
const ts=(e:Entry)=>Date.parse(e.at??e.received_at);
export function mergeSnapshots(company:Snapshot|null,personal:Snapshot|null,existing:Obj):{properties:Obj; pending:string[]}{
  const properties:Obj={};const pending:string[]=[];
  for(const [k,s] of Object.entries(METRICS)){
    const ce=company?.entries[k],pe=personal?.entries[k];
    const c=ce?.value!==null&&ce?.value!==undefined?ce:undefined;
    const p=pe?.value!==null&&pe?.value!==undefined?pe:undefined;
    if((ce&&!c)||(pe&&!p))pending.push(k);
    if(!c&&!p)continue;
    const old=obj(existing[s.property]).number;
    // The meal pipeline remains authoritative. Legacy weight is retained until a real measurement timestamp is available.
    if(s.rule==="nutrition"&&typeof old==="number")continue;
    if(k==="weight"&&typeof old==="number"&&!c?.at&&!p?.at)continue;
    let chosen=c??p!;
    if(c&&p){
      if(s.rule==="max")chosen=c.value!>=p.value!?c:p;
      else if(s.rule==="latest") {
        if(c.at&&!p.at)chosen=c;else if(p.at&&!c.at)chosen=p;else chosen=ts(c)>=ts(p)?c:p;
      }else if(s.rule==="nutrition")chosen=p;
    }
    if(old!==chosen.value)properties[s.property]={number:chosen.value};
  }
  return {properties,pending};
}
