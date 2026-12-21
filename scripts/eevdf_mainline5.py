#!/usr/bin/env python3
"""eevdf-mainline5: accounting leaks on top of eevdf_mainline4.py.

mainline4 boots HyperOS 4, NO freeze, but load 72->221 rising,
PSI io some 96/full 39, top 1 running/1126 sleeping, idle 56%,
iowait 406%, zram healthy, cpu0 2GHz at idle.  Three audits:

1. Loadavg: rq->nr_running is queued incl. delayed (mainline
   semantics, kept for vendor), and calc_load_fold_active()
   folds it verbatim: ~150 interruptible delayed sleepers are
   sampled full-weight every 5s.  Fix loadavg-only: subtract
   the derived delayed count (h_nr_running - h_nr_runnable)
   in calc_load_fold_active(), and the same subtraction in
   LB sum_nr_running (update_sg_lb_stats/wakeup_stats).
   rq->nr_running semantics, pick and LB structure unchanged.
   D-state delayed drops 1->0 during the delay window, back
   to 1 via nr_uninterruptible at finish; interruptible (the
   bulk) becomes exact.  cfs_h_nr_delayed() moves fair.c ->
   sched.h so loadavg.c can use it.

2. PELT runnable: __update_load_avg_cfs_rq() in pelt.c still
   passes queued h_nr_running as the runnable argument (port
   omission; upstream delayed statistics series fixed this
   to h_nr_runnable).  runnable_avg saturates with tens of
   delayed sleepers queued, corrupting EAS placement, LB and
   any cpu_util_cfs_boost consumer (Reflex/vendor), pinning
   cpu0 hot.  One-line fix to h_nr_runnable, all hierarchy
   levels (set/clear_delayed maintain it everywhere).

3. PSI phantom leak: mainline3/4 fair.c requeues a delayed
   task runnable (on-rq any-flags, R-state transit, pick
   R-delayed) while core.c quiet suppresses psi_enqueue().
   TSK_IOWAIT stays set, TSK_RUNNING clear, on a running
   task; each later sleep/wake cycle manufactures a permanent
   phantom NR_IOWAIT +1 / NR_RUNNING -1.  That is some 96 /
   full 39 with healthy zram.  Fix: every delayed->runnable
   transition performs exactly one psi_enqueue(p, true)
   (core enqueue predicate split from vendor quiet, pick
   site direct), asleep transit keeps sched_delayed and
   stays quiet both sides, __block_task() increments before
   the on_rq release (mainline order; migrated wakeup could
   decrement nr_iowait before the increment landed).
   Delayed-asleep still counts stall, as mainline: PSI
   considers those sleeping.  Not suppressed.

4. util_est/uclamp same-shape leaks: double-enqueue guard sat
   after util_est_enqueue()/uclamp_rq_inc() (permanent
   +util_est and bucket leak per hit); on-rq delayed wakeup
   requeued runnable without util_est/uclamp re-added (next
   sleep drains others).  Guard moves before accounting;
   becoming-runnable predicate shared by util_est, uclamp
   and PSI.

Success criteria (flash): load drains toward delay-off
baseline, cpu0 freq falls at idle, PSI io collapses, no
freeze.  Phantom counts on a running kernel do not heal;
reboot required to validate.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline5: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline5: patched {path}")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"
SCHED_H = "kernel/sched/sched.h"
LOADAVG_C = "kernel/sched/loadavg.c"
PELT_C = "kernel/sched/pelt.c"

_src = open(FAIR_C).read()
if "eevdf-mainline4: tick curr mismatch" not in _src or \
   "eevdf-mainline5" in _src:
    sys.exit("eevdf-mainline5: fair.c not in eevdf-mainline4 state, refusing")

# 1a. cfs_h_nr_delayed moves to sched.h (before sched_fair_runnable,
# whose queued comment the mainline port added).
edit(SCHED_H,
"""static inline bool sched_fair_runnable(struct rq *rq)
{
\t/* Queued semantics: a delayed-only rq must enter pick. */
\treturn rq->cfs.nr_running > 0;
}
""",
"""/*
 * eevdf-mainline5: derived delayed count, queued - runnable
 * (mainline v6.16).  READ_ONCE + clamp for lockless readers
 * (loadavg NO_HZ fold, LB stats).
 */
