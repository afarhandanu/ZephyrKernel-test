#!/usr/bin/env python3
"""eevdf-mainline4: freeze-pileup fix on top of eevdf_mainline3.py.

mainline3 boots HyperOS 4, then load 41->139 freeze pileup
(delay-off safe, MistOS without vendor hooks ok).  Two audits
converged on vendor-shaped paths mainline does not have:

1. replace_next_task_fair non-simple site only checked
   !delayed && queued: a vendor p != task_of(se) was returned
   while put_prev_set_next installed the OLD se curr chain.
   update_curr() then charges se, p's vruntime stays frozen,
   p hogs / is repicked, everyone else piles up runnable.
   Class/rq/throttled/state were unchecked there.  Simple site:
   repick p/se mismatch, and repick=1 with p=NULL walked a
   stale se into done.  Fix: both sites enforce p == task_of(se)
   (discard to task_of(se), WARN_ONCE comms) / repick only a
   fully validated p (fair class, this rq, queued, no delayed
   or off-rq ancestor, unthrottled hierarchy, TASK_RUNNING),
   se = &p->se, install the set_next chain.  The v2 and
   before_pick vendor sites get the same validation helper.

2. enqueue_task_fair: a non-WAKEUP enqueue of an on-rq delayed
   task (activate_task / vendor migrate detach) fell into the
   hierarchy loops: requeue at the leaf break, then the second
   loop double-counted h_nr counters/add_nr_running (leak).  Fix:
   on_rq && delayed with ANY flags is a requeue + return.
   R + delayed transit enqueue was counted not-runnable
   (h_nr_runnable = 0, quiet, no kick): a TASK_RUNNING delayed
   task is reconciled as runnable regardless of flags.

3. set_next_entity is EXPORT_SYMBOL_GPL and unguarded: refuse
   a delayed se or a cfs_rq that is not cfs_rq_of(se)
   (WARN_ONCE).  Internal callers always pass cfs_rq_of(se)
   (put_prev_set_next's final call by is_same_group
   construction) with a non-delayed chain, so they are
   unaffected.

4. pick_next_entity delayed-finish __block_task()'d a task
   whose state is TASK_RUNNING (wakeup raced the finish):
   lost wakeup.  Requeue it runnable and pick it instead.

5. task_tick_fair: rq->curr fair but leaf cfs_rq->curr !=
   &curr->se means update_curr() charges another entity
   (the rank-1 hog shape).  WARN_ONCE diagnostics +
   resched_curr() so the next pick reinstalls the chain.

No policy change; guards only reject/reconcile states the
mainline representation invariant already forbids.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline4: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline4: patched {path}")

FAIR_C = "kernel/sched/fair.c"

_src = open(FAIR_C).read()
if "eevdf-mainline3: pick_next no progress" not in _src or \
   "eevdf-mainline4" in _src:
    sys.exit("eevdf_mainline4: fair.c not in eevdf-mainline3 state, refusing")

# 1. Vendor-pick validation helper (after throttled_hierarchy decl).
edit(FAIR_C,
"""static inline int throttled_hierarchy(struct cfs_rq *cfs_rq);
""",
"""static inline int throttled_hierarchy(struct cfs_rq *cfs_rq);

/*
 * eevdf-mainline4: a vendor-supplied pick is only usable if it
 * is a runnable fair task queued on this rq with a live,
 * non-delayed, unthrottled entity chain.  Anything else must
 * be discarded, never installed as curr (see header).
 */
