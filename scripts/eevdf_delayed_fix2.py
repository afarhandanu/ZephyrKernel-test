#!/usr/bin/env python3
"""EEVDF delayed-dequeue proper fix, variant No.2 (supersedes
eevdf_delayed_fix.py; run INSTEAD of it, not after it).

Run from the kernel tree root, after the SAGA eevdf-bore patch and
scripts/bore_701.py + bore_702.py have been applied.

Background: HyperOS 4 bootloop (2026-12-20), oopses in
dequeue_entities()/requeue_delayed_entity()/update_entity_lag()
ending in a NULL deref in __rb_erase_color.  Audit of variant No.1
found its edits #2 (finish delayed on any real dequeue) and #4
(clear sched_delayed when !on_rq at enqueue) harmful: sched_delayed
legitimately survives DEQUEUE_SAVE/MOVE and migration detach --
the entity is off-tree in transit and is re-enqueued still delayed
and asleep (core.c enqueue_task()/dequeue_task() "quiet" handling
is built around exactly that).  Clearing the flag there turns a
sleeping task runnable.  Both edits are dropped here.

What this script does, mapped to mainline:

 1. fair.c can_migrate_task(): do not migrate a delayed task
    unless migrating load.  Upstream 61b82dfb6b7e ("sched/fair:
    Do not try to migrate delayed dequeue task", Guittot, Dec
    2024).  [kept from variant No.1 #1]

 2. fair.c requeue_delayed_entity(): update_curr() before
    update_entity_lag(), since enqueue_task_fair() does not.
    Upstream "sched/fair: Fix requeue_delayed_entity()"
    (Zijlstra, Apr 2025; Fixes: 54a58a787791 DELAY_ZERO).
    [kept from variant No.1 #3]

 3. fair.c dequeue_entities(): THE prime bug.  On a throttled
    hierarchy both loops `return 0` early, skipping the
    `if (p && task_delayed) __block_task()` tail.  The leaf
    entity has already been dequeued for real (se->on_rq = 0,
    sched_delayed cleared by finish_delayed_dequeue_entity())
    but p->on_rq stays TASK_ON_RQ_QUEUED, so the next
    dequeue_task() on the still-"queued" task (rt_mutex_setprio
    second dequeue, __sched_setscheduler, deactivate, detach)
    re-enters dequeue_entity() on an off-tree entity:
    update_entity_lag() warns !on_rq and __dequeue_entity()
    rb-erases an already-erased node -> NULL __rb_erase_color.
    Fix exactly like the 6.12-stable backport e67e3e738f08
    ("sched/fair: Block delayed tasks on throttled hierarchy
    during dequeue", Nayak, Oct 2025): goto out instead of
    return 0, so __block_task() runs; return value unchanged
    (0 = throttled, 1 = complete).  Ancestor/root accounting
    needs no change: throttle_cfs_rq() already subtracted it
    and unthrottle_cfs_rq() re-adds the then-current
    h_nr_running.

 4. core.c rt_mutex_setprio() + __sched_setscheduler(): SAGA
    pre-dequeues a delayed task on ANY prio change.  Mainline
    (98442f0ccd82 "sched: Fix delayed_dequeue vs
    switched_from_fair()", Zijlstra, Oct 2024) only does it
    when the scheduling class actually changes:
        if (prev_class != next_class && p->se.sched_delayed)
    Same-class changes (nice, PI boost/deboost staying fair)
    must keep the task delayed-queued through the normal
    DEQUEUE_SAVE/MOVE + enqueue cycle; finishing it early
    blocks it, drops it from the re-enqueue (queued becomes
    false), loses lag/deadline placement, and -- on a throttled
    hierarchy -- was a direct trigger for bug 3 on every
    PI/nice touch.  Adds __setscheduler_class() like upstream
    and uses it in __setscheduler_prio() too.

 5. fair.c switched_from_fair(): belt-and-braces for any class
    change that reaches here still delayed (both in-tree
    callers pre-dequeue per edit 4, so this should be
    unreachable; vendor hooks are the unknown).  Finish the
    delayed dequeue properly instead of leaving an orphan
    entity in the fair tree, then clear sched_delayed/vlag/
    rel_deadline so no stale EEVDF state survives into the new
    class.  rel_deadline/vlag of a non-delayed entity are left
    alone: a relative deadline is still valid maths when the
    task returns to fair, clearing it would corrupt deadline.

 6. core.c __sched_fork(): clear se.sched_delayed (SAGA already
    clears vlag/rel_deadline/deadline/min_deadline but not this
    one; the child copies the parent's sched_entity, and
    init_idle() goes through here too).  se.slice is NOT
    cleared: place_entity() overwrites it before enqueue and
    get_rr_interval_fair() reads it for a not-yet-queued task.

Not done, deliberately: no nr_delayed/h_nr_delayed accounting
(mainline splits h_nr_queued/h_nr_runnable; SAGA counts delayed
tasks in h_nr_running/nr_running).  Adding it needs a struct
cfs_rq/rq field -- KMI/layout risk, separate decision.  No
wait_task_inactive() force-dequeue (upstream b7ca5743a260 was
reverted in Sep 2025; SAGA's __block_task() tail would make it
work, but it is a latency tweak, not a correctness fix).

Delayed dequeue itself stays enabled.  Every edit must match
exactly once, otherwise the build stops.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_delayed_fix2: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_delayed_fix2: patched {path}")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"

# 1. can_migrate_task: do not migrate delayed tasks (upstream 61b82dfb6b7e)
edit(FAIR_C,
"""\t/*
\t * We do not migrate tasks that are:
\t * 1) throttled_lb_pair, or
\t * 2) cannot be migrated to this CPU due to cpus_ptr, or
\t * 3) running (obviously), or
\t * 4) are cache-hot on their current CPU.
\t */
\tif (throttled_lb_pair(task_group(p), env->src_cpu, env->dst_cpu))
""",
"""\t/*
\t * We do not migrate tasks that are:
\t * 1) delayed dequeued unless we migrate load, or
\t * 2) throttled_lb_pair, or
\t * 3) cannot be migrated to this CPU due to cpus_ptr, or
\t * 4) running (obviously), or
\t * 5) are cache-hot on their current CPU.
\t */
\tif ((p->se.sched_delayed) && (env->migration_type != migrate_load))
\t\treturn 0;

