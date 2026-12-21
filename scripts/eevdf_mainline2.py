#!/usr/bin/env python3
"""eevdf-mainline2: bootloop fix on top of eevdf_mainline_delayed.py.

Ramoops (20261221_0249 eevdf-mainline, HyperOS 4): normal boot to
~10s, no oops/WARNING, then rcu_exp_gp_kthr FIFO RT-throttled
spinning CPU0 15s->35s+, expedited GP never completes: a CPU is
stuck with rq lock held / IRQs off, or its QS task is lost.

Audit findings fixed here:
1. pick_next_entity() F4 fallback can return NULL having dropped
   nothing (empty group child under a live group entity); every
   caller repicks unconditionally under rq lock: silent spin.
   Progress guard in all three repick loops: if a NULL pick did
   not change root queued counters, WARN and escape to idle.
2. Vendor pick validation incomplete: se unchecked, ancestor
   delayed unchecked, p/se mismatch installs stale curr chain.
   Force se=&p->se, require fair class, this rq, no delayed
   ancestor; discard vendor p that is not task_of(se).
3. Force-finish/pre-dequeue sites acted on sched_delayed alone:
   delayed+migrating/off-tree/RT double-dequeues and clobbers
   on_rq. Guard to fair+queued+se.on_rq; clear stale off-tree
   flag instead of dequeuing. wait_task_inactive unconditional
   force-finish dropped (fix4 shape, upstream reverted it).
4. Core dequeue shim class-blind: RT+delayed never __block_task.
   Non-fair delayed is stale: clear + return true. Enqueue side
   same for off-tree flag.
5. switched_from_fair finish ran after new-class enqueue and
   __block_task'd a live RT task. Remove finish, keep WARN.
6. enqueue_task_fair double-enqueue guard (racing wakeup during
   migration transit double-counted hierarchy + nr_running).
7. Group entities no longer delay (entity_is_task gate back, as
   SAGA/fix5 which booted): group-delay state root nr_running=1
   with empty leaf is what feeds finding 1 on this vendor tree.
   Accounting stays correct; set/clear_delayed group paths dead.
8. set_next_entity/put_prev_entity mainline WARN diagnostics.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline2: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline2: patched {path}")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"

_src = open(FAIR_C).read()
if "set_delayed" not in _src or "eevdf-mainline2" in _src:
    sys.exit("eevdf_mainline2: fair.c not in eevdf-mainline state, refusing")

# 7. Group entities do not delay.
edit(FAIR_C,
"""\t\tif (sysctl_sched_delay_dequeue && delay &&
\t\t    !entity_eligible(cfs_rq, se)) {
""",
"""\t\t/* eevdf-mainline2: group entities do not delay (see header). */
\t\tif (sysctl_sched_delay_dequeue && delay && entity_is_task(se) &&
\t\t    !entity_eligible(cfs_rq, se)) {
""")

# 8. Curr diagnostics (mainline WARN_ON_ONCE forms).
edit(FAIR_C,
"""void set_next_entity(struct cfs_rq *cfs_rq, struct sched_entity *se)
{
\tclear_buddies(cfs_rq, se);
""",
"""void set_next_entity(struct cfs_rq *cfs_rq, struct sched_entity *se)
{
\t/* eevdf-mainline2: orphan-curr detector. */
\tSCHED_WARN_ON(cfs_rq->curr && cfs_rq->curr != se);
\tclear_buddies(cfs_rq, se);
""")
edit(FAIR_C,
"""\tif (prev->on_rq) {
\t\tupdate_stats_wait_start_fair(cfs_rq, prev);
""",
"""\tSCHED_WARN_ON(cfs_rq->curr && cfs_rq->curr != prev);
\tif (prev->on_rq) {
\t\tupdate_stats_wait_start_fair(cfs_rq, prev);
""")

# 6. Double-enqueue guard.
edit(FAIR_C,
"""\tif (task_new && se->sched_delayed && !clear_delayed_at_end)
\t\th_nr_runnable = 0;
""",
"""\tif (task_new && se->sched_delayed && !clear_delayed_at_end)
\t\th_nr_runnable = 0;

\t/* eevdf-mainline2: already enqueued by a racing wakeup. */
\tif (se->on_rq && !se->sched_delayed)
\t\treturn;
""")

# 1a. pick_task_fair progress guard.
edit(FAIR_C,
"""static struct task_struct *pick_task_fair(struct rq *rq)
{
\tstruct sched_entity *se;
\tstruct cfs_rq *cfs_rq;

again:
\tcfs_rq = &rq->cfs;
\tif (!cfs_rq->nr_running)
\t\treturn NULL;
""",
"""static struct task_struct *pick_task_fair(struct rq *rq)
{
\tstruct sched_entity *se;
\tstruct cfs_rq *cfs_rq;
\tunsigned int queued;

again:
\tcfs_rq = &rq->cfs;
\tif (!cfs_rq->nr_running)
\t\treturn NULL;
\t/* eevdf-mainline2: NULL pick must drop something (progress). */
\tqueued = cfs_rq->nr_running + cfs_rq->h_nr_running;
""")
edit(FAIR_C,
"""\t\tse = pick_next_entity(cfs_rq, curr);
\t\tif (!se)
\t\t\tgoto again;
\t\tcfs_rq = group_cfs_rq(se);
\t} while (cfs_rq);

\treturn task_of(se);
""",
"""\t\tse = pick_next_entity(cfs_rq, curr);
\t\tif (!se) {
\t\t\tif (rq->cfs.nr_running + rq->cfs.h_nr_running == queued) {
\t\t\t\tWARN_ONCE(1, "eevdf-mainline2: pick_task no progress nr=%u h=%u\\n",
\t\t\t\t\t  rq->cfs.nr_running, rq->cfs.h_nr_running);
\t\t\t\treturn NULL;
\t\t\t}
\t\t\tgoto again;
\t\t}
\t\tcfs_rq = group_cfs_rq(se);
\t} while (cfs_rq);

\treturn task_of(se);
""")

# 2+1b. pick_next_task_fair vendor validation + progress guard.
edit(FAIR_C,
"""\tint new_tasks;
\tbool repick = false;

\ttrace_android_rvh_before_pick_task_fair_v2(rq, &p, &se, prev, rf);
\tif (p && (p->se.sched_delayed || !task_on_rq_queued(p))) {
\t\tp = NULL;
\t\tse = NULL;
\t}
again:
\t/* A delayed entity may have been dropped: restart from the root. */
\tcfs_rq = &rq->cfs;
\tif (!sched_fair_runnable(rq))
\t\tgoto idle;
""",
"""\tint new_tasks;
\tbool repick = false;
\tunsigned int queued;

\ttrace_android_rvh_before_pick_task_fair_v2(rq, &p, &se, prev, rf);
\t/* eevdf-mainline2: vendor se is untrusted; derive it from p. */
\tse = NULL;
\tif (p && (p->sched_class != &fair_sched_class || task_rq(p) != rq ||
\t\t  p->se.sched_delayed || !task_on_rq_queued(p) ||
\t\t  throttled_hierarchy(cfs_rq_of(&p->se))))
\t\tp = NULL;
\tif (p) {
\t\tstruct sched_entity *pse;

\t\tpse = &p->se;
\t\tfor_each_sched_entity(pse) {
\t\t\tif (pse->sched_delayed) {
\t\t\t\tp = NULL;
\t\t\t\tbreak;
\t\t\t}
\t\t}
\t\tif (p)
\t\t\tse = &p->se;
\t}
again:
\t/* A delayed entity may have been dropped: restart from the root. */
\tcfs_rq = &rq->cfs;
\tif (!sched_fair_runnable(rq))
\t\tgoto idle;
\tqueued = cfs_rq->nr_running + cfs_rq->h_nr_running;
""")
edit(FAIR_C,
"""\t\tse = pick_next_entity(cfs_rq, curr);
\t\tif (!se)
\t\t\tgoto again;
\t\tcfs_rq = group_cfs_rq(se);
\t} while (cfs_rq);

\ttrace_android_rvh_before_pick_task_fair(rq, &p, prev, rf);
\tif (p && (p->se.sched_delayed || !task_on_rq_queued(p)))
\t\tp = NULL;
""",
"""\t\tse = pick_next_entity(cfs_rq, curr);
\t\tif (!se) {
\t\t\tif (rq->cfs.nr_running + rq->cfs.h_nr_running == queued) {
\t\t\t\tWARN_ONCE(1, "eevdf-mainline2: pick_next no progress nr=%u h=%u\\n",
\t\t\t\t\t  rq->cfs.nr_running, rq->cfs.h_nr_running);
\t\t\t\tgoto idle;
\t\t\t}
\t\t\tgoto again;
\t\t}
\t\tcfs_rq = group_cfs_rq(se);
\t} while (cfs_rq);

\ttrace_android_rvh_before_pick_task_fair(rq, &p, prev, rf);
\tif (p && (p != task_of(se) || p->se.sched_delayed ||
\t\t  !task_on_rq_queued(p)))
\t\tp = NULL;
""")
edit(FAIR_C,
"""\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, true, prev);
\tif (p && (p->se.sched_delayed || !task_on_rq_queued(p))) {
\t\tp = NULL;
\t\trepick = false;
\t}
""",
"""\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, true, prev);
\tif (p && (p->sched_class != &fair_sched_class || task_rq(p) != rq ||
\t\t  p->se.sched_delayed || !task_on_rq_queued(p))) {
\t\tp = NULL;
\t\trepick = false;
\t}
\tif (repick && p)
\t\tse = &p->se;
""")
edit(FAIR_C,
"""\tfor (;;) {
\t\tcfs_rq = &rq->cfs;
\t\tif (unlikely(!cfs_rq->nr_running))
\t\t\treturn pick_next_task_idle(rq);

\t\tdo {
\t\t\tse = pick_next_entity(cfs_rq, NULL);
\t\t\tif (unlikely(!se))
\t\t\t\tbreak;
\t\t\tcfs_rq = group_cfs_rq(se);
\t\t} while (cfs_rq);

\t\tif (likely(se))
\t\t\tbreak;
\t}
""",
"""\tfor (;;) {
\t\tcfs_rq = &rq->cfs;
\t\tif (unlikely(!cfs_rq->nr_running))
\t\t\treturn pick_next_task_idle(rq);
\t\tqueued = cfs_rq->nr_running + cfs_rq->h_nr_running;

\t\tdo {
\t\t\tse = pick_next_entity(cfs_rq, NULL);
\t\t\tif (unlikely(!se))
\t\t\t\tbreak;
\t\t\tcfs_rq = group_cfs_rq(se);
\t\t} while (cfs_rq);

\t\tif (likely(se))
\t\t\tbreak;
\t\tif (rq->cfs.nr_running + rq->cfs.h_nr_running == queued) {
\t\t\tWARN_ONCE(1, "eevdf-mainline2: simple pick no progress nr=%u h=%u\\n",
\t\t\t\t  rq->cfs.nr_running, rq->cfs.h_nr_running);
\t\t\treturn pick_next_task_idle(rq);
\t\t}
\t}
""")

# 5. switched_from_fair: no finish after new-class enqueue.
edit(FAIR_C,
"""\tif (se->sched_delayed) {
\t\tif (se->on_rq)
\t\t\tdequeue_entities(rq, se,
\t\t\t\t\t DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\tse->sched_delayed = 0;
\t\tse->vlag = 0;
\t\tse->rel_deadline = 0;
\t}
""",
"""\t/* eevdf-mainline2: pre-dequeue owns the finish; never here. */
\tSCHED_WARN_ON(se->sched_delayed);
\tif (se->sched_delayed && !se->on_rq) {
\t\tse->sched_delayed = 0;
\t\tse->vlag = 0;
\t\tse->rel_deadline = 0;
\t}
""")

# 4. Core shim: non-fair delayed is stale.
edit(CORE_C,
"""\tbool quiet = p->se.sched_delayed && !(flags & ENQUEUE_DELAYED) &&
\t\t     !((flags & ENQUEUE_WAKEUP) && !p->se.on_rq);
""",
"""\tbool quiet;

\t/* eevdf-mainline2: delayed flag on a non-fair task is stale. */
\tif (p->se.sched_delayed && p->sched_class != &fair_sched_class &&
\t    !p->se.on_rq) {
\t\tWARN_ONCE(1, "eevdf-mainline2: stale delayed on %s enqueue\\n",
\t\t\t  p->comm);
\t\tp->se.sched_delayed = 0;
\t}
\tquiet = p->se.sched_delayed && !(flags & ENQUEUE_DELAYED) &&
\t\t!((flags & ENQUEUE_WAKEUP) && !p->se.on_rq);
""")
edit(CORE_C,
"""\tp->sched_class->dequeue_task(rq, p, flags);
\tif (!quiet)
\t\ttrace_android_rvh_after_dequeue_task(rq, p, flags);

\treturn !p->se.sched_delayed;
""",
"""\tp->sched_class->dequeue_task(rq, p, flags);
\tif (!quiet)
\t\ttrace_android_rvh_after_dequeue_task(rq, p, flags);

\t/* eevdf-mainline2: non-fair must always reach __block_task(). */
\tif (p->se.sched_delayed && p->sched_class != &fair_sched_class) {
\t\tWARN_ONCE(1, "eevdf-mainline2: stale delayed on %s dequeue\\n",
\t\t\t  p->comm);
\t\tp->se.sched_delayed = 0;
\t}
\treturn !p->se.sched_delayed;
""")

# 3. Guard force-finish sites; drop wait_task_inactive finish.
edit(CORE_C,
"""\t\t/*
\t\t * If task is sched_delayed, force dequeue it, to avoid always
\t\t * hitting the tick timeout in the queued case.
\t\t */
\t\tif (p->se.sched_delayed)
\t\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
""",
"""\t\t/* eevdf-mainline2: no unconditional force-finish here. */
""")
edit(CORE_C,
"""\tif (prev_class != next_class && p->se.sched_delayed)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);
""",
"""\tif (prev_class != next_class && p->se.sched_delayed &&
\t    prev_class == &fair_sched_class && task_on_rq_queued(p) &&
\t    p->se.on_rq)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);
\telse if (prev_class != next_class && p->se.sched_delayed &&
\t\t !task_on_rq_migrating(p) && !p->se.on_rq)
\t\tp->se.sched_delayed = 0;
""")
edit(CORE_C,
"""\tif (p->sched_class != __setscheduler_class(p, newprio) &&
\t    p->se.sched_delayed)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);
""",
"""\tif (p->sched_class != __setscheduler_class(p, newprio) &&
\t    p->se.sched_delayed && p->sched_class == &fair_sched_class &&
\t    task_on_rq_queued(p) && p->se.on_rq)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);
\telse if (p->sched_class != __setscheduler_class(p, newprio) &&
\t\t p->se.sched_delayed && !task_on_rq_migrating(p) &&
\t\t !p->se.on_rq)
\t\tp->se.sched_delayed = 0;
""")

print("eevdf_mainline2: done")
