import { mealWidget } from "./services/meal_widget";
import type { Env } from "./types";
import { handleSupplementsGet } from "./handlers/supplements_get";
import { handleSupplementIntakesPost } from "./handlers/supplement_intakes_post";
import { requireBearerAuth } from "./utils/auth";
import { jsonResponse } from "./utils/http";
import { handleLegacyRoute } from "./legacy";
import { handleAppUsageSessionPost } from "./handlers/app_usage_session_post";
import { handleAppUsageAggregatePost } from "./handlers/app_usage_aggregate_post";
import { handleVoiceDiaryNotePost } from "./handlers/voice_diary_note_post";

export const routeRequest = async (request: Request, env: Env): Promise<Response> => {
  const { pathname } = new URL(request.url);
  if (pathname === "/api/meal-pfc/today") return mealWidget(request, env);

  if (pathname === "/api/supplements") {
    if (request.method !== "GET") return jsonResponse(405, { ok: false, error: "Method Not Allowed" });
    if (!requireBearerAuth(request, env)) return jsonResponse(401, { ok: false, error: "Unauthorized" });
    return handleSupplementsGet(request, env);
  }

  if (pathname === "/api/supplement_intakes") {
    if (request.method !== "POST") return jsonResponse(405, { ok: false, error: "Method Not Allowed" });
    if (!requireBearerAuth(request, env)) return jsonResponse(401, { ok: false, error: "Unauthorized" });
    return handleSupplementIntakesPost(request, env);
  }


  if (pathname === "/api/app-usage/session") {
    if (request.method !== "POST") return jsonResponse(405, { ok: false, error: "Method Not Allowed" });
    if (!requireBearerAuth(request, env)) return jsonResponse(401, { ok: false, error: "Unauthorized" });
    return handleAppUsageSessionPost(request, env);
  }
  if (pathname === "/api/app-usage/aggregate") {
    if (request.method !== "POST") return jsonResponse(405, { ok: false, error: "Method Not Allowed" });
    if (!requireBearerAuth(request, env)) return jsonResponse(401, { ok: false, error: "Unauthorized" });
    return handleAppUsageAggregatePost(request, env);
  }

  if (pathname === "/api/voice-diary/note") {
    if (request.method !== "POST") return jsonResponse(405, { ok: false, error: "Method Not Allowed" });
    if (!requireBearerAuth(request, env)) return jsonResponse(401, { ok: false, error: "Unauthorized" });
    return handleVoiceDiaryNotePost(request, env);
  }

  const legacy = await handleLegacyRoute(request, env as any);
  if (legacy) {
    return legacy;
  }

  return jsonResponse(404, { ok: false, error: "Not Found" });
};
