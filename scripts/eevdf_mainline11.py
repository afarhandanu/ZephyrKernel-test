#!/usr/bin/env python3
"""eevdf-mainline11: detector-only, on top of mainline10.

Panic evidence 2026-12-29 (two pstore traces, CPU6 then CPU7):
  drain_rq_cpu_stop [scheduler] -> activate_task -> enqueue_task
  translation fault; deactivate_task in the same drain function.

First mainline11 attempt (terminal delayed finish in
deactivate_task) bootlooped: panic at 15s, ksoftirqd/0,
mtk_sched_newidle_balance -> attach_one_task ->
check_preempt_wakeup translation fault. Force-finishing the
entity broke state the vendor balance path still held.

So this version changes NO behaviour. It only WARN_ONCEs, with
comm/pid/flags/sched_delayed/se.on_rq, when a sched_delayed
fair entity reaches deactivate_task or activate_task. One more
drain panic then names the task and its state in pstore instead
of a bare offset, and the real guard can be designed from
evidence. Delayed dequeue and every scheduler path are
untouched.

Every anchor must match exactly once or the script exits nonzero,
same as the earlier mainline guard scripts. Requires mainline10.
"""
import pathlib, sys

FAIR = pathlib.Path("kernel/sched/fair.c")
CORE = pathlib.Path("kernel/sched/core.c")

def edit(path, old, new, label):
    s = path.read_text()
    n = s.count(old)
    if n != 1:
        sys.exit(f"eevdf-mainline11: anchor for {label} found {n} times in {path}, expected 1")
    path.write_text(s.replace(old, new))
    print(f"eevdf-mainline11: {label} ok")

fair = FAIR.read_text()
core = CORE.read_text()
if "eevdf-mainline10: PI chain tasks never delay-dequeue" not in fair:
    sys.exit("eevdf-mainline11: mainline10 marker missing in fair.c (run mainline10 first)")
if "eevdf-mainline10: clear delayed on class switch" not in core:
    sys.exit("eevdf-mainline11: mainline10 marker missing in core.c (run mainline10 first)")
if "eevdf-mainline11" in fair or "eevdf-mainline11" in core:
    sys.exit("eevdf-mainline11: already applied")

# 1. Deactivate-side detector (diagnostic only).
edit(CORE,
    "void deactivate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\tp->on_rq = (flags & DEQUEUE_SLEEP) ? 0 : TASK_ON_RQ_MIGRATING;\n",
    "void deactivate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\t/* eevdf-mainline11: detector only, no behaviour change.\n"
    "\t * Name delayed entities reaching deactivate (vendor\n"
    "\t * drain transit) so pstore identifies the task. */\n"
    "\tif (p->se.sched_delayed && p->sched_class == &fair_sched_class)\n"
    "\t\tWARN_ONCE(1, \"eevdf-mainline11: deactivate delayed comm=%s pid=%d flags=%#x sched_delayed=%d se_on_rq=%d\\n\",\n"
    "\t\t\t  p->comm, p->pid, flags,\n"
    "\t\t\t  p->se.sched_delayed, p->se.on_rq);\n"
    "\n"
    "\tp->on_rq = (flags & DEQUEUE_SLEEP) ? 0 : TASK_ON_RQ_MIGRATING;\n",
    "deactivate delayed detector")

# 2. Activate-side detector (diagnostic only).
edit(CORE,
    "void activate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\tif (task_on_rq_migrating(p))\n",
    "void activate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\t/* eevdf-mainline11: detector only, no behaviour change. */\n"
    "\tif (p->se.sched_delayed && p->sched_class == &fair_sched_class)\n"
    "\t\tWARN_ONCE(1, \"eevdf-mainline11: activate delayed comm=%s pid=%d flags=%#x sched_delayed=%d se_on_rq=%d\\n\",\n"
    "\t\t\t  p->comm, p->pid, flags,\n"
    "\t\t\t  p->se.sched_delayed, p->se.on_rq);\n"
    "\n"
    "\tif (task_on_rq_migrating(p))\n",
    "activate delayed detector")

print("eevdf-mainline11: done")
