#!/usr/bin/env python3
"""eevdf-mainline12: idle drain guard, on top of mainline10.

Pstore evidence 2026-12-29 (detector build): drain_rq_cpu_stop
[scheduler vendor module] deactivated the idle thread:
"bad: scheduling from the idle thread!", dequeue_task_idle in
deactivate_task, then activate_task -> enqueue_task fault at
fffffffffffffffc. The mainline11 delayed detector never fired,
so the delayed-entity hypothesis is dead: the vendor drain is
transiting the idle task itself, which must never be dequeued
or enqueued.

Guard: deactivate_task/activate_task become no-ops for idle
tasks (is_idle_task), WARN_ONCE with comm/pid/flags. Idle is
per-CPU and never migrates; skipping preserves p->on_rq and
rq state exactly. Every other task path is unchanged, delayed
dequeue untouched.

Anchors must match exactly once or exit nonzero. Requires
mainline10 markers.
"""
import pathlib, sys

FAIR = pathlib.Path("kernel/sched/fair.c")
CORE = pathlib.Path("kernel/sched/core.c")

def edit(path, old, new, label):
    s = path.read_text()
    n = s.count(old)
    if n != 1:
        sys.exit(f"eevdf-mainline12: anchor for {label} found {n} times in {path}, expected 1")
    path.write_text(s.replace(old, new))
    print(f"eevdf-mainline12: {label} ok")

fair = FAIR.read_text()
core = CORE.read_text()
if "eevdf-mainline10: PI chain tasks never delay-dequeue" not in fair:
    sys.exit("eevdf-mainline12: mainline10 marker missing in fair.c (run mainline10 first)")
if "eevdf-mainline10: clear delayed on class switch" not in core:
    sys.exit("eevdf-mainline12: mainline10 marker missing in core.c (run mainline10 first)")
if "eevdf-mainline12" in fair or "eevdf-mainline12" in core:
    sys.exit("eevdf-mainline12: already applied")

edit(CORE,
    "void deactivate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\tp->on_rq = (flags & DEQUEUE_SLEEP) ? 0 : TASK_ON_RQ_MIGRATING;\n",
    "void deactivate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\t/* eevdf-mainline12: idle never transits rqs. Vendor\n"
    "\t * drain deactivating idle caused dequeue_task_idle\n"
    "\t * panic 2026-12-29; skip, preserve on_rq. */\n"
    "\tif (is_idle_task(p)) {\n"
    "\t\tWARN_ONCE(1, \"eevdf-mainline12: deactivate idle skipped comm=%s pid=%d flags=%#x\\n\",\n"
    "\t\t\t  p->comm, p->pid, flags);\n"
    "\t\treturn;\n"
    "\t}\n"
    "\n"
    "\tp->on_rq = (flags & DEQUEUE_SLEEP) ? 0 : TASK_ON_RQ_MIGRATING;\n",
    "deactivate idle guard")

edit(CORE,
    "void activate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\tif (task_on_rq_migrating(p))\n",
    "void activate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\t/* eevdf-mainline12: idle never enqueued. */\n"
    "\tif (is_idle_task(p)) {\n"
    "\t\tWARN_ONCE(1, \"eevdf-mainline12: activate idle skipped comm=%s pid=%d flags=%#x\\n\",\n"
    "\t\t\t  p->comm, p->pid, flags);\n"
    "\t\treturn;\n"
    "\t}\n"
    "\n"
    "\tif (task_on_rq_migrating(p))\n",
    "activate idle guard")

print("eevdf-mainline12: done")
