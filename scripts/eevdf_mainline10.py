#!/usr/bin/env python3
"""eevdf-mainline10: PI-chain, class-switch and BORE-reweight guards.

On top of eevdf-mainline9 (RCU read-side guard in dequeue_entity):

1. PI chain (kernel/sched/fair.c, dequeue_entity, next to the mainline9
   RCU guard): a task blocked on an rtmutex (pi_blocked_on != NULL) is
   part of a PI chain; delay-dequeuing it would leave a delayed entity
   that a PI waiter/boost path can still walk. Force a terminal
   dequeue instead (delay = false).

2. Class switch (kernel/sched/core.c, __setscheduler_params anchor
   prev_class != next_class && p->se.sched_delayed): the existing
   mainline2 block terminally dequeues via
   dequeue_task(DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK),
   which reconciles the fair accounting; explicitly clear any
   remaining sched_delayed state afterwards so no delayed state
   leaks into RT.

3. BORE reweight (kernel/sched/fair.c, switched_to_fair call
   reweight_task(p, effective_prio_bore(p))): skip the reweight while
   the entity is sched_delayed; reweighting a delayed entity races
   its pending terminal dequeue.

4. Vendor pick (mi_schedule): no mi_schedule anchor exists in
   kernel/sched/fair.c or kernel/sched/core.c in this tree (vendor
   pick goes through the trace_android_rvh_* hooks handled by
   mainline2), so the mainline9 RCU guard is not extended there and
   no patch is invented. If an mi_schedule anchor ever appears in
   either file this script fails hard so the guard can be placed
   deliberately instead of silently skipped.

Every mandatory anchor must match exactly once or the script exits
nonzero, same as the earlier mainline guard scripts.
"""
import pathlib, sys

FAIR = pathlib.Path("kernel/sched/fair.c")
CORE = pathlib.Path("kernel/sched/core.c")

def edit(path, old, new, label):
    s = path.read_text()
    n = s.count(old)
    if n != 1:
        sys.exit(f"eevdf-mainline10: anchor for {label} found {n} times in {path}, expected 1")
    path.write_text(s.replace(old, new))
    print(f"eevdf-mainline10: {label} ok")

fair = FAIR.read_text()
core = CORE.read_text()
if "eevdf-mainline9: RCU guard hit" not in fair:
    sys.exit("eevdf-mainline10: mainline9 RCU guard missing in fair.c (run mainline9 first)")
if "eevdf-mainline8: always wakeup" not in core:
    sys.exit("eevdf-mainline10: mainline8 marker missing in core.c (run the mainline chain first)")
if "eevdf-mainline10" in fair or "eevdf-mainline10" in core:
    sys.exit("eevdf-mainline10: already applied")

# 4. Vendor pick: report honestly, never invent an anchor.
for path, text in ((FAIR, fair), (CORE, core)):
    if "mi_schedule" in text:
        sys.exit(f"eevdf-mainline10: mi_schedule anchor found in {path}; place the RCU guard there deliberately, refusing to guess")
print("eevdf-mainline10: no mi_schedule anchor in fair.c/core.c, vendor-pick RCU extension skipped")

# 1. PI-chain guard, right after the mainline9 RCU guard in dequeue_entity.
edit(FAIR,
    "#endif\n\n\t\tSCHED_WARN_ON(delay && se->sched_delayed);",
    "#endif\n"
    "\n"
    "\t\t/* eevdf-mainline10: PI chain tasks never delay-dequeue. A task\n"
    "\t\t * blocked on an rtmutex (pi_blocked_on) is walked by PI\n"
    "\t\t * boost/waiter paths; a delayed entity there is a stale\n"
    "\t\t * reference waiting to happen. Terminal dequeue instead. */\n"
    "#ifdef CONFIG_RT_MUTEXES\n"
    "\t\tif (delay && entity_is_task(se) && task_of(se)->pi_blocked_on) {\n"
    "\t\t\tWARN_ONCE(1, \"eevdf-mainline10: PI guard hit comm=%s pid=%d\\n\",\n"
    "\t\t\t\t  task_of(se)->comm, task_of(se)->pid);\n"
    "\t\t\tdelay = false;\n"
    "\t\t}\n"
    "#endif\n"
    "\n"
    "\t\tSCHED_WARN_ON(delay && se->sched_delayed);",
    "PI-chain delay-dequeue guard")

# 2. Class-switch guard: anchor on the mainline2 condition, clear any
# remaining delayed state after its accounting-reconciling dequeue.
if "prev_class != next_class && p->se.sched_delayed" not in CORE.read_text():
    sys.exit("eevdf-mainline10: class-switch anchor prev_class != next_class && p->se.sched_delayed not found in core.c")
edit(CORE,
    "\tif (prev_class != next_class && p->se.sched_delayed &&\n"
    "\t    prev_class == &fair_sched_class && task_on_rq_queued(p) &&\n"
    "\t    p->se.on_rq)\n"
    "\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);\n"
    "\telse if (prev_class != next_class && p->se.sched_delayed &&",
    "\tif (prev_class != next_class && p->se.sched_delayed &&\n"
    "\t    prev_class == &fair_sched_class && task_on_rq_queued(p) &&\n"
    "\t    p->se.on_rq) {\n"
    "\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);\n"
    "\t\t/* eevdf-mainline10: clear delayed on class switch. The\n"
    "\t\t * dequeue above reconciled the fair accounting; make sure\n"
    "\t\t * no sched_delayed state leaks into the RT class. */\n"
    "\t\tif (p->se.sched_delayed) {\n"
    "\t\t\tWARN_ONCE(1, \"eevdf-mainline10: class-switch guard hit comm=%s pid=%d\\n\",\n"
    "\t\t\t\t  p->comm, p->pid);\n"
    "\t\t\tp->se.sched_delayed = false;\n"
    "\t\t}\n"
    "\t} else if (prev_class != next_class && p->se.sched_delayed &&",
    "class-switch delayed clear")

# 3. BORE reweight guard in switched_to_fair.
edit(FAIR,
    "\treweight_task(p, effective_prio_bore(p));",
    "\t/* eevdf-mainline10: no BORE reweight while delayed. */\n"
    "\tif (!p->se.sched_delayed)\n"
    "\t\treweight_task(p, effective_prio_bore(p));",
    "BORE reweight delayed guard")

print("eevdf-mainline10: done")
