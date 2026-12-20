#!/usr/bin/env python3
"""EEVDF delayed-dequeue fix3: run AFTER eevdf_delayed_fix2.py.

fix2 reaches bootanimation on HyperOS 4 then returns to splash;
delay-off (sched_delay_dequeue=0) boots, so the remaining bug is
in delayed-dequeue machinery.  Audit vs mainline found:

 1. fair.c pick_next_entity(): NEXT_BUDDY path returned
    cfs_rq->next with only SCHED_WARN_ON(!sched_delayed).  A
    delayed entity can become ->next via check_preempt_wakeup()
    (same-class PI/nice check_preempt_curr after fix2 edit 4,
    attach_tasks after migrate_load detach) or yield_to_task_fair.
    Once eligible it was picked and RUN while asleep.  Route it
    through the delayed finish, guard set_next_buddy() itself,
    bail check_preempt_wakeup() for a delayed pse, and add
    mainline's NULL guard on pick_eevdf() result
    (f12e148892ed/493afbd187c4 invariants).

 2. fair.c dequeue_entity()/dequeue_entities(): finish flag on
    TERMINAL dequeue.  fix1 #2 finished on any real dequeue and
    broke SAVE/MOVE/migration transit (flag must survive, task
    still asleep); fix2 dropped it entirely, so deactivate_task
    (SLEEP|SPECIAL, on_rq pre-zeroed), forced affinity/cpuset
    terminal dequeues left sched_delayed=1 off-tree: later wakeup
    enqueues runnable-but-flagged, next pick blocks a runnable
    task or requeue rb-erases a stale node (original crash).
    Distinguish: SLEEP|SPECIAL without SAVE|MOVE is terminal ->
    treat as DEQUEUE_DELAYED (finish + __block_task tail).
    Transit (SAVE/MOVE, detach_task/move_queued_task NOCLOCK
    without SLEEP) keeps the flag, as mainline intends.

 3. fair.c requeue_delayed_entity(): defensive !on_rq clear
    instead of rb-erasing an erased node (crash signature).

 4. core.c wait_task_inactive(): force-finish a delayed task
    (upstream b7ca5743a260; safe here because fix2's throttled
    __block_task e67e3e738f08 is already in).  Without it
    ptrace/exit waiters stall until eligibility pick.

 5. core.c enqueue_task(): quiet (PSI/sched_info/vendor skip)
    only for true transit (migrating/RESTORE).  Normal wakeup
    enqueue that requeues a delayed entity in fair must tell
    PSI, else PSI stays dequeued for a runnable task
    (f5aaff7bfa11 class).

 6. fair.c dequeue_task_fair(): BORE sleep accounting and
    util_est_dequeue must not re-run for an already-delayed
    task (double burst penalty / util_est drift,
    729288bc6856 class).

Not done: nr_delayed/h_nr_runnable accounting.  Naive field in
cfs_rq/rq/sched_entity breaks vendor KMI: genksyms expands types
transitively from exports (runqueues, wake_up_process reach
cfs_rq/rq; sched_entity embedded in task_struct, all 4 KABI
slots consumed), and cfs_rq growth shifts rq fields vendor
modules dereference.  Safe routes need pahole-verified hole
reuse hidden from genksyms, or mainline's coherent
queued/runnable counter split touching every h_nr_running
consumer -- separate decision, not a boot fix.  Accounting
here stays SAGA's: delayed counted in nr_running/h_nr_running,
excluded from PSI/uclamp/util_est/PELT-runnable.
bbce3de72be5 (slice U64_MAX) N/A: no min_slice propagation in
SAGA.  66951e4860d3/9b5ce1a37e90 group-delayed paths are dead
code here (group entities never delayed).
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_delayed_fix3: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_delayed_fix3: patched {path}")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"

# 1a. set_next_buddy: never nominate a delayed entity
edit(FAIR_C,
"""static void set_next_buddy(struct sched_entity *se)
{
\tfor_each_sched_entity(se) {
""",
"""static void set_next_buddy(struct sched_entity *se)
{
\t/* A delayed entity is asleep; it must never become ->next. */
\tif (se->sched_delayed)
\t\treturn;

\tfor_each_sched_entity(se) {
""")

# 1b. pick_next_entity: NEXT_BUDDY through delayed finish + NULL guard
edit(FAIR_C,
"""\tif (sched_feat(NEXT_BUDDY) &&
\t    cfs_rq->next && entity_eligible(cfs_rq, cfs_rq->next)) {
\t\t/* ->next will never be delayed */
\t\tSCHED_WARN_ON(cfs_rq->next->sched_delayed);
\t\treturn cfs_rq->next;
\t}

\tse = pick_eevdf(cfs_rq);
picked:
\tif (se->sched_delayed) {
""",
"""\tif (sched_feat(NEXT_BUDDY) &&
\t    cfs_rq->next && entity_eligible(cfs_rq, cfs_rq->next)) {
\t\tse = cfs_rq->next;
\t\tgoto picked;
\t}

\tse = pick_eevdf(cfs_rq);
picked:
\tif (se && se->sched_delayed) {
""")

# 1c. check_preempt_wakeup: a delayed pse is asleep, no preempt/buddy
edit(FAIR_C,
"""\tif (unlikely(throttled_hierarchy(cfs_rq_of(pse))))
\t\treturn;

\tif (sched_feat(NEXT_BUDDY) && !(wake_flags & WF_FORK)) {
""",
"""\tif (unlikely(throttled_hierarchy(cfs_rq_of(pse))))
\t\treturn;

\t/* Still delayed == still asleep (PI/nice check_preempt_curr). */
\tif (pse->sched_delayed)
\t\treturn;

\tif (sched_feat(NEXT_BUDDY) && !(wake_flags & WF_FORK)) {
""")

# 2a. dequeue_entities: terminal dequeue of delayed task blocks it
edit(FAIR_C,
"""\tbool was_sched_idle = sched_idle_rq(rq);
\tbool task_sleep = flags & DEQUEUE_SLEEP;
\tbool task_delayed = flags & DEQUEUE_DELAYED;
""",
"""\tbool was_sched_idle = sched_idle_rq(rq);
\tbool task_sleep = flags & DEQUEUE_SLEEP;
\tbool task_delayed = flags & DEQUEUE_DELAYED;

\t/*
\t * Terminal dequeue (SLEEP/SPECIAL, not SAVE/MOVE transit) of
\t * an already-delayed task finishes the delayed dequeue:
\t * __block_task() tail must run or p->on_rq stays queued.
\t */
\tif (!task_delayed && entity_is_task(se) && se->sched_delayed &&
\t    (flags & (DEQUEUE_SLEEP | DEQUEUE_SPECIAL)) &&
\t    !(flags & (DEQUEUE_SAVE | DEQUEUE_MOVE)))
\t\ttask_delayed = true;
""")

# 2b. dequeue_entity: same distinction at entity level
edit(FAIR_C,
"""\tif (flags & DEQUEUE_DELAYED) {
\t\tSCHED_WARN_ON(!se->sched_delayed);
\t} else {
""",
"""\tif (se->sched_delayed && !(flags & DEQUEUE_DELAYED) &&
\t    (flags & (DEQUEUE_SLEEP | DEQUEUE_SPECIAL)) &&
\t    !(flags & (DEQUEUE_SAVE | DEQUEUE_MOVE))) {
\t\t/* Terminal dequeue: finish delayed, do not leave flag. */
\t\tflags |= DEQUEUE_DELAYED;
\t}

\tif (flags & DEQUEUE_DELAYED) {
\t\tSCHED_WARN_ON(!se->sched_delayed);
\t} else {
""")

# 3. requeue_delayed_entity: never rb-erase an off-tree entity
edit(FAIR_C,
"""\tSCHED_WARN_ON(!se->sched_delayed);
\tSCHED_WARN_ON(!se->on_rq);

\tupdate_curr(cfs_rq);
""",
"""\tSCHED_WARN_ON(!se->sched_delayed);
\tif (WARN_ON_ONCE(!se->on_rq)) {
\t\tse->sched_delayed = 0;
\t\treturn;
\t}

\tupdate_curr(cfs_rq);
""")

# 6. dequeue_task_fair: no double BORE/util_est on already-delayed
edit(FAIR_C,
"""\tif (!(was_delayed && (task_on_rq_migrating(p) || (flags & DEQUEUE_SAVE))))
\t\tutil_est_dequeue(&rq->cfs, p);

#ifdef CONFIG_SCHED_BORE
\tif ((flags & DEQUEUE_SLEEP) && !(flags & DEQUEUE_DELAYED)) {
""",
"""\tif (!was_delayed)
\t\tutil_est_dequeue(&rq->cfs, p);

#ifdef CONFIG_SCHED_BORE
\tif (!was_delayed && (flags & DEQUEUE_SLEEP) &&
\t    !(flags & DEQUEUE_DELAYED)) {
""")

# 5. core enqueue_task: quiet only for true transit
edit(CORE_C,
"""\tbool quiet = p->se.sched_delayed && !(flags & ENQUEUE_DELAYED);
""",
"""\tbool quiet = p->se.sched_delayed && !(flags & ENQUEUE_DELAYED) &&
\t\t     (task_on_rq_migrating(p) || (flags & ENQUEUE_RESTORE));
""")

# 4. wait_task_inactive: force-finish delayed task
edit(CORE_C,
"""\t\trq = task_rq_lock(p, &rf);
\t\ttrace_sched_wait_task(p);
\t\trunning = task_on_cpu(rq, p);
\t\tqueued = task_on_rq_queued(p);
""",
"""\t\trq = task_rq_lock(p, &rf);
\t\ttrace_sched_wait_task(p);
\t\trunning = task_on_cpu(rq, p);
\t\t/*
\t\t * A delayed task is queued but asleep; finish its
\t\t * delayed dequeue instead of waiting for eligibility.
\t\t */
\t\tif (!running && task_on_rq_queued(p) && p->se.sched_delayed &&
\t\t    __task_state_match(p, match_state))
\t\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\tqueued = task_on_rq_queued(p);
""")

print("eevdf_delayed_fix3: done")
