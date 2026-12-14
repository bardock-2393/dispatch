"""Independent re-implementation of the brief's arithmetic, used only by the eval to check
every number that reaches the screen. Deliberately does NOT import backend/core: a shared
bug would otherwise check itself. Written straight from the brief's formula block."""
import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

FX = Path(__file__).resolve().parent.parent / "backend" / "fixtures"
JOBS = {j["id"]: j for j in json.loads((FX / "jobs.json").read_text())}
TECHS = {t["id"]: t for t in json.loads((FX / "technicians.json").read_text())}
MATRIX = json.loads((FX / "zones.json").read_text())["travel_minutes"]
RATES = json.loads((FX / "rates.json").read_text())


def _m(hhmm):
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def _r(x: Decimal) -> int:
    return int(x.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def route(tech_id, job_ids):
    t = TECHS[tech_id]
    clock, here, travel, out = _m(t["shift_start"]), t["home_zone"], 0, []
    for jid in job_ids:
        j = JOBS[jid]
        leg = MATRIX[here][j["zone"]]
        arrival = clock + leg
        out.append({"job_id": jid, "arrival": arrival, "departure": arrival + j["duration"], "travel_in": leg, "late": arrival > _m(j["window_end"])})
        travel += leg
        clock, here = arrival + j["duration"], j["zone"]
    home = MATRIX[here][t["home_zone"]] if job_ids else 0
    end = clock + home
    travel += home
    ot = max(0, end - _m(t["shift_end"]))
    on_clock = max(0, min(end, _m(t["shift_end"])) - _m(t["shift_start"]))
    per_min = Decimal(RATES["labour_rate_per_hour"]) / 60
    cost = {"labour": _r(per_min * on_clock), "travel": _r(Decimal(str(RATES["travel_rate_per_minute"])) * travel),
            "overtime": _r(per_min * Decimal(str(RATES["overtime_multiplier"])) * ot),
            "penalties": _r(Decimal(RATES["late_penalty"]) * sum(s["late"] for s in out))}
    cost["total"] = sum(cost.values())
    return {"stops": out, "end": end, "travel": travel, "overtime": ot, "cost": cost}
