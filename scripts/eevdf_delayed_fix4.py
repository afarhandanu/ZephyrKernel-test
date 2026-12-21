#!/usr/bin/env python3
"""EEVDF delayed-dequeue fix4: run AFTER eevdf_delayed_fix3.py.

fix3 boots HyperOS 4 delayed-ON but home screen hard-freezes;
second boot load 44.69->125.11 in ~1min, 68 running, PSI cpu
some avg10=84.44 full=0, D-state normal.  Runnable pileup /
lost wakeup / pick starvation, not IO, not all-CPU spin.
delay-off is daily-safe.

Audit verdict: root is pre-existing SAGA accounting (delayed
sleepers counted in nr_running/h_nr_running, no nr_delayed
split -- KMI, separate decision), exposed post-boot; but
fix3 introduced/aggravated three scale paths, fixed here:

 1. core.c enqueue_task(): REVERT fix3 #5 quiet narrowing.
    task_on_rq_migrating() is already false at attach_tasks()
    enqueue (on_rq set QUEUED first), flags lack RESTORE, so
    every delayed migration fired PSI/sched_info/vendor
    enqueue for a sleeping task, then wakeup fired again.
    Normal wakeup already has ENQUEUE_DELAYED -> not quiet.

 2. fair.c enqueue_task_fair(): ENQUEUE_DELAYED early return
    dropped the wakeup when se->on_rq==0 (fix3 #3 cleared
    flag in requeue and returned): task R, on_rq QUEUED,
    off-tree, never picked, +1 load per hit.  Now off-tree
    delayed falls through to normal enqueue as runnable;
    requeue defensive clear reverted to WARN.
    util_est_enqueue guard balanced with fix3 #6 dequeue
    skip (same dead migrating predicate leaked util_est).

 3. fair.c pick_next_entity(): NULL must mean progress.
    Callers repick on NULL assuming a delayed entity was
    dropped; pick_eevdf() NULL with nr_running>0 (broken
    avg/accounting invariant) spun forever under rq lock
    (fix3 NULL guard turned oops into spin; fits freeze +
    pileup on spun rq, PSI full=0).  Validate vendor-hook
    and ->next entities (on_rq, same cfs_rq); on NULL fall
    back to curr/leftmost, WARN_ONCE if truly nothing
    pickable.  Clear stale cfs_rq->curr on delayed finish
    in dequeue_entity() (requeue rb-order corruption).

 4. core.c wait_task_inactive(): drop fix3 #4 force-finish
    (near-dead: match_state=0 callers never match, upstream
    b7ca5743a260 reverted Sep 2025; buys nothing, adds a
    throttled-finish entry point).

Kept from fix3: 1a/1b/1c buddy/preempt guards, 2a/2b
terminal finish, #6 BORE/util_est dequeue skip.
Not done: nr_delayed/h_nr_runnable split (KMI/layout,
separate decision).  If pileup persists, next suspects:
accounting split, then revert 2a/2b.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_delayed_fix4: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_delayed_fix4: patched {path}")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"

# 1. core enqueue_task: revert fix3 #5 quiet narrowing
edit(CORE_C,
"""\tbool quiet = p->se.sched_delayed && !(flags & ENQUEUE_DELAYED) &&
\t\t     (task_on_rq_migrating(p) || (flags & ENQUEUE_RESTORE));
""",
"""\tbool quiet = p->se.sched_delayed && !(flags & ENQUEUE_DELAYED);
""")

# 4. wait_task_inactive: drop fix3 #4 force-finish
edit(CORE_C,
"""\t\trunning = task_on_cpu(rq, p);
\t\t/*
\t\t * A delayed task is queued but asleep; finish its
\t\t * delayed dequeue instead of waiting for eligibility.
\t\t */
\t\tif (!running && task_on_rq_queued(p) && p->se.sched_delayed &&
\t\t    __task_state_match(p, match_state))
\t\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\tqueued = task_on_rq_queued(p);
""",
"""\t\trunning = task_on_cpu(rq, p);
\t\tqueued = task_on_rq_queued(p);
""")

# 2a. enqueue_task_fair: never drop ENQUEUE_DELAYED wakeup; util_est balance
edit(FAIR_C,
"""\tif (!(p->se.sched_delayed && (task_on_rq_migrating(p) || (flags & ENQUEUE_RESTORE))))
\t\tutil_est_enqueue(&rq->cfs, p);