static inline unsigned int cfs_h_nr_delayed(struct rq *rq)
{
\tunsigned int queued = READ_ONCE(rq->cfs.h_nr_running);
\tunsigned int runnable = READ_ONCE(rq->cfs.h_nr_runnable);

\treturn queued > runnable ? queued - runnable : 0;
}

static inline bool sched_fair_runnable(struct rq *rq)
{
\t/* Queued semantics: a delayed-only rq must enter pick. */
\treturn rq->cfs.nr_running > 0;
}
""")

# 1b. Delete the fair.c duplicate; wake_wide caller resolves to sched.h.
edit(FAIR_C,
"""
/* Derived delayed count: queued - runnable (mainline v6.16). */
static inline unsigned int cfs_h_nr_delayed(struct rq *rq)
{
\tunsigned int queued = READ_ONCE(rq->cfs.h_nr_running);
\tunsigned int runnable = READ_ONCE(rq->cfs.h_nr_runnable);

\treturn queued > runnable ? queued - runnable : 0;
}
""",
"\n")

# 1c. Loadavg: delayed sleepers are not active load.
edit(LOADAVG_C,
"""\tnr_active = this_rq->nr_running - adjust;
\tnr_active += (int)this_rq->nr_uninterruptible;
""",
"""\tnr_active = this_rq->nr_running - adjust;
\t/* eevdf-mainline5: delayed sleepers are queued, not active. */
\tnr_active -= cfs_h_nr_delayed(this_rq);
\tnr_active += (int)this_rq->nr_uninterruptible;
""")

# 1d. LB sum_nr_running: same subtraction (delayed-only rq is idle).
edit(FAIR_C,
"""\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_runnable;

\t\tnr_running = rq->nr_running;
""",
"""\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_runnable;

\t\t/* eevdf-mainline5: delayed sleepers are not running. */
\t\tnr_running = rq->nr_running - cfs_h_nr_delayed(rq);
""")
edit(FAIR_C,
"""\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_runnable - local;

\t\tnr_running = rq->nr_running - local;
""",
"""\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_runnable - local;

