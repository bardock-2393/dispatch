import { useEffect, useState } from "react";

const inr = (n) => (n === null || n === undefined ? "—" : "₹" + n.toLocaleString("en-IN"));
const DAY_START = 8 * 60, DAY_END = 20 * 60, SPAN = DAY_END - DAY_START;
const pct = (m) => `${Math.max(0, Math.min(100, ((m - DAY_START) / SPAN) * 100))}%`;
const hm = (m) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

const CHANGE = {
  unchanged: { label: "held", cls: "held", title: "Survived the correction untouched" },
  times_shifted: { label: "times shifted", cls: "shifted", title: "Same jobs, same order; arrival times moved" },
  changed: { label: "changed", cls: "changed" },
  new: { label: "new", cls: "new" },
  removed: { label: "removed", cls: "removed" },
  restored: { label: "restored", cls: "restored" },
};

function ChangeBadge({ change }) {
  if (!change || !change.status) return null;
  const c = CHANGE[change.status];
  return <span className={`badge ${c.cls}`} title={c.title || change.detail}>{c.label}</span>;
}

export function PlanHeader({ d }) {
  const st = { complete: "Plan complete", revising: "Applying correction…", planning: "Building schedule…", intake: "Reading request…", clarifying: "Waiting for your answer", blocked: "Blocked: needs input" }[d.status] || d.status;
  return (
    <div className="card header">
      <div className="hrow">
        <h2>{d.date ? `Schedule for ${d.date}` : "New schedule"}</h2>
        <span className={`status s-${d.status}`}>{st}{d.running_node ? ` · ${d.running_node}` : ""}</span>
      </div>
      <div className="meta">
        <span>{d.jobs_scheduled}/{d.jobs_total} jobs scheduled</span>
        <span>{d.vans_used} of {d.fleet ?? "?"} vans in use</span>
        {d.path && <span title={d.path_reason}>path: <b>{d.path}</b></span>}
        {d.epoch > 0 && <span>revision {d.epoch}</span>}
        <span className="provider" title="offline = deterministic stand-in for the model; numbers are always computed, never generated">model: {d.provider}</span>
      </div>
      {d.message && <div className="warn">{d.message}</div>}
    </div>
  );
}

export function RouteTimeline({ d }) {
  const removed = d.state === "removed";
  const ticks = [];
  for (let m = DAY_START; m <= DAY_END; m += 120) ticks.push(m);
  return (
    <div className={`card route ${removed ? "is-removed" : ""} ch-${d.change?.status || "none"}`}>
      <div className="rhead">
        <div>
          <b>{d.tech.name}</b> <span className="muted">{d.tech.level} · home {d.tech.home_zone} · {d.tech.shift_start}–{d.tech.shift_end}</span>
        </div>
        <div className="rright">
          <ChangeBadge change={d.change} />
          {d.cost && <span className="money">{inr(d.cost.total)}</span>}
          {d.state === "sequenced" && <span className="muted pulse">timing…</span>}
        </div>
      </div>
      <div className="track">
        <div className="shift" style={{ left: pct(toMin(d.tech.shift_start)), width: `calc(${pct(toMin(d.tech.shift_end))} - ${pct(toMin(d.tech.shift_start))})` }} />
        {ticks.map((m) => <div key={m} className="tick" style={{ left: pct(m) }}><span>{hm(m)}</span></div>)}
        {d.stops.map((s, i) =>
          s.arrival_min != null ? (
            <div key={s.job_id} className={`stop p-${s.priority} ${s.late ? "late" : ""} ${s.inserted ? "inserted" : ""}`}
                 style={{ left: pct(s.arrival_min), width: `calc(${pct(s.departure_min)} - ${pct(s.arrival_min)})` }}
                 title={`${s.job_id} ${s.site}\n${s.skill} · window ${s.window}\narrives ${s.arrival}, leaves ${s.departure} (travel in ${s.travel_in} min)${s.late ? "\nLATE: penalty applies" : ""}${s.hard_deadline ? `\nhard deadline ${s.hard_deadline}` : ""}`}>
              {s.job_id}
            </div>
          ) : null
        )}
        {d.end_min != null && <div className="endmark" style={{ left: pct(d.end_min) }} title={`back home ${d.end_of_route}`} />}
      </div>
      <ol className="stops">
        {d.stops.map((s) => (
          <li key={s.job_id} className={s.inserted ? "inserted" : ""}>
            <span className="jid">{s.job_id}</span>
            <span className="t">{s.arrival ?? "··:··"}</span>
            <span className="site">{s.site}</span>
            <span className="tags">
              {s.priority !== "normal" && <span className={`tag p-${s.priority}`}>{s.priority}</span>}
              {s.senior && <span className="tag">senior</span>}
              {s.hard_deadline && <span className="tag dl">by {s.hard_deadline}</span>}
              {s.late && <span className="tag late">late</span>}
              {s.early && <span className="tag" title="Arrives before the window opens; the formula has no waiting">early</span>}
              {s.inserted && <span className="tag ins">moved here</span>}
            </span>
          </li>
        ))}
      </ol>
      {d.change?.moved_out?.length > 0 && !removed && <div className="muted small">moved out: {d.change.moved_out.join(", ")}</div>}
      <div className="rfoot muted small">
        {d.cost && <span>labour {inr(d.cost.labour)} · travel {inr(d.cost.travel)} ({d.travel_minutes} min) · overtime {inr(d.cost.overtime)}{d.overtime_minutes ? ` (${d.overtime_minutes} min)` : ""} · penalties {inr(d.cost.penalties)} · home {d.end_of_route}</span>}
        {d.reason && <div className="reason">“{d.reason}” <span className="src">{d.source}</span></div>}
      </div>
    </div>
  );
}
const toMin = (s) => { const [h, m] = s.split(":").map(Number); return h * 60 + m; };

