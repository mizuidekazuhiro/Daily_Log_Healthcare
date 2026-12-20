// Store the HTTPS origin and dedicated read token in Scriptable Keychain first.
const widget = new ListWidget()
const line = text => widget.addText(text)
try {
  const host = Keychain.get("mealOrigin")
  if (!/^https:\/\/[a-z0-9.-]+$/.test(host)) throw Error()
  const req = new Request(host + "/api/meal-pfc/today")
  req.headers = {Authorization: "Bearer " + Keychain.get("mealRead")}
  req.onRedirect = () => null
  const s = await req.loadJSON()
  if (req.response.statusCode !== 200) throw Error()
  line(s.day + "  食事")
  const v = s.values
  line(v ? v.Kcal + " kcal" : "記録なし")
  if (v) line("P " + v.Protein + "  F " + v.Fat + "  C " + v.Carb + " g")
  line("うち暫定 " + (s.estimated?.Kcal ?? 0) + " kcal ／ 保留 " + s.held)
  line("同期 " + (s.last_sync ? new Date(s.last_sync).toLocaleString() : "未同期"))
} catch { line("食事集計は確認中") }
Script.setWidget(widget)
Script.complete()
