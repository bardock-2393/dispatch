import { useEffect, useReducer, useRef } from "react";
import { validateBlock } from "./validate.js";

// Plan state on the client: blocks keyed by id, an order, and when each last changed
// (for the "just updated" flash). Rebuilt from the server's snapshot on every (re)connect,
// so a page refresh shows exactly what the checkpoint holds.
const init = { blocks: {}, order: [], touched: {}, rejected: [], node: null, connected: false, running: false, error: null, stoppedAt: null };

function accept(state, block) {
  const v = validateBlock(block);
  if (!v.ok && v.known) {
    console.warn("rejected block", block.id, v.errors);
    return { ...state, rejected: [...state.rejected.slice(-4), { id: block.id, errors: v.errors }] };
  }
  // Unknown types are kept and rendered by <UnknownBlock/>; they are never dropped silently.
  return { ...state, blocks: { ...state.blocks, [block.id]: { ...block, unknown: !v.known } }, touched: { ...state.touched, [block.id]: Date.now() } };
}

function reducer(state, a) {
  switch (a.type) {
    case "snapshot": {
      let s = { ...init, connected: true, running: a.data.running };
      for (const b of a.data.blocks) s = accept(s, b);
      return { ...s, order: a.data.blocks.map((b) => b.id), touched: {} };
    }
    case "block": return { ...accept(state, a.data), running: true };
    case "remove": { const b = { ...state.blocks }; delete b[a.data.id]; return { ...state, blocks: b }; }
    case "order": return { ...state, order: a.data.ids };
    case "node": return { ...state, node: a.data, running: true };
    case "stopped": return { ...state, stoppedAt: Date.now() };
    case "idle": return { ...state, node: null, running: false };
    case "error": return { ...state, error: a.data.message, running: false };
    case "conn": return { ...state, connected: a.ok };
    default: return state;
  }
}

export function usePlanStream(threadId) {
  const [state, dispatch] = useReducer(reducer, init);
  const es = useRef(null);
  useEffect(() => {
    if (!threadId) return;
    const src = new EventSource(`/api/plans/${threadId}/stream`);
    es.current = src;
    for (const ev of ["snapshot", "block", "remove", "order", "node", "stopped", "idle", "error"]) {
      src.addEventListener(ev, (e) => dispatch({ type: ev, data: JSON.parse(e.data) }));
    }
    src.onopen = () => dispatch({ type: "conn", ok: true });
    src.onerror = () => dispatch({ type: "conn", ok: false }); // EventSource reconnects; server re-sends a snapshot
    return () => src.close();
  }, [threadId]);
  return state;
}

export async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
  return r.json();
}
