// Schema validation for plan blocks, run on every block before render.
// Mirrors backend/agent/spec.py. Hand-written (no zod) to keep the bundle dependency-free.
const S = "string", N = "number", B = "boolean", A = "array", O = "object";
const opt = (t) => ({ t, opt: true });

const SCHEMAS = {
  plan_header: { date: opt(S), status: S, epoch: N, path: opt(S), path_reason: opt(S), fleet: opt(N), vans_used: N, jobs_total: N, jobs_scheduled: N, message: opt(S), provider: S, running_node: opt(S) },
  route_timeline: { tech: O, state: S, stops: A, end_of_route: opt(S), end_min: opt(N), travel_minutes: opt(N), overtime_minutes: opt(N), cost: opt(O), reason: opt(S), source: opt(S), change: O },
  cost_summary: { labour: N, travel: N, overtime: N, penalties: N, total: N, travel_minutes: N, overtime_minutes: N, late_count: N, routes: N, baseline_total: opt(N), delta: opt(N) },
  unassigned_jobs: { jobs: A, total_jobs: N },
  risk_note: { assumption: S, mitigation: S, evidence: opt(O), source: S },
  revision_diff: { epoch: N, corrections: A, changed_facts: A, notes: A, resume_from: S, reran: A, skipped: A, survived_routes: A, changed_routes: A, removed_routes: A, plan_was_complete: B, in_progress: B },
  clarify_prompt: { round: N, questions: A },
  correction_bar: { enabled: B, suggestions: A },
  error: { message: S },
};
const STOP = { job_id: S, site: S, zone: S, skill: S, priority: S, window: S, arrival: opt(S), departure: opt(S), arrival_min: opt(N), departure_min: opt(N), travel_in: opt(N), late: B, early: B, senior: B, inserted: B, hard_deadline: opt(S) };
const ROUTE_STATES = ["sequenced", "scheduled", "removed"];

function typeOk(v, t) {
  if (t === A) return Array.isArray(v);
  if (t === O) return v !== null && typeof v === "object" && !Array.isArray(v);
  if (t === N) return typeof v === "number" && Number.isFinite(v);
  return typeof v === t;
}

function checkShape(obj, shape, path, errors) {
  if (!typeOk(obj, O)) { errors.push(`${path} is not an object`); return; }
  for (const [k, spec] of Object.entries(shape)) {
    const t = typeof spec === "string" ? spec : spec.t;
    const optional = typeof spec === "object" && spec.opt;
    const v = obj[k];
    if (v === undefined || v === null) { if (!optional) errors.push(`${path}.${k} missing`); continue; }
    if (!typeOk(v, t)) errors.push(`${path}.${k} should be ${t}`);
  }
}

export function validateBlock(block) {
  const errors = [];
  if (!block || typeof block.id !== "string" || typeof block.type !== "string") return { ok: false, known: false, errors: ["block needs id and type"] };
  const shape = SCHEMAS[block.type];
  if (!shape) return { ok: false, known: false, errors: [`unknown block type '${block.type}'`] };
  checkShape(block.data, shape, "data", errors);
  if (block.type === "route_timeline" && errors.length === 0) {
    if (!ROUTE_STATES.includes(block.data.state)) errors.push("data.state invalid");
    block.data.stops.forEach((s, i) => checkShape(s, STOP, `data.stops[${i}]`, errors));
  }
  return { ok: errors.length === 0, known: true, errors };
}
