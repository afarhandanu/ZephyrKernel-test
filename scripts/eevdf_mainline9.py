#!/usr/bin/env python3
"""eevdf-mainline9: RCU stall guard on top of mainline8.

mainline8 PASSED load/PSI/freq on HyperOS 4 but froze hard
~2h in (adb offline, force reboot).  Ramoops (corrupt ring)
shows rcu_preempt detected stalls on CPU5/CPU6, tasks P2910
and P3900 blocked on level-0 rcu_node, 36662-52900 jiffies,
expedited stall likewise.  No oops/panic/WARN captured.

Honest evidence limit: ramoops names no task comm, no stack,
and RCU stall can be symptom (CPU spinning elsewhere) rather
than cause.  Strongest delayed-dequeue-specific mechanism:
a task sleeping/preempted inside an RCU read-side critical
section (P = preempted in read side, on rcu_node blocked
list) that is then delayed-queued instead of terminally
dequeued stays queued-but-not-runnable; nothing picks it to
exit the read side, so the grace period stalls indefinitely
and expedited synchronize_rcu callers pile up behind it.
Vendor deactivate/activate (synthesized finish) can likewise
strand such a task off-rq.  BORE burst-cache children scan
is RCU read-side work at fork, a possible source of such
tasks, but unproven here.

Fix (defensive, narrow): never delay-dequeue a task entity
whose task is in an RCU read-side section
(rcu_read_lock_nesting != 0) or already on an rcu_node
blocked list (rcu_blocked_node != NULL).  Such tasks take
the terminal dequeue path exactly like DEQUEUE_SPECIAL.
Normal delayed dequeue for all other tasks is unchanged.
Guard wrapped in #ifdef CONFIG_PREEMPT_RCU (fields only
exist then; active on Android GKI) with WARN_ONCE on hit
so runtime dmesg proves whether the condition ever fires
(Gemini review 2026-12-21).

Success criteria (flash): load drains, PSI io low, freq
falls at idle, no freeze, PLUS soak >2h (past the mainline8
freeze point) with no rcu_preempt stall in dmesg/ramoops.
This is a hypothesis fix, not proven root cause; if the
freeze recurs, capture ramoops + task comms before reboot.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline9: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline9: patched {path}")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"

for _path, _marker in ((FAIR_C, "eevdf-mainline7: decrement h_nr_runnable"),
                       (CORE_C, "eevdf-mainline8: always wakeup")):
    _src = open(_path).read()
    if _marker not in _src or "eevdf-mainline9" in _src:
        sys.exit(f"eevdf_mainline9: {_path} not in eevdf-mainline8 state, refusing")

# RCU read-side tasks must terminally dequeue, never delay:
# a delayed-queued task on an rcu_node blocked list is never
# picked to exit its read side, stalling the grace period
# (mainline8 freeze ~2h, P2910/P3900, 52900 jiffies).
edit(FAIR_C,
"""\t\tif (flags & DEQUEUE_SPECIAL)
\t\t\tdelay = false;

\t\tSCHED_WARN_ON(delay && se->sched_delayed);
""",
"""\t\tif (flags & DEQUEUE_SPECIAL)
\t\t\tdelay = false;

\t\t/*
\t\t * eevdf-mainline9: a task in an RCU read-side
\t\t * section, or already blocked on an rcu_node,
\t\t * must not be delayed-queued: queued-but-not-
\t\t * runnable, nothing picks it to exit the read
\t\t * side and the grace period stalls (mainline8
\t\t * freeze, rcu_preempt stall P2910/P3900).
\t\t * Terminal dequeue like DEQUEUE_SPECIAL.
\t\t * WARN_ONCE proves at runtime whether this
\t\t * condition ever actually hits.
\t\t */
#ifdef CONFIG_PREEMPT_RCU
\t\tif (delay && entity_is_task(se) &&
\t\t    (task_of(se)->rcu_read_lock_nesting ||
\t\t     task_of(se)->rcu_blocked_node)) {
\t\t\tWARN_ONCE(1,
\t\t\t\t  "eevdf-mainline9: RCU guard hit comm=%s pid=%d nesting=%d blocked=%p\\n",
\t\t\t\t  task_of(se)->comm, task_of(se)->pid,
\t\t\t\t  task_of(se)->rcu_read_lock_nesting,
\t\t\t\t  task_of(se)->rcu_blocked_node);
\t\t\tdelay = false;
\t\t}
#endif

\t\tSCHED_WARN_ON(delay && se->sched_delayed);
""")

print("eevdf_mainline9: done")
