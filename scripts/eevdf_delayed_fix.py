#!/usr/bin/env python3
"""Fix delayed-dequeue state corruption in SAGA's EEVDF backport.

Run from the kernel tree root, after the SAGA eevdf-bore patch and
scripts/bore_701.py + bore_702.py have been applied.

HyperOS 4 bootloop (2026-12-20): four oopses in the delayed-dequeue
path at ~22s boot, ending in a NULL deref in __rb_erase_color via
__dequeue_entity <- requeue_delayed_entity <- enqueue_task_fair.
Root cause class: se->sched_delayed outliving the entity's place on
the runqueue tree. SAGA's backport is missing upstream pieces that
maintain the invariant "sched_delayed => on_rq and in the tree":

  1. can_migrate_task(): upstream 61b82dfb6b7e ("sched/fair: Do not
     try to migrate delayed dequeue task", Vincent Guittot, Dec
     2024). Load balancing must not detach a delayed (sleeping)
     task; detach dequeues the entity for real while sched_delayed
     stays set, and the re-attach enqueues a sleeping task still
     flagged delayed.
  2. dequeue_entity(): any real dequeue of a delayed entity
     (migration detach, affinity move, vendor hook) must finish
     the delayed dequeue and clear sched_delayed, mirroring
     mainline where a delayed entity leaving the tree always goes
     through the DEQUEUE_DELAYED finish path. Without this the
     flag survives on an entity that is no longer in the tree and
     a later requeue/pick erases a stale rb_node (NULL parent).
  3. requeue_delayed_entity(): upstream "sched/fair: Fix
     requeue_delayed_entity()" (Peter Zijlstra, Apr 2025):
     update_curr() first, enqueue_task_fair() does not, so
     update_entity_lag() otherwise uses stale avg_vruntime.
  4. enqueue_task_fair(): belt-and-braces invariant repair -- a
     delayed flag on an entity that is not on_rq is stale by
     definition; clear it instead of requeueing a non-queued
     entity.

Delayed dequeue itself stays enabled. Every edit must match
exactly once, otherwise the build stops.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_delayed_fix: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_delayed_fix: patched {path}")

FAIR_C = "kernel/sched/fair.c"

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

# 2. dequeue_entity: real dequeue of a delayed entity finishes it
edit(FAIR_C,
"""\tif (flags & DEQUEUE_DELAYED) {
\t\tSCHED_WARN_ON(!se->sched_delayed);
\t} else {
\t\tbool delay = sleep;
""",
"""\tif (flags & DEQUEUE_DELAYED) {
\t\tSCHED_WARN_ON(!se->sched_delayed);
\t} else if (se->sched_delayed) {
\t\t/*
\t\t * A delayed entity being dequeued for real (migration
\t\t * detach, affinity move, vendor hook): finish the
\t\t * delayed dequeue so sched_delayed never outlives the
\t\t * entity's place in the tree.
\t\t */
\t\tflags |= DEQUEUE_DELAYED;
\t} else {
\t\tbool delay = sleep;
""")

# 3. requeue_delayed_entity: update_curr first (upstream, Apr 2025)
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

# 4. enqueue_task_fair: clear stale delayed flag on non-queued entity
edit(FAIR_C,
"""\tfor_each_sched_entity(se) {
\t\tif (se->on_rq) {
\t\t\tif (se->sched_delayed)
\t\t\t\trequeue_delayed_entity(se);
\t\t\tbreak;
\t\t}
""",
"""\t/* sched_delayed implies on_rq; anything else is stale state. */
\tif (se->sched_delayed && !se->on_rq)
\t\tse->sched_delayed = 0;

\tfor_each_sched_entity(se) {
\t\tif (se->on_rq) {
\t\t\tif (se->sched_delayed)
\t\t\t\trequeue_delayed_entity(se);
\t\t\tbreak;
\t\t}
""")

print("eevdf_delayed_fix: done")