\tif (flags & ENQUEUE_DELAYED) {
\t\trequeue_delayed_entity(se);
\t\treturn;
\t}
""",
"""\tif (!(p->se.sched_delayed && !(flags & ENQUEUE_DELAYED)))
\t\tutil_est_enqueue(&rq->cfs, p);

\tif (flags & ENQUEUE_DELAYED) {
\t\tif (se->on_rq) {
\t\t\trequeue_delayed_entity(se);
\t\t\treturn;
\t\t}
\t\t/* Off-tree delayed: enqueue as runnable, do not drop wakeup. */
\t\tse->sched_delayed = 0;
\t}
""")

# 2b. requeue_delayed_entity: revert fix3 #3 clear-and-return
edit(FAIR_C,
"""\tSCHED_WARN_ON(!se->sched_delayed);
\tif (WARN_ON_ONCE(!se->on_rq)) {
\t\tse->sched_delayed = 0;
\t\treturn;
\t}
""",
"""\tSCHED_WARN_ON(!se->sched_delayed);
\tSCHED_WARN_ON(!se->on_rq);
""")

# 3a. pick_next_entity: validate hook/next, NULL only with progress
edit(FAIR_C,
"""\ttrace_android_rvh_pick_next_entity(cfs_rq, curr, &se);
\tif (se)
\t\tgoto picked;

\t/*
\t * Enforce the "next" buddy if it is eligible.
\t */
\tif (sched_feat(NEXT_BUDDY) &&
\t    cfs_rq->next && entity_eligible(cfs_rq, cfs_rq->next)) {
\t\tse = cfs_rq->next;
\t\tgoto picked;
\t}

\tse = pick_eevdf(cfs_rq);
picked:
\tif (se && se->sched_delayed) {
""",
"""\ttrace_android_rvh_pick_next_entity(cfs_rq, curr, &se);
\tif (se && se->on_rq && cfs_rq_of(se) == cfs_rq)
\t\tgoto picked;
\tse = NULL;

\t/*
\t * Enforce the "next" buddy if it is eligible.
\t */
\tif (sched_feat(NEXT_BUDDY) && cfs_rq->next) {
\t\tif (!cfs_rq->next->on_rq)
\t\t\tcfs_rq->next = NULL;
\t\telse if (entity_eligible(cfs_rq, cfs_rq->next)) {
\t\t\tse = cfs_rq->next;
\t\t\tgoto picked;
\t\t}
\t}

\tse = pick_eevdf(cfs_rq);
\tif (!se) {
\t\t/*
\t\t * NULL means "delayed dropped, repick" to callers;
\t\t * returning it with nothing dropped spins under rq
\t\t * lock.  Fall back to curr/leftmost instead.
\t\t */
\t\tse = cfs_rq->curr;
\t\tif (!se || !se->on_rq)
\t\t\tse = __pick_first_entity(cfs_rq);
\t\tif (!se) {
\t\t\tWARN_ONCE(cfs_rq->nr_running,
\t\t\t\t  "eevdf: nr_running=%u but nothing pickable\\n",
\t\t\t\t  cfs_rq->nr_running);
\t\t\treturn NULL;
\t\t}
\t}
picked:
\tif (se->sched_delayed) {
\t\tif (cfs_rq->next == se)
\t\t\tcfs_rq->next = NULL;
""")

# 3b. dequeue_entity: clear stale curr on delayed finish
edit(FAIR_C,
"""\tif (flags & DEQUEUE_DELAYED)
\t\tfinish_delayed_dequeue_entity(se);
""",
"""\tif (flags & DEQUEUE_DELAYED) {
\t\tfinish_delayed_dequeue_entity(se);
\t\tif (cfs_rq->curr == se)
\t\t\tcfs_rq->curr = NULL;
\t}
""")

print("eevdf_delayed_fix4: done")