\tif (throttled_lb_pair(task_group(p), env->src_cpu, env->dst_cpu))
""")

# 2. requeue_delayed_entity: update_curr first (upstream, Apr 2025)
edit(FAIR_C,
"""\tSCHED_WARN_ON(!se->sched_delayed);
\tSCHED_WARN_ON(!se->on_rq);

\tif (SAGA_DELAY_ZERO) {
""",
"""\tSCHED_WARN_ON(!se->sched_delayed);
\tSCHED_WARN_ON(!se->on_rq);

\tupdate_curr(cfs_rq);

\tif (SAGA_DELAY_ZERO) {
""")

# 3. dequeue_entities: throttled hierarchy must still __block_task()
#    a delayed task (6.12-stable e67e3e738f08).  Three sub-edits.
edit(FAIR_C,
"""\tint idle_h_nr_running = 0;
\tint h_nr_running = 0;
\tstruct cfs_rq *cfs_rq;

\tif (entity_is_task(se)) {
""",
"""\tint idle_h_nr_running = 0;
\tint h_nr_running = 0;
\tstruct cfs_rq *cfs_rq;
\tint ret = 0;

\tif (entity_is_task(se)) {
""")

edit(FAIR_C,
"""\t\t/* end evaluation on encountering a throttled cfs_rq */
\t\tif (cfs_rq_throttled(cfs_rq))
\t\t\treturn 0;

\t\t/* Don't dequeue parent if it has other entities besides us */
""",
"""\t\t/* end evaluation on encountering a throttled cfs_rq */
\t\tif (cfs_rq_throttled(cfs_rq))
\t\t\tgoto out;

\t\t/* Don't dequeue parent if it has other entities besides us */
""")

edit(FAIR_C,
"""\t\t/* end evaluation on encountering a throttled cfs_rq */
\t\tif (cfs_rq_throttled(cfs_rq))
\t\t\treturn 0;
\t}

\t/* At this point se is NULL and we are at root level*/
\tsub_nr_running(rq, h_nr_running);

\t/* balance early to pull high priority tasks */
\tif (unlikely(!was_sched_idle && sched_idle_rq(rq)))
\t\trq->next_balance = jiffies;

\tif (p && task_delayed) {
""",
"""\t\t/* end evaluation on encountering a throttled cfs_rq */
\t\tif (cfs_rq_throttled(cfs_rq))
\t\t\tgoto out;
\t}

\t/* At this point se is NULL and we are at root level*/
\tsub_nr_running(rq, h_nr_running);

\t/* balance early to pull high priority tasks */
\tif (unlikely(!was_sched_idle && sched_idle_rq(rq)))
\t\trq->next_balance = jiffies;

\tret = 1;
out:
\t/*
\t * A delayed task dequeued on a throttled hierarchy reaches
\t * here via goto: it is off the tree and sched_delayed is
\t * cleared, so it must still be blocked, or p->on_rq stays
\t * queued and a later dequeue re-erases its rb_node.
\t */
\tif (p && task_delayed) {
""")

edit(FAIR_C,
"""\t\t__block_task(rq, p);
\t}

\treturn 1;
}

/*
 * The dequeue_task method is called before nr_running is
 * decreased. We remove the task from the rbtree and
 * update the fair scheduling stats. A DELAY_DEQUEUE'd task is only marked
""",
"""\t\t__block_task(rq, p);
\t}

\treturn ret;
}

/*
 * The dequeue_task method is called before nr_running is
 * decreased. We remove the task from the rbtree and
 * update the fair scheduling stats. A DELAY_DEQUEUE'd task is only marked
""")

# 4a. core.c: __setscheduler_class() helper (upstream 98442f0ccd82)
edit(CORE_C,
"""static void __setscheduler_prio(struct task_struct *p, int prio)
{
\tif (dl_prio(prio))
\t\tp->sched_class = &dl_sched_class;
\telse if (rt_prio(prio))
\t\tp->sched_class = &rt_sched_class;
\telse
\t\tp->sched_class = &fair_sched_class;

\tp->prio = prio;
\ttrace_android_rvh_setscheduler_prio(p);
}
""",
"""static const struct sched_class *__setscheduler_class(struct task_struct *p,
\t\t\t\t\t\t\t       int prio)
{
\tif (dl_prio(prio))
\t\treturn &dl_sched_class;

\tif (rt_prio(prio))
\t\treturn &rt_sched_class;

\treturn &fair_sched_class;
}

static void __setscheduler_prio(struct task_struct *p, int prio)
{
\tp->sched_class = __setscheduler_class(p, prio);
\tp->prio = prio;
\ttrace_android_rvh_setscheduler_prio(p);
}
""")

# 4b. rt_mutex_setprio: pre-dequeue delayed only on class change
edit(CORE_C,
"""\tconst struct sched_class *prev_class;
\tstruct rq_flags rf;
\tstruct rq *rq;
\tint update = 0;
""",
"""\tconst struct sched_class *prev_class, *next_class;
\tstruct rq_flags rf;
\tstruct rq *rq;
\tint update = 0;
""")

edit(CORE_C,
"""\tprev_class = p->sched_class;
\t/* A class/prio change cannot keep a still-asleep, delayed task queued. */
\tif (p->se.sched_delayed)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);

\tqueued = task_on_rq_queued(p);
\trunning = task_current(rq, p);
\tif (queued)
\t\tdequeue_task(rq, p, queue_flag);
""",
"""\tprev_class = p->sched_class;
\tnext_class = __setscheduler_class(p, prio);

\t/*
\t * A class change cannot keep a still-asleep, delayed task
\t * queued in fair.  Same-class prio changes keep it delayed
\t * through the dequeue/enqueue cycle below.
\t */
\tif (prev_class != next_class && p->se.sched_delayed)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);