static bool eevdf_mainline4_vendor_ok(struct rq *rq,
				      struct task_struct *p)
{
\tstruct sched_entity *se;

\tif (!p || p->sched_class != &fair_sched_class ||
\t    task_rq(p) != rq || !task_on_rq_queued(p) ||
\t    READ_ONCE(p->__state) != TASK_RUNNING)
\t\treturn false;

\tse = &p->se;
\tfor_each_sched_entity(se) {
\t\tif (se->sched_delayed || !se->on_rq)
\t\t\treturn false;
\t}

\treturn !throttled_hierarchy(cfs_rq_of(&p->se));
}
""")

# 3. set_next_entity: refuse delayed / wrong cfs_rq.
edit(FAIR_C,
"""void set_next_entity(struct cfs_rq *cfs_rq, struct sched_entity *se)
{
\t/* eevdf-mainline2: orphan-curr detector. */
""",
"""void set_next_entity(struct cfs_rq *cfs_rq, struct sched_entity *se)
{
\t/*
\t * eevdf-mainline4: exported and vendor-callable; a delayed
\t * entity or a foreign cfs_rq must never become curr.
\t * Internal callers pass cfs_rq_of(se), non-delayed.
\t */
\tif (se->sched_delayed || cfs_rq_of(se) != cfs_rq) {
\t\tWARN_ONCE(1, "eevdf-mainline4: set_next_entity refused delayed=%d wrong_cfs_rq=%d\\n",
\t\t\t  se->sched_delayed, cfs_rq_of(se) != cfs_rq);
\t\treturn;
\t}

\t/* eevdf-mainline2: orphan-curr detector. */
""")

# 4. pick_next_entity: never __block_task a TASK_RUNNING task.
edit(FAIR_C,
"""static int dequeue_entities(struct rq *rq, struct sched_entity *se, int flags);
""",
"""static int dequeue_entities(struct rq *rq, struct sched_entity *se, int flags);
static void requeue_delayed_entity(struct sched_entity *se);
""")
edit(FAIR_C,
"""picked:
\tif (se->sched_delayed) {
\t\tif (cfs_rq->next == se)
\t\t\tcfs_rq->next = NULL;
\t\tdequeue_entities(rq_of(cfs_rq), se, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\t/* Must not reference @se again, see __block_task(). */
\t\treturn NULL;
\t}
\treturn se;
""",
"""picked:
\tif (se->sched_delayed) {
\t\t/*
\t\t * eevdf-mainline4: state R means a wakeup raced the
\t\t * delayed finish; __block_task() would lose it.
\t\t * Requeue runnable and pick it instead.
\t\t */
\t\tif (entity_is_task(se) && task_on_rq_queued(task_of(se)) &&
\t\t    READ_ONCE(task_of(se)->__state) == TASK_RUNNING) {
\t\t\tWARN_ONCE(1, "eevdf-mainline4: delayed pick of running %s, requeue runnable\\n",
\t\t\t\t  task_of(se)->comm);
\t\t\tif (cfs_rq->next == se)
\t\t\t\tcfs_rq->next = NULL;
\t\t\trequeue_delayed_entity(se);
\t\t\treturn se;
\t\t}
\t\tif (cfs_rq->next == se)
\t\t\tcfs_rq->next = NULL;
\t\tdequeue_entities(rq_of(cfs_rq), se, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\t/* Must not reference @se again, see __block_task(). */
\t\treturn NULL;
\t}
\treturn se;
""")

# 2b. R + delayed transit enqueue counts runnable, any flags.
edit(FAIR_C,
"""\t} else if (se->sched_delayed && !se->on_rq &&
\t\t   (flags & ENQUEUE_WAKEUP)) {
\t\t/* Wakeup of a transit-delayed task: same fallthrough. */
\t\tclear_delayed_at_end = true;
\t}
""",
"""\t} else if (se->sched_delayed && !se->on_rq &&
\t\t   ((flags & ENQUEUE_WAKEUP) ||
\t\t    READ_ONCE(p->__state) == TASK_RUNNING)) {
\t\t/*
\t\t * Wakeup of a transit-delayed task: same fallthrough.
\t\t * eevdf-mainline4: TASK_RUNNING is never counted
\t\t * not-runnable (quiet transit enqueue, lost kick).
\t\t */
\t\tclear_delayed_at_end = true;
\t}
""")

# 2a. on_rq && delayed, any flags: requeue + return, no recount.
edit(FAIR_C,
"""\t/*
\t * eevdf-mainline3: wakeup of a queued delayed task is a
\t * requeue, never a second hierarchy enqueue (double count).
\t */
\tif (se->on_rq && se->sched_delayed && (flags & ENQUEUE_WAKEUP)) {
\t\trequeue_delayed_entity(se);
\t\treturn;
\t}
""",
"""\t/*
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
""")

# 1a. before_pick v2: same validation helper.
edit(FAIR_C,
"""\ttrace_android_rvh_before_pick_task_fair_v2(rq, &p, &se, prev, rf);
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
""",
"""\ttrace_android_rvh_before_pick_task_fair_v2(rq, &p, &se, prev, rf);
\t/* eevdf-mainline2: vendor se is untrusted; derive it from p. */
\tse = NULL;
\t/* eevdf-mainline4: full vendor validation (see header). */
\tif (!eevdf_mainline4_vendor_ok(rq, p))
\t\tp = NULL;
\tif (p)
\t\tse = &p->se;
""")

# 1b. before_pick + replace (non-simple): p must be task_of(se).
edit(FAIR_C,
"""\ttrace_android_rvh_before_pick_task_fair(rq, &p, prev, rf);
\tif (p && (p != task_of(se) || p->se.sched_delayed ||
\t\t  !task_on_rq_queued(p)))
\t\tp = NULL;
\tif (!p) {
\t\tp = task_of(se);
\t\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, false, prev);
\t\tif (!p || p->se.sched_delayed || !task_on_rq_queued(p))
\t\t\tp = task_of(se);
\t}
""",
"""\ttrace_android_rvh_before_pick_task_fair(rq, &p, prev, rf);
\tif (p && (p != task_of(se) || !eevdf_mainline4_vendor_ok(rq, p)))
\t\tp = NULL;
\tif (!p) {
\t\tp = task_of(se);
\t\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, false, prev);
\t\t/*
\t\t * eevdf-mainline4: put_prev_set_next installs se's
\t\t * chain, so p MUST be task_of(se).  A different p
\t\t * runs with se charged by update_curr(): p's
\t\t * vruntime freezes, it hogs/repicks, others pile.
\t\t */
\t\tif (!p || p != task_of(se) ||
\t\t    !eevdf_mainline4_vendor_ok(rq, p)) {
\t\t\tif (p && p != task_of(se))
\t\t\t\tWARN_ONCE(1, "eevdf-mainline4: replace_next mismatch p=%s se_task=%s, discard p\\n",
\t\t\t\t\t  p->comm, task_of(se)->comm);
\t\t\tp = task_of(se);
\t\t}
\t}
""")

# 1c. Simple replace: repick only a validated p, se = &p->se.
edit(FAIR_C,
"""\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, true, prev);
\tif (p && (p->sched_class != &fair_sched_class || task_rq(p) != rq ||
\t\t  p->se.sched_delayed || !task_on_rq_queued(p))) {
\t\tp = NULL;
\t\trepick = false;
\t}
\tif (repick && p)
\t\tse = &p->se;
\tif (repick) {
\t\t/* eevdf-mainline3: curr chain must be installed. */
\t\tfor_each_sched_entity(se)
\t\t\tset_next_entity(cfs_rq_of(se), se);
\t\tgoto done;
\t}
""",
"""\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, true, prev);
\t/*
\t * eevdf-mainline4: repick only a fully validated p, with
\t * se derived from p.  repick with p NULL/invalid must fall
\t * through to the normal pick, never walk a stale se.
\t */
\tif (repick && eevdf_mainline4_vendor_ok(rq, p)) {
\t\tif (se && se != &p->se)
\t\t\tWARN_ONCE(1, "eevdf-mainline4: simple repick se mismatch p=%s, se=&p->se\\n",
\t\t\t\t  p->comm);
\t\tse = &p->se;
\t\t/* eevdf-mainline3: curr chain must be installed. */
\t\tfor_each_sched_entity(se)
\t\t\tset_next_entity(cfs_rq_of(se), se);
\t\tgoto done;
\t}
\tif (repick) {
\t\tWARN_ONCE(1, "eevdf-mainline4: simple repick invalid p=%s, normal pick\\n",
\t\t\t  p ? p->comm : "(null)");
\t\trepick = false;
\t\tp = NULL;
\t\tse = NULL;
\t}
""")

# 5. task_tick_fair curr-mismatch diagnostics + resched.
edit(FAIR_C,
"""static void task_tick_fair(struct rq *rq, struct task_struct *curr, int queued)
{
\tstruct cfs_rq *cfs_rq;
\tstruct sched_entity *se = &curr->se;
""",
"""static void task_tick_fair(struct rq *rq, struct task_struct *curr, int queued)
{
\tstruct cfs_rq *cfs_rq;
\tstruct sched_entity *se = &curr->se;

\t/*
\t * eevdf-mainline4: rq curr is fair but leaf cfs curr is
\t * another entity: entity_tick/update_curr charges that
\t * entity while curr runs uncharged (hog + pileup).
\t * Reschedule so the next pick reinstalls curr's chain.
\t */
\tif (curr->sched_class == &fair_sched_class &&
\t    cfs_rq_of(se)->curr != se) {
\t\tWARN_ONCE(1, "eevdf-mainline4: tick curr mismatch cpu=%d curr=%s cfs_curr=%p se=%p nr=%u curr_delayed=%d\\n",
\t\t\t  cpu_of(rq), curr->comm, cfs_rq_of(se)->curr, se,
\t\t\t  rq->cfs.nr_running, se->sched_delayed);
\t\tresched_curr(rq);
\t}
""")

print("eevdf_mainline4: done")
