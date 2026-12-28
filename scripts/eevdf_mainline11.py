#!/usr/bin/env python3
"""eevdf-mainline11: vendor drain transit guard, on top of mainline10.

Panic evidence 2026-12-29 (two pstore traces, CPU6 then CPU7):
  drain_rq_cpu_stop [scheduler] -> activate_task -> enqueue_task
  translation fault; deactivate_task in the same drain function.

drain_rq_cpu_stop is the Xiaomi scheduler module's runqueue drain:
it deactivate_task()s tasks off a source rq and activate_task()s
them onto a destination rq. A sched_delayed fair entity is still
linked on the source cfs_rq tree (that is the point of delayed
dequeue). The core dequeue path treats SAVE/MOVE-style transit as
"keep the delayed flag, entity stays asleep on the tree", and
enqueue_task_fair treats an on-rq delayed enqueue as asleep
transit and returns without moving the entity. So a delayed task
drained across rqs can end up still linked on the source tree
while p->on_rq/task_cpu already claim the destination: stale
entity, exactly the shape that faults in enqueue/drain walks.

Guard (kernel/sched/core.c, deactivate_task, the exported entry
the vendor drain uses): a fair sched_delayed entity that is still
on_rq never transits. Convert the deactivate into a terminal
delayed finish (DEQUEUE_SLEEP | DEQUEUE_DELAYED) so the entity is
fully unlinked from the source tree before the vendor activates
it on the destination, where it enqueues as a normal task.
Delayed dequeue itself is untouched for every non-drain path;
only cross-rq transit of a delayed entity finishes early, which
is what upstream migration effectively requires (a delayed entity
cannot be linked on two rqs).

Second guard (activate_task): if a delayed entity somehow still
arrives on_rq (deactivate bypassed or flags already SLEEP-shaped
in a way the first guard did not convert), WARN_ONCE with comm/pid
so the next pstore names the task instead of a bare offset. No
behaviour change there; enqueue_task_fair's existing on-rq
delayed handling still owns that path.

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

# 1. Drain transit guard in deactivate_task.
edit(CORE,
    "void deactivate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\tp->on_rq = (flags & DEQUEUE_SLEEP) ? 0 : TASK_ON_RQ_MIGRATING;\n",
    "void deactivate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\t/* eevdf-mainline11: delayed entities never transit rqs.\n"
    "\t * Vendor drain (drain_rq_cpu_stop) deactivate/activate\n"
    "\t * pairs a task across rqs; a sched_delayed entity is\n"
    "\t * still linked on this cfs_rq tree, and the transit\n"
    "\t * dequeue/enqueue paths keep it there while on_rq claims\n"
    "\t * the destination. Finish the delayed dequeue here so\n"
    "\t * the destination enqueue is a normal enqueue. */\n"
    "\tif (p->se.sched_delayed && p->se.on_rq &&\n"
    "\t    p->sched_class == &fair_sched_class &&\n"
    "\t    !(flags & DEQUEUE_DELAYED)) {\n"
    "\t\tWARN_ONCE(1, \"eevdf-mainline11: drain finish delayed comm=%s pid=%d flags=%#x\\n\",\n"
    "\t\t\t  p->comm, p->pid, flags);\n"
    "\t\tflags |= DEQUEUE_SLEEP | DEQUEUE_DELAYED;\n"
    "\t}\n"
    "\n"
    "\tp->on_rq = (flags & DEQUEUE_SLEEP) ? 0 : TASK_ON_RQ_MIGRATING;\n",
    "drain transit delayed finish")

# 2. Activate-side detector: name the task if delayed-on-rq still
# reaches activate (diagnostic only, no behaviour change).
edit(CORE,
    "void activate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\tif (task_on_rq_migrating(p))\n",
    "void activate_task(struct rq *rq, struct task_struct *p, int flags)\n"
    "{\n"
    "\t/* eevdf-mainline11: detector only. A delayed entity still\n"
    "\t * on_rq at activate means deactivate did not finish it;\n"
    "\t * name the task in the log instead of a bare offset. */\n"
    "\tif (p->se.sched_delayed && p->se.on_rq)\n"
    "\t\tWARN_ONCE(1, \"eevdf-mainline11: activate delayed on-rq comm=%s pid=%d flags=%#x\\n\",\n"
    "\t\t\t  p->comm, p->pid, flags);\n"
    "\n"
    "\tif (task_on_rq_migrating(p))\n",
    "activate delayed detector")

print("eevdf-mainline11: done")
