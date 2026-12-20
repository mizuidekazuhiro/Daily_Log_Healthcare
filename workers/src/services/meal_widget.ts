type Settings = {
  NOTION_TOKEN: string;
  HEALTH_API_KEY: string;
  PFC_MODE?: string;
  PFC_READ_TOKEN?: string;
  PFC_LOG_SOURCE?: string;
  PFC_CUTOVER_DATE?: string;
};

const keys = ["Kcal","Protein","Fat","Carb"];

// The widget only sees verified daily snapshots. Never expose pages or photo references.
export async function mealWidget(req: Request, env: Settings, time = Date.now()) {
  const send = (status: number, body: unknown = {}) => Response.json(body, {
    status, headers: {"Cache-Control":"private, no-store"},
  });
  if (env.PFC_MODE !== "LIVE") return send(404);
  if (req.method !== "GET") return send(405);
  const token = env.PFC_READ_TOKEN;
  if (!token || token.length < 32 || [env.HEALTH_API_KEY,env.NOTION_TOKEN].includes(token) ||
      req.headers.get("Authorization") !== "Bearer " + token) return send(401);
  const source = env.PFC_LOG_SOURCE?.replaceAll("-","");
  const day = new Date(time + 4 * 3600000).toISOString().slice(0,10);
  if (!source || !/^[a-f0-9]{32}$/i.test(source) || !env.PFC_CUTOVER_DATE || day < env.PFC_CUTOVER_DATE) return send(503);
  try {
    const response = await fetch("https://api.notion.com/v1/data_sources/" + source + "/query", {
      method:"POST", redirect:"error",
      headers:{"Authorization":"Bearer " + env.NOTION_TOKEN,"Content-Type":"application/json","Notion-Version":"2025-09-03"},
      body:JSON.stringify({filter:{property:"集計日",date:{equals:day}},page_size:100}),
    });
    if (!response.ok) return send(503);
    const page = await response.json() as any;
    if (page.has_more !== false || !Array.isArray(page.results)) return send(503);
    const empty = {day,values:null,estimated:null,held:0,last_sync:null};
    if (!page.results.length) return send(200,empty);
    const rows = page.results.map((r:any) => r.properties);
    const stamps = rows.map((r:any) => r["日次集計"].rich_text.map((t:any)=>t.plain_text).join(""));
    if (!stamps[0] || new Set(stamps).size !== 1) return send(409,{pending:true});
    const report = JSON.parse(stamps[0]);
    const totals = (v:any) => {
      if (v===null) return null;
      if (!keys.every(k=>Number.isFinite(v[k]) && v[k]>=0)) throw Error();
      return Object.fromEntries(keys.map(k=>[k,v[k]]));
    };
    if (report.day!==day || !Number.isInteger(report.held) || report.held<0 ||
        report.count!==rows.length || !Number.isFinite(Date.parse(report.last_sync))) return send(409);
    return send(200,{day,values:totals(report.values),estimated:totals(report.estimated),
      held:report.held,last_sync:new Date(report.last_sync).toISOString()});
  } catch { return send(503); }
}