export function CostSummary({ d }) {
  return (
    <div className="card cost">
      <h3>Cost</h3>
      <div className="big">{inr(d.total)}
        {d.delta != null && d.delta !== 0 && <span className={`delta ${d.delta > 0 ? "up" : "down"}`}>{d.delta > 0 ? "+" : "−"}{inr(Math.abs(d.delta))} vs before</span>}
      </div>
      <table><tbody>
        <tr><td>Labour</td><td>{inr(d.labour)}</td></tr>
        <tr><td>Travel ({d.travel_minutes} min)</td><td>{inr(d.travel)}</td></tr>
        <tr><td>Overtime ({d.overtime_minutes} min)</td><td>{inr(d.overtime)}</td></tr>
        <tr><td>Late penalties ({d.late_count})</td><td>{inr(d.penalties)}</td></tr>
      </tbody></table>
      <div className="muted small">Every figure computed by compute_schedule (MCP). No number on this page comes from a model.</div>
    </div>
  );
}

export function UnassignedJobs({ d }) {
  if (d.jobs.length === 0)
    return <div className="card unassigned ok"><h3>Unassigned jobs</h3><div>✓ All {d.total_jobs} jobs have a technician. Nothing was dropped.</div></div>;
  return (
    <div className="card unassigned bad">
      <h3>{d.jobs.length} job{d.jobs.length > 1 ? "s" : ""} cannot be served</h3>
      <ul>{d.jobs.map((j) => <li key={j.job_id}><b>{j.job_id}</b> {j.site} <span className="tag">{j.skill}</span><div className="small">{j.reason}</div></li>)}</ul>
    </div>
  );
}

export function RiskNote({ d }) {
  return (
    <div className="card risk">
      <h3>Most fragile assumption</h3>
      <p>{d.assumption}</p>
      {d.evidence && <p className="small muted">Evidence (computed): {d.evidence.tech}, {d.evidence.job_id}: {d.evidence.detail} — {d.evidence.slack_min} min slack</p>}
      <p><b>Mitigation:</b> {d.mitigation}</p>
      <div className="src small">{d.source}</div>
    </div>
  );
}

export function RevisionDiff({ d }) {
  return (
    <div className={`card diff ${d.in_progress ? "live" : ""}`}>
      <h3>Correction {d.epoch}{d.in_progress ? " · applying…" : ""}{!d.plan_was_complete ? " · arrived mid-stream" : " · after plan was complete"}</h3>
      {d.corrections.map((c, i) => <div key={i} className="ctext">“{c.text}” <span className="muted small">→ {c.patches.map((p) => p.desc).join("; ")}</span></div>)}
      <div className="grid3">
        <div><div className="lbl held">Held</div>{d.survived_routes.length ? d.survived_routes.join(", ") : <span className="muted">none</span>}</div>
        <div><div className="lbl changed">Changed / new</div>{d.changed_routes.length ? d.changed_routes.join(", ") : <span className="muted">none</span>}</div>
        <div><div className="lbl removed">Removed</div>{d.removed_routes.length ? d.removed_routes.join(", ") : <span className="muted">none</span>}</div>
      </div>
      <div className="small">Resumed at <b>{d.resume_from}</b>. Re-ran: {d.reran.map((r) => `${r.node}${r.items.length ? ` (${r.items.length})` : ""}`).join(" → ") || "nothing"}. Skipped: {d.skipped.join(", ") || "none"}.</div>
      {d.notes.map((n, i) => <div key={i} className="note small">{n}</div>)}
    </div>
  );
}

export function ClarifyPrompt({ d, onAnswer }) {
  const [text, setText] = useState("");
  return (
    <div className="card clarify">
      <h3>I need one thing before planning (question {d.round})</h3>
      <ul>{d.questions.map((q, i) => <li key={i}>{q.question}</li>)}</ul>
      <form onSubmit={(e) => { e.preventDefault(); if (text.trim()) { onAnswer(text); setText(""); } }}>
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Your answer" autoFocus />
        <button>Answer</button>
      </form>
    </div>
  );
}

export function CorrectionBar({ d, onCorrect, running }) {
  const [text, setText] = useState("");
  const [sent, setSent] = useState(null);
  useEffect(() => { if (sent) { const t = setTimeout(() => setSent(null), 2500); return () => clearTimeout(t); } }, [sent]);
  const send = (t) => { onCorrect(t); setSent(t); setText(""); };
  return (
    <div className="corrbar">
      <form onSubmit={(e) => { e.preventDefault(); if (text.trim()) send(text); }}>
        <input value={text} onChange={(e) => setText(e.target.value)} disabled={!d.enabled}
               placeholder={running ? "Interrupt: type a correction while it builds…" : "Correct the plan…"} />
        <button disabled={!d.enabled}>Interrupt</button>
      </form>
      <div className="chips">{d.suggestions.map((s) => <button key={s} className="chip" disabled={!d.enabled} onClick={() => send(s)}>{s}</button>)}</div>
      {sent && <div className="small muted">sent: “{sent}”</div>}
    </div>
  );
}

export function UnknownBlock({ block }) {
  return (
    <div className="card unknown">
      <b>Unsupported block type “{block.type}”.</b> This UI version can't render it; its data is kept, not dropped.
      <details><summary>raw</summary><pre>{JSON.stringify(block.data, null, 1)}</pre></details>
    </div>
  );
}

export function ErrorBlock({ d }) {
  return <div className="card unknown"><b>A block failed validation on the server</b> and was withheld: {d.message}</div>;
}
