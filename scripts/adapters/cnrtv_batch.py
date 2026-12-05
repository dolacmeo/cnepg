import json, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cnrtv as A

TZ = timezone(timedelta(hours=8))
today = datetime.now(TZ).date()
monday = today - timedelta(days=today.isoweekday() - 1)
all_st = A.stations()
results = []
fail = 0
t0 = time.time()
for i, (eid, name) in enumerate(all_st.items(), 1):
    try:
        html = A.fetch(f"/epg{eid}.html")
        days = A.parse_week(html)
        progs = A.to_programmes(days, monday)
        results.append({
            "eid": eid, "name": name, "days": len(days),
            "programmes": len(progs),
            "per_day": [len(d) for d in days],
        })
    except Exception as exc:
        fail += 1
        results.append({"eid": eid, "name": name, "error": type(exc).__name__})
    if i % 50 == 0:
        print(f"{i}/{len(all_st)} done, {round(time.time()-t0)}s", flush=True)
out = Path(__file__).resolve().parent.parent.parent / "tmp" / "cnrtv-all.json"
out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
ok = [r for r in results if r.get("programmes")]
print("total", len(results), "ok", len(ok), "fail", fail)
print("total programmes", sum(r["programmes"] for r in ok))
sev = [r for r in ok if r["days"] >= 7]
print("7-day stations:", len(sev))
print("pct with 7 days:", round(len(sev)/len(results)*100, 1))