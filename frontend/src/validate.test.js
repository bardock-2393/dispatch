import { test } from "node:test";
import assert from "node:assert";
import { validateBlock } from "./validate.js";

test("valid cost block passes", () => {
  const b = { id: "cost", type: "cost_summary", data: { labour: 1, travel: 2, overtime: 0, penalties: 0, total: 3, travel_minutes: 5, overtime_minutes: 0, late_count: 0, routes: 1 } };
  assert.equal(validateBlock(b).ok, true);
});
test("unknown type is flagged as unknown, not crashed", () => {
  const r = validateBlock({ id: "x", type: "weather_widget", data: {} });
  assert.equal(r.ok, false); assert.equal(r.known, false);
});
test("money as string is rejected", () => {
  const b = { id: "cost", type: "cost_summary", data: { labour: "1000", travel: 2, overtime: 0, penalties: 0, total: 3, travel_minutes: 5, overtime_minutes: 0, late_count: 0, routes: 1 } };
  assert.equal(validateBlock(b).ok, false);
});
test("route stop missing job_id is rejected", () => {
  const b = { id: "route:T1", type: "route_timeline", data: { tech: {}, state: "scheduled", stops: [{ site: "x" }], change: {} } };
  assert.equal(validateBlock(b).ok, false);
});
