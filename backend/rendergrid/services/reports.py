"""Reports: what actually happened over a period, from Postgres, Redis counters and lab results.
Every figure is a count, sum or percentile of recorded rows; empty sections say so."""

import html
import json
from datetime import timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased

from rendergrid import __version__
from rendergrid.config import get_settings
from rendergrid.models import (AIInteraction, AuditEvent, BenchmarkRun, ChaosExperiment, ClusterEvent, Job,
                               MediaAsset, MetricSample, Task)
from rendergrid.services import benchmarks, costs
from rendergrid.services.jobs import now

PERIODS = (1, 7, 30)


def _pct(col, q):
    return func.percentile_cont(q).within_group(col)


def summary(db: Session, days: int) -> dict:
    t1 = now()
    t0 = t1 - timedelta(days=days)
    s = get_settings()

    # ---- jobs -----------------------------------------------------------------------------
    created = Job.created_at >= t0
    by_status = dict(db.execute(select(Job.status, func.count()).where(created).group_by(Job.status)).all())
    by_type = dict(db.execute(select(Job.type, func.count()).where(created).group_by(Job.type)).all())
    wall = func.extract("epoch", Job.finished_at - Job.started_at)
    per_strategy = [
        {"strategy": st, "jobs": n, "median_wall_s": round(float(med), 1) if med is not None else None,
         "p90_wall_s": round(float(p90), 1) if p90 is not None else None}
        for st, n, med, p90 in db.execute(
            select(Job.strategy, func.count(), _pct(wall, 0.5), _pct(wall, 0.9))
            .where(created, Job.status == "completed", Job.type == "compress", Job.started_at.is_not(None))
            .group_by(Job.strategy)).all()]
    inp, out = aliased(MediaAsset), aliased(MediaAsset)
    sizes = db.execute(select(func.sum(inp.size_bytes), func.sum(out.size_bytes), func.count(),
                              _pct(1 - out.size_bytes * 1.0 / inp.size_bytes, 0.5))
                       .select_from(Job).join(inp, inp.id == Job.input_asset_id).join(out, out.id == Job.output_asset_id)
                       .where(created, Job.status == "completed", Job.type == "compress")).one()

    # ---- reliability ------------------------------------------------------------------------
    finished = and_(Task.finished_at >= t0)
    retried = db.scalar(select(func.count()).select_from(Task).where(finished, Task.attempts > 1)) or 0
    tasks_done = db.scalar(select(func.count()).select_from(Task).where(finished, Task.status == "completed")) or 0
    dead = db.scalar(select(func.count()).select_from(Task).where(Task.status == "dead", finished)) or 0
    ev = dict(db.execute(select(ClusterEvent.kind, func.count()).where(ClusterEvent.ts >= t0)
                         .group_by(ClusterEvent.kind)).all())

    # ---- cluster ------------------------------------------------------------------------------
    vm = db.execute(select(func.avg(MetricSample.cpu_pct), func.max(MetricSample.cpu_pct), func.max(MetricSample.mem_bytes))
                    .where(MetricSample.scope == "vm", MetricSample.ts >= t0)).one()
    peak_workers = db.scalar(select(func.max(MetricSample.data["active"].as_integer()))
                             .where(MetricSample.scope == "cluster", MetricSample.ts >= t0))

    # ---- AI ---------------------------------------------------------------------------------------
    ai = [{"kind": k, "status": st, "calls": n, "median_ms": round(float(med)) if med is not None else None}
          for k, st, n, med in db.execute(select(AIInteraction.kind, AIInteraction.status, func.count(),
                                                 _pct(AIInteraction.latency_ms, 0.5))
                                          .where(AIInteraction.ts >= t0)
                                          .group_by(AIInteraction.kind, AIInteraction.status)).all()]

    # ---- storage ----------------------------------------------------------------------------------
    sync = dict(db.execute(select(MediaAsset.sync_status, func.count()).group_by(MediaAsset.sync_status)).all())

    # ---- security ---------------------------------------------------------------------------------
    audit = dict(db.execute(select(AuditEvent.outcome, func.count()).where(AuditEvent.ts >= t0)
                            .group_by(AuditEvent.outcome)).all())
    logins = dict(db.execute(select(AuditEvent.outcome, func.count())
                             .where(AuditEvent.ts >= t0, AuditEvent.action == "auth.login")
                             .group_by(AuditEvent.outcome)).all())

    # ---- laboratory -------------------------------------------------------------------------------
    runs = db.scalars(select(BenchmarkRun).where(BenchmarkRun.created_at >= t0, BenchmarkRun.status == "completed")
                      .order_by(BenchmarkRun.created_at.desc()).limit(5)).all()
    bench = [{"name": r.name, "id": str(r.id), "finished_at": r.finished_at.isoformat() if r.finished_at else None,
              "summary": benchmarks.summary(r)} for r in runs]
    chaos = [{"kind": e.kind, "status": e.status, "verdict": e.result.get("verdict") or e.error,
              "detected_s": e.result.get("detected_s"), "task_restarted_s": e.result.get("task_restarted_s"),
              "job_finished_s": e.result.get("job_finished_s"), "frames_ok": e.result.get("frames_ok"),
              "at": e.requested_at.isoformat()}
             for e in db.scalars(select(ChaosExperiment).where(ChaosExperiment.requested_at >= t0)
                                 .order_by(ChaosExperiment.requested_at.desc()).limit(10))]

    return {
        "period": {"days": days, "from": t0.isoformat(), "to": t1.isoformat()},
        "generated": {"app_version": __version__, "storage_mode": s.storage_mode, "queue_mode": s.queue_mode},
        "jobs": {"created": sum(by_status.values()), "by_status": by_status, "by_type": by_type,
                 "compress_by_strategy": per_strategy,
                 "bytes_in": int(sizes[0] or 0), "bytes_out": int(sizes[1] or 0), "compressed_jobs": sizes[2],
                 "median_reduction": round(float(sizes[3]), 3) if sizes[3] is not None else None},
        "reliability": {"tasks_completed": tasks_done, "tasks_retried": retried, "tasks_dead": dead,
                        "workers_failed": ev.get("worker_failed", 0), "workers_unhealthy": ev.get("worker_unhealthy", 0),
                        "tasks_recovered_events": ev.get("tasks_recovered", 0),
                        "controller_errors": ev.get("controller_error", 0)},
        "cluster": {"scale_ups": ev.get("scale_up", 0), "scale_downs": ev.get("scale_down", 0),
                    "scale_blocked": ev.get("scale_blocked", 0), "rolling_replacements": ev.get("worker_outdated", 0),
                    "peak_workers": peak_workers, "vm_cpu_avg": round(float(vm[0]), 1) if vm[0] is not None else None,
                    "vm_cpu_max": round(float(vm[1]), 1) if vm[1] is not None else None,
                    "vm_mem_peak": int(vm[2]) if vm[2] is not None else None},
        "ai": ai,
        "storage": {"by_sync_status": sync},
        "security": {"by_outcome": audit, "logins": logins},
        "benchmarks": bench,
        "chaos": chaos,
        "costs": costs.estimate(db, days=max(days, 1)),
    }


