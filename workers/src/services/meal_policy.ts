export type MealPolicy = {
  PFC_MODE?: string;
  PFC_CUTOVER_DATE?: string;
};

export function validDay(value: unknown): value is string {
  if (typeof value !== "string" || !/^20\d\d-\d\d-\d\d$/.test(value)) return false;
  const date = new Date(value + "T00:00:00Z");
  return Number.isFinite(+date) && date.toISOString().slice(0, 10) === value;
}

// Both supported names designate the JST execution date. The target is derived once.
export function executionDay(input: unknown): string | undefined {
  if (!input || typeof input !== "object" || Array.isArray(input) || "target_date" in input) {
    throw new Error("invalid_request");
  }
  const { date, execution_date } = input as Record<string, unknown>;
  if (date !== undefined && !validDay(date)) throw new Error("invalid_execution_date");
  if (execution_date !== undefined && !validDay(execution_date)) throw new Error("invalid_execution_date");
  if (date && execution_date && date !== execution_date) throw new Error("conflicting_dates");
  return date ?? execution_date;
}

export function mealWindow(execution: string) {
  if (!validDay(execution)) throw new Error("invalid_execution_date");
  const windowEndJst = new Date(execution + "T05:00:00+09:00");
  const windowStartJst = new Date(+windowEndJst - 86_400_000);
  const targetDate = new Date(Date.parse(execution) - 86_400_000).toISOString().slice(0, 10);
  return { targetDate, windowStartJst, windowEndJst };
}

export function validPolicy(env: MealPolicy) {
  const mode = env.PFC_MODE ?? "OFF";
  return mode === "OFF" || mode === "SHADOW" || (mode === "LIVE" && validDay(env.PFC_CUTOVER_DATE));
}