\tqueued = task_on_rq_queued(p);
\trunning = task_current(rq, p);
\tif (queued)
\t\tdequeue_task(rq, p, queue_flag);
""")

# 4c. __sched_setscheduler: pre-dequeue delayed only on class change
edit(CORE_C,
"""\t/* A class/prio change cannot keep a still-asleep, delayed task queued. */
\tif (p->se.sched_delayed)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);

\tqueued = task_on_rq_queued(p);
\trunning = task_current(rq, p);
\tif (queued)
\t\tdequeue_task(rq, p, queue_flags);
""",
"""\t/*
\t * A class change cannot keep a still-asleep, delayed task
\t * queued in fair.  Same-class prio changes keep it delayed
\t * through the dequeue/enqueue cycle below.
\t */
\tif (p->sched_class != __setscheduler_class(p, newprio) &&
\t    p->se.sched_delayed)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);

\tqueued = task_on_rq_queued(p);
\trunning = task_current(rq, p);
\tif (queued)
\t\tdequeue_task(rq, p, queue_flags);
""")

# 5. switched_from_fair: no stale delayed state into the new class
edit(FAIR_C,
"""static void switched_from_fair(struct rq *rq, struct task_struct *p)
{
\tdetach_task_cfs_rq(p);
}
""",
"""static void switched_from_fair(struct rq *rq, struct task_struct *p)
{
\tstruct sched_entity *se = &p->se;

\t/*
\t * rt_mutex_setprio()/__sched_setscheduler() finish a delayed
\t * dequeue before a class change, so this should not trigger.
\t * If it does, finish it here rather than leaving an orphan
\t * entity in the fair tree, and drop the EEVDF state that
\t * must not survive into the new class.
\t */
\tif (se->sched_delayed) {
\t\tif (se->on_rq)
\t\t\tdequeue_entities(rq, se,
\t\t\t\t\t DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\tse->sched_delayed = 0;
\t\tse->vlag = 0;
\t\tse->rel_deadline = 0;
\t}

\tdetach_task_cfs_rq(p);
}
""")

# 6. __sched_fork: child must not inherit sched_delayed
edit(CORE_C,
"""\tp->se.vlag\t\t\t= 0;
\tp->se.rel_deadline\t\t= 0;
\tp->se.deadline\t\t\t= 0;
\tp->se.min_deadline\t\t= 0;
""",
"""\tp->se.vlag\t\t\t= 0;
\tp->se.rel_deadline\t\t= 0;
\tp->se.sched_delayed\t\t= 0;
\tp->se.deadline\t\t\t= 0;
\tp->se.min_deadline\t\t= 0;
""")

print("eevdf_delayed_fix2: done")
