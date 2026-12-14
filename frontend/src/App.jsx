import { useEffect, useState } from "react";
import { post, usePlanStream } from "./stream.js";
import * as B from "./Blocks.jsx";

const SAMPLES = [
  "Got 14 jobs for tomorrow, four vans. The Koregaon Park boiler is a repeat complaint so get someone good on it, and the Baner lot all needs doing before 2pm because the building shuts.",
  "Plan Wednesday, 3 vans.",
  "Thursday, three vans, Ravi is off too.",
  "Sort tomorrow out for me please",
];

const threadFromHash = () => (location.hash.match(/#\/plan\/(\w+)/) || [])[1] || null;

export default function App() {
  const [thread, setThread] = useState(threadFromHash());
  const [text, setText] = useState(SAMPLES[0]);
  const [err, setErr] = useState(null);
  const s = usePlanStream(thread);

  useEffect(() => { const f = () => setThread(threadFromHash()); addEventListener("hashchange", f); return () => removeEventListener("hashchange", f); }, []);

  const start = async (e) => {
    e.preventDefault(); setErr(null);
    try { const { thread_id } = await post("/api/plans", { request: text }); location.hash = `#/plan/${thread_id}`; }
    catch (x) { setErr(x.message); }
  };
  const correct = (t) => post(`/api/plans/${thread}/corrections`, { text: t }).catch((x) => setErr(x.message));
  const answer = (t) => post(`/api/plans/${thread}/clarify`, { text: t }).catch((x) => setErr(x.message));

  const render = (id) => {
    const b = s.blocks[id];
    if (!b) return null;
    const flash = s.touched[id] && Date.now() - s.touched[id] < 1200 ? "flash" : "";
    let el;
    if (b.unknown) el = <B.UnknownBlock block={b} />;
    else switch (b.type) {
      case "plan_header": el = <B.PlanHeader d={b.data} />; break;
      case "route_timeline": el = <B.RouteTimeline d={b.data} />; break;
      case "cost_summary": el = <B.CostSummary d={b.data} />; break;
      case "unassigned_jobs": el = <B.UnassignedJobs d={b.data} />; break;
      case "risk_note": el = <B.RiskNote d={b.data} />; break;
      case "revision_diff": el = <B.RevisionDiff d={b.data} />; break;
      case "clarify_prompt": el = <B.ClarifyPrompt d={b.data} onAnswer={answer} />; break;
      case "correction_bar": return null; // pinned at the bottom
      case "error": el = <B.ErrorBlock d={b.data} />; break;
      default: el = <B.UnknownBlock block={b} />;
    }
    return <div key={id} className={`blk ${flash}`} data-block={b.type}>{el}</div>;
  };

  const main = s.order.filter((id) => s.blocks[id]);
  const side = main.filter((id) => ["cost_summary", "unassigned_jobs", "risk_note"].includes(s.blocks[id].type));
  const body = main.filter((id) => !side.includes(id));
  const bar = s.blocks["correction_bar"];

  return (
    <div className="app">
      <header className="top">
        <h1>Dispatch</h1>
        <form className="req" onSubmit={start}>
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} />
          <div className="reqbtns">
            <button>Plan it</button>
            <select onChange={(e) => setText(e.target.value)} value="">
              <option value="" disabled>examples…</option>
              {SAMPLES.map((x) => <option key={x} value={x}>{x.slice(0, 60)}</option>)}
            </select>
          </div>
        </form>
      </header>
      {err && <div className="warn">{err}</div>}
      {s.error && <div className="warn">Server error: {s.error}</div>}
      {s.rejected.length > 0 && <div className="warn small">{s.rejected.length} block(s) failed schema validation and were not rendered (see console).</div>}
      {thread && !s.connected && <div className="muted small">connecting…</div>}
      {thread && (
        <div className="layout">
          <main>{body.map(render)}</main>
          <aside>{side.map(render)}</aside>
        </div>
      )}
      {thread && bar && <B.CorrectionBar d={bar.data} onCorrect={correct} running={s.running} />}
    </div>
  );
}