def _table(rows: list[list], head: list[str]) -> str:
    e = html.escape
    if not rows:
        return '<p class="meta">Nothing recorded in this period.</p>'
    th = "".join(f"<th>{e(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{e('—' if c is None else str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="wrap"><table><tr>{th}</tr>{body}</table></div>'


def _mb(n) -> str:
    return "—" if n is None else f"{n / 1024 / 1024:.1f} MB"


def to_html(rep: dict) -> str:
    e = html.escape
    j, rel, cl, sec, c = rep["jobs"], rep["reliability"], rep["cluster"], rep["security"], rep["costs"]
    kv = lambda d: _table([[k, v] for k, v in d.items()], ["", "count"])  # noqa: E731
    bench_html = "".join(
        f"<h3>{e(b['name'])}</h3>" + _table([[r["strategy"], r["workers"], r["trials"], r["wall_s_median"],
                                               r["fps"], f"{r['speedup']:.2f}×"] for r in b["summary"]],
                                             ["strategy", "workers", "trials", "median wall s", "frames/s", "speed-up"])
        for b in rep["benchmarks"]) or '<p class="meta">No completed benchmarks in this period.</p>'
    cost_rows = [[ln["item"], ln["quantity"], ln["unit"], ln["price"], ln["price_unit"], ln["cost"], ln["basis"]]
                 for ln in c["lines"]]
    total = (f"{c['monthly_total']:.2f} {e(c['currency'])} per month (hypothetical)" if c["monthly_total"] is not None
             else "No prices entered in Settings, so no money figures.")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RenderGrid report: last {rep['period']['days']} day(s)</title>
<style>
body{{font:14px/1.5 -apple-system,system-ui,sans-serif;background:#F5EFE5;color:#28231F;max-width:960px;margin:0 auto;padding:32px 16px}}
h1,h2,h3{{font-family:Georgia,serif;font-weight:400}} h1{{font-size:34px;margin:0}}
h2{{font-size:22px;border-bottom:1px solid #D9CDBD;padding-bottom:4px;margin-top:32px}} h3{{font-size:17px}}
table{{border-collapse:collapse;width:100%;font-size:12.5px}} th,td{{text-align:left;border-bottom:1px solid #D9CDBD;padding:4px 8px 4px 0;vertical-align:top}}
th{{font-weight:500;color:#6b6157}} .meta{{color:#6b6157;font-family:ui-monospace,monospace;font-size:12px}} .wrap{{overflow-x:auto}}
</style></head><body>
<div class="meta">RenderGrid AI {e(rep['generated']['app_version'])} · storage {e(rep['generated']['storage_mode'])} · dispatch {e(rep['generated']['queue_mode'])}</div>
<h1>Activity report: last {rep['period']['days']} day(s)</h1>
<p class="meta">{e(rep['period']['from'])} → {e(rep['period']['to'])}</p>
<p>Every figure is counted from RenderGrid's own records for this period. Nothing is estimated except the cost section,
which multiplies measured usage by prices entered in Settings.</p>
<h2>Jobs</h2>
<p>{j['created']} created · {j['compressed_jobs']} compressions completed · {_mb(j['bytes_in'])} in → {_mb(j['bytes_out'])} out
{f"· median size reduction {j['median_reduction'] * 100:.1f}%" if j['median_reduction'] is not None else ''}</p>
{kv(j['by_status'])}
{_table([[r['strategy'], r['jobs'], r['median_wall_s'], r['p90_wall_s']] for r in j['compress_by_strategy']], ['strategy', 'completed', 'median wall s', 'p90 wall s'])}
<h2>Reliability</h2>{kv(rel)}
<h2>Cluster</h2>{kv({k: (_mb(v) if k == 'vm_mem_peak' else v) for k, v in cl.items()})}
<h2>Local AI</h2>{_table([[a['kind'], a['status'], a['calls'], a['median_ms']] for a in rep['ai']], ['kind', 'status', 'calls', 'median ms'])}
<h2>Storage (now)</h2>{kv(rep['storage']['by_sync_status'])}
<h2>Security</h2><h3>Audit outcomes</h3>{kv(sec['by_outcome'])}<h3>Sign-ins</h3>{kv(sec['logins'])}
<h2>Benchmarks</h2>{bench_html}
<h2>Chaos experiments</h2>{_table([[x['kind'], x['status'], x['detected_s'], x['task_restarted_s'], x['job_finished_s'], x['frames_ok'], x['verdict']] for x in rep['chaos']], ['kind', 'status', 'detected s', 'task restarted s', 'job finished s', 'frames ok', 'verdict'])}
<h2>Costs (hypothetical)</h2><p>{total}</p>
{_table(cost_rows, ['item', 'quantity', 'unit', 'price', 'price unit', 'cost', 'basis'])}
<p class="meta">{e(c['note'])}</p>
<details><summary class="meta">Raw data (JSON)</summary><pre class="meta" style="white-space:pre-wrap">{e(json.dumps(rep, default=str, indent=1))}</pre></details>
</body></html>"""