\t\t/* eevdf-mainline5: local is curr, never delayed. */
\t\tnr_running = rq->nr_running - local - cfs_h_nr_delayed(rq);
""")

# 2. PELT runnable argument is h_nr_runnable, not queued.
edit(PELT_C,
"""\tif (___update_load_sum(now, &cfs_rq->avg,
\t\t\t\tscale_load_down(cfs_rq->load.weight),
\t\t\t\tcfs_rq->h_nr_running,
\t\t\t\tcfs_rq->curr != NULL)) {
""",
"""\t/* eevdf-mainline5: runnable excludes delayed sleepers. */
\tif (___update_load_sum(now, &cfs_rq->avg,
\t\t\t\tscale_load_down(cfs_rq->load.weight),
\t\t\t\tcfs_rq->h_nr_runnable,
\t\t\t\tcfs_rq->curr != NULL)) {
""")

# 4a+3. enqueue_task_fair: double-enqueue guard before accounting;
# util_est re-added exactly when a delayed task becomes runnable.
edit(FAIR_C,
"""\tif (!p->se.sched_delayed || (flags & ENQUEUE_DELAYED) ||
\t    ((flags & ENQUEUE_WAKEUP) && !se->on_rq))
\t\tutil_est_enqueue(&rq->cfs, p);
""",
"""\t/*
\t * eevdf-mainline5: already queued runnable is a double
\t * enqueue; return before util_est/uclamp accounting leaks.
\t */
\tif (se->on_rq && !se->sched_delayed)
\t\treturn;

\tif (!p->se.sched_delayed || (flags & ENQUEUE_DELAYED) ||
\t    ((flags & ENQUEUE_WAKEUP) && !se->on_rq) ||
\t    (se->on_rq && se->sched_delayed &&
\t     ((flags & ENQUEUE_WAKEUP) ||
\t      READ_ONCE(p->__state) == TASK_RUNNING)))
\t\tutil_est_enqueue(&rq->cfs, p);
""")

# 3+4b. On-rq delayed: requeue only when becoming runnable (core
# PSI/uclamp predicate matches); asleep transit keeps the flag
# and stays quiet, still no hierarchy double count.  The old
# double-enqueue guard below util_est is now redundant (moved up).
edit(FAIR_C,
"""\t/* eevdf-mainline2: already enqueued by a racing wakeup. */
\tif (se->on_rq && !se->sched_delayed)
\t\treturn;

\t/*
\t * eevdf-mainline3: wakeup of a queued delayed task is a
\t * requeue, never a second hierarchy enqueue (double count).
\t * eevdf-mainline4: same for ANY flags (activate_task /
\t * vendor migrate detach leaked h_nr counters/nr_running).
\t */
\tif (se->on_rq && se->sched_delayed) {
\t\tWARN_ONCE(1, "eevdf-mainline4: enqueue on-rq delayed %s flags=%#x, requeue\\n",
\t\t\t  p->comm, flags);
\t\trequeue_delayed_entity(se);
\t\treturn;
\t}
""",
"""\t/*
\t * eevdf-mainline3/4: on-rq delayed enqueue is never a
\t * second hierarchy enqueue (double count).  eevdf-mainline5:
\t * requeue only when becoming runnable, matching core.c
\t * PSI/uclamp; asleep transit (SAVE/RESTORE/MOVE) keeps
\t * sched_delayed so quiet stays balanced both sides.
\t */
\tif (se->on_rq && se->sched_delayed) {
\t\tif ((flags & (ENQUEUE_WAKEUP | ENQUEUE_DELAYED)) ||
\t\t    READ_ONCE(p->__state) == TASK_RUNNING) {
\t\t\tWARN_ONCE(1, "eevdf-mainline5: enqueue on-rq delayed %s flags=%#x, requeue\\n",
\t\t\t\t  p->comm, flags);
\t\t\trequeue_delayed_entity(se);
\t\t}
\t\treturn;
\t}
""")

# 3. Pick R-delayed requeue: PSI + util_est transition, exactly once.
edit(FAIR_C,
"""\t\t\tWARN_ONCE(1, "eevdf-mainline4: delayed pick of running %s, requeue runnable\\n",
\t\t\t\t  task_of(se)->comm);
\t\t\tif (cfs_rq->next == se)
\t\t\t\tcfs_rq->next = NULL;
\t\t\trequeue_delayed_entity(se);
\t\t\treturn se;
""",
"""\t\t\tWARN_ONCE(1, "eevdf-mainline5: delayed pick of running %s, requeue runnable\\n",
\t\t\t\t  task_of(se)->comm);
\t\t\tif (cfs_rq->next == se)
\t\t\t\tcfs_rq->next = NULL;
\t\t\t/* eevdf-mainline5: no core enqueue here; do PSI/util_est. */
\t\t\tutil_est_enqueue(&rq_of(cfs_rq)->cfs, task_of(se));
\t\t\tpsi_enqueue(task_of(se), true);
\t\t\trequeue_delayed_entity(se);
\t\t\treturn se;
""")

# 3+4c. Core enqueue: PSI quiet split from vendor quiet; uclamp
# predicate matches becoming-runnable; double enqueue quiet.
edit(CORE_C,
"""\t/* Only inc the delayed task which being woken up. */
\tif (p->se.sched_delayed && !(flags & ENQUEUE_DELAYED) &&
\t    !((flags & ENQUEUE_WAKEUP) && !p->se.on_rq))
\t\treturn;
""",
"""\t/*
\t * Only inc the delayed task which being woken up.
\t * eevdf-mainline5: on-rq wakeup / R-state requeue also
\t * becomes runnable; double enqueue never incs again.
\t */
\tif (p->se.on_rq && !p->se.sched_delayed &&
\t    !(flags & ENQUEUE_RESTORE))
\t\treturn;
\tif (p->se.sched_delayed && !(flags & (ENQUEUE_DELAYED | ENQUEUE_WAKEUP)) &&
\t    READ_ONCE(p->__state) != TASK_RUNNING)
\t\treturn;
""")
edit(CORE_C,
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

\tif (!(flags & ENQUEUE_NOCLOCK))
\t\tupdate_rq_clock(rq);

\tif (!(flags & ENQUEUE_RESTORE) && !quiet) {
\t\tsched_info_enqueue(rq, p);
\t\tpsi_enqueue(p, flags & ENQUEUE_WAKEUP);
\t}
""",
"""\tbool quiet;

\t/* eevdf-mainline2: delayed flag on a non-fair task is stale. */
\tif (p->se.sched_delayed && p->sched_class != &fair_sched_class &&
\t    !p->se.on_rq) {
\t\tWARN_ONCE(1, "eevdf-mainline2: stale delayed on %s enqueue\\n",
\t\t\t  p->comm);
\t\tp->se.sched_delayed = 0;
\t}
\tbool was_delayed = p->se.sched_delayed;
\tbool delayed_wakeup = was_delayed &&
\t\t((flags & (ENQUEUE_DELAYED | ENQUEUE_WAKEUP)) ||
\t\t READ_ONCE(p->__state) == TASK_RUNNING);
\tbool double_enqueue = p->se.on_rq && !was_delayed &&
\t\t\t      !(flags & ENQUEUE_RESTORE);
\tquiet = double_enqueue ||
\t\t     (was_delayed && !(flags & ENQUEUE_DELAYED) &&
\t\t      !((flags & ENQUEUE_WAKEUP) && !p->se.on_rq));

\tif (!(flags & ENQUEUE_NOCLOCK))
\t\tupdate_rq_clock(rq);

\tif (!(flags & ENQUEUE_RESTORE) && !quiet)
\t\tsched_info_enqueue(rq, p);
\t/*
\t * eevdf-mainline5: PSI transition exactly once per
\t * delayed-to-runnable, wakeup=true (false re-sets
\t * TSK_MEMSTALL and never clears TSK_IOWAIT: phantom
\t * NR_IOWAIT leak, PSI io some 96 with healthy zram).
\t */
\tif (!double_enqueue &&
\t    (!was_delayed || delayed_wakeup) &&
\t    (!(flags & ENQUEUE_RESTORE) || delayed_wakeup))
\t\tpsi_enqueue(p, delayed_wakeup || (flags & ENQUEUE_WAKEUP));
""")

# 3. __block_task: increments before on_rq release (mainline order).
edit(SCHED_H,
"""\tsmp_store_release(&p->on_rq, 0);
\tASSERT_EXCLUSIVE_WRITER(p->on_rq);
\tif (p->sched_contributes_to_load)
\t\trq->nr_uninterruptible++;

\tif (p->in_iowait) {
\t\tatomic_inc(&rq->nr_iowait);
\t\tdelayacct_blkio_start();
\t}
""",
"""\t/*
\t * eevdf-mainline5: increment before releasing on_rq; a
\t * migrated wakeup can decrement nr_iowait locklessly once
\t * on_rq=0 is visible, leaking +1 iowait forever.
\t */
\tif (p->sched_contributes_to_load)
\t\trq->nr_uninterruptible++;

\tif (p->in_iowait) {
\t\tatomic_inc(&rq->nr_iowait);
\t\tdelayacct_blkio_start();
\t}
\tsmp_store_release(&p->on_rq, 0);
\tASSERT_EXCLUSIVE_WRITER(p->on_rq);
""")

print("eevdf_mainline5: done")
