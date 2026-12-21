#!/usr/bin/env python3
"""eevdf-mainline6: nr_uninterruptible phantom on top of mainline5.

mainline5 still shows load ~216 at idle.  Hypothesis: a vendor
deactivate_task(SLEEP)/activate_task() pair manufactures phantom
nr_uninterruptible (+nr_iowait).  deactivate_task() presets
p->on_rq=0 and adds DEQUEUE_SPECIAL; on an already-delayed task
dequeue_entities() synthesizes a terminal finish
(SLEEP|SPECIAL conversion, no explicit DEQUEUE_DELAYED) whose
__block_task() tail does nr_uninterruptible++/nr_iowait++.
activate_task() then requeues bypassing ttwu_do_activate(), the
only place that decrements them: +1 phantom per cycle, forever.
Stock deactivate/activate is accounting-neutral; the synthesized
finish broke that neutrality.

1. Synthesized terminal finish only (conversion in
   dequeue_entities(), not explicit DEQUEUE_DELAYED from pick /
   task_dead / setscheduler pre-dequeue, which are real sleeps
   whose wakeup pairs through ttwu): skip nr_uninterruptible++
   and nr_iowait++/delayacct, only release on_rq=0
   (__block_task_synthesized()).  block_task() must not then
   __block_task() a second time: it checks p->on_rq, which the
   synthesized tail already cleared (normal sleep leaves it
   queued, so __schedule() accounting is unchanged).

2. task_dead_fair(): a dead delayed task will never ttwu, so
   clear sched_contributes_to_load before the explicit finish;
   its __block_task() ++ would be a permanent phantom.

3. cfs_h_nr_delayed(): WARN_ONCE when runnable > queued on a
   stable double-read (queued re-read unchanged, so lockless
   tearing across an enqueue/dequeue update does not fire);
   the clamp to 0 stays.

4. RT/DL double-enqueue guard, same shape as mainline5 fair:
   core predicate (fair se.on_rq, rt.on_rq, dl rb_node) shared
   by quiet/PSI and uclamp_rq_inc(), plus early return in
   enqueue_task_rt()/enqueue_task_dl() (DL double rb_add and
   RT pushable-list double-add corrupt; counts leak).  RT/DL
   have no ENQUEUE_RESTORE exemption: every RESTORE is preceded
   by a SAVE dequeue that cleared the entity, so on-rq at
   enqueue is always a double enqueue.  Internal DL replenish
   (throttled, dequeued) and RT SAVE/RESTORE are unaffected.

Success criteria (flash): load drains from ~216 toward the
delay-off baseline at idle, no freeze.  Phantom counts on a
running kernel do not heal; reboot required to validate.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline6: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline6: patched {path}")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"
SCHED_H = "kernel/sched/sched.h"
RT_C = "kernel/sched/rt.c"
DL_C = "kernel/sched/deadline.c"

for _path, _marker in ((FAIR_C, "eevdf-mainline5: enqueue on-rq delayed"),
                       (CORE_C, "eevdf-mainline5: PSI transition exactly once"),
                       (SCHED_H, "eevdf-mainline5: derived delayed count")):
    _src = open(_path).read()
    if _marker not in _src or "eevdf-mainline6" in _src:
        sys.exit(f"eevdf_mainline6: {_path} not in eevdf-mainline5 state, refusing")
for _path in (RT_C, DL_C):
    if "eevdf-mainline6" in open(_path).read():
        sys.exit(f"eevdf_mainline6: {_path} already patched, refusing")

# 3. cfs_h_nr_delayed: WARN_ONCE runnable > queued, stable read.
edit(SCHED_H,
"""static inline unsigned int cfs_h_nr_delayed(struct rq *rq)
{
\tunsigned int queued = READ_ONCE(rq->cfs.h_nr_running);
\tunsigned int runnable = READ_ONCE(rq->cfs.h_nr_runnable);

\treturn queued > runnable ? queued - runnable : 0;
}
""",
"""static inline unsigned int cfs_h_nr_delayed(struct rq *rq)
{
\tunsigned int queued = READ_ONCE(rq->cfs.h_nr_running);
\tunsigned int runnable = READ_ONCE(rq->cfs.h_nr_runnable);

\t/*
\t * eevdf-mainline6: runnable must never exceed queued.
\t * Re-read queued so a lockless tear across a concurrent
\t * enqueue/dequeue update does not fire the warning.
\t */
\tif (runnable > queued &&
\t    READ_ONCE(rq->cfs.h_nr_running) == queued)
\t\tWARN_ONCE(1, "eevdf-mainline6: h_nr_runnable %u > h_nr_running %u\\n",
\t\t\t  runnable, queued);

\treturn queued > runnable ? queued - runnable : 0;
}
""")

# 1a. Synthesized-finish helper: on_rq release only, no accounting.
edit(SCHED_H,
"""\tsmp_store_release(&p->on_rq, 0);
\tASSERT_EXCLUSIVE_WRITER(p->on_rq);
}

extern void activate_task(struct rq *rq, struct task_struct *p, int flags);
""",
"""\tsmp_store_release(&p->on_rq, 0);
\tASSERT_EXCLUSIVE_WRITER(p->on_rq);
}

/*
 * eevdf-mainline6: terminal finish synthesized from a
 * SLEEP|SPECIAL dequeue of an already-delayed task (vendor
 * deactivate_task()): stock deactivate/activate is accounting
 * neutral and activate bypasses ttwu_do_activate(), so the
 * nr_uninterruptible/nr_iowait increments of __block_task()
 * would leak +1 per cycle.  Only release on_rq.
 */
static inline void __block_task_synthesized(struct task_struct *p)
{
\tsmp_store_release(&p->on_rq, 0);
\tASSERT_EXCLUSIVE_WRITER(p->on_rq);
}

extern void activate_task(struct rq *rq, struct task_struct *p, int flags);
""")

# 1b. dequeue_entity conversion site: name the synthesized case.
edit(FAIR_C,
"""\t/*
\t * 6.1 deviation: terminal dequeue (SLEEP/SPECIAL, not
\t * SAVE/MOVE transit) of an already-delayed entity finishes
\t * the delayed dequeue; transit keeps the flag (still asleep).
\t */
""",
"""\t/*
\t * 6.1 deviation: terminal dequeue (SLEEP/SPECIAL, not
\t * SAVE/MOVE transit) of an already-delayed entity finishes
\t * the delayed dequeue; transit keeps the flag (still asleep).
\t * eevdf-mainline6: this conversion is the synthesized
\t * finish; dequeue_entities() tracks it so the tail skips
\t * nr_uninterruptible/nr_iowait accounting (see sched.h).
\t */
""")

# 1c. dequeue_entities: track synthesized vs explicit finish.
edit(FAIR_C,
"""\tbool task_sleep = flags & DEQUEUE_SLEEP;
\tbool task_delayed = flags & DEQUEUE_DELAYED;
""",
"""\tbool task_sleep = flags & DEQUEUE_SLEEP;
\tbool task_delayed = flags & DEQUEUE_DELAYED;
\t/* eevdf-mainline6: finish synthesized below, not explicit. */
\tbool synthesized_finish = false;
""")
edit(FAIR_C,
"""\tif (!task_delayed && entity_is_task(se) && se->sched_delayed &&
\t    (flags & (DEQUEUE_SLEEP | DEQUEUE_SPECIAL)) &&
\t    !(flags & (DEQUEUE_SAVE | DEQUEUE_MOVE)))
\t\ttask_delayed = true;
""",
"""\tif (!task_delayed && entity_is_task(se) && se->sched_delayed &&
\t    (flags & (DEQUEUE_SLEEP | DEQUEUE_SPECIAL)) &&
\t    !(flags & (DEQUEUE_SAVE | DEQUEUE_MOVE))) {
\t\ttask_delayed = true;
\t\tsynthesized_finish = true;
\t}
""")

# 1d. Tail: synthesized finish releases on_rq only.  The on_rq
# warn is explicit-only: deactivate_task() presets on_rq=0.
edit(FAIR_C,
"""\tif (p && task_delayed) {
\t\tSCHED_WARN_ON(!task_sleep);
\t\tSCHED_WARN_ON(p->on_rq != 1);

\t\t/* Fix-up what dequeue_task_fair() skipped */
\t\thrtick_update(rq);

\t\t/*
\t\t * Fix-up what block_task() skipped.
\t\t *
\t\t * Must be last, @p might not be valid after this.
\t\t */
\t\t__block_task(rq, p);
\t}
""",
"""\tif (p && task_delayed) {
\t\tSCHED_WARN_ON(!task_sleep);
\t\tSCHED_WARN_ON(!synthesized_finish && p->on_rq != 1);

\t\t/* Fix-up what dequeue_task_fair() skipped */
\t\thrtick_update(rq);

\t\t/*
\t\t * Fix-up what block_task() skipped.
\t\t * eevdf-mainline6: synthesized finish (vendor
\t\t * deactivate) must not increment nr_uninterruptible/
\t\t * nr_iowait; activate_task() never decrements them.
\t\t *
\t\t * Must be last, @p might not be valid after this.
\t\t */
\t\tif (synthesized_finish)
\t\t\t__block_task_synthesized(p);
\t\telse
\t\t\t__block_task(rq, p);
\t}
""")

# 2. task_dead_fair: dead task never wakes; no load contribution.
edit(FAIR_C,
"""\t\trq = task_rq_lock(p, &rf);
\t\tif (se->sched_delayed) {
\t\t\tupdate_rq_clock(rq);
\t\t\tdequeue_entities(rq, se, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\t}
""",
"""\t\trq = task_rq_lock(p, &rf);
\t\tif (se->sched_delayed) {
\t\t\tupdate_rq_clock(rq);
\t\t\t/*
\t\t\t * eevdf-mainline6: a dead task never ttwu's, so
\t\t\t * the finish must not add nr_uninterruptible.
\t\t\t */
\t\t\tp->sched_contributes_to_load = 0;
\t\t\tdequeue_entities(rq, se, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\t}
""")

# 4a. Shared double-enqueue predicate (fair + RT + DL), placed
# before the CONFIG_UCLAMP_TASK block so enqueue_task() always
# sees it; uclamp_rq_inc() inside the block uses it too.
edit(CORE_C,
"""#ifdef CONFIG_UCLAMP_TASK
/*
 * Serializes updates of utilization clamp values
""",
"""/*
 * eevdf-mainline6: already-queued enqueue is a double enqueue
 * for every class.  Fair keeps its ENQUEUE_RESTORE exemption
 * (delayed transit); RT/DL entities are always cleared by the
 * SAVE dequeue preceding a RESTORE, so on-rq there is never
 * legitimate.  Shared by quiet/PSI and uclamp accounting.
 */
static inline bool sched_double_enqueue(struct task_struct *p, int flags)
{
\tif (p->sched_class == &rt_sched_class)
\t\treturn p->rt.on_rq;
\tif (p->sched_class == &dl_sched_class)
\t\treturn !RB_EMPTY_NODE(&p->dl.rb_node);
\treturn p->se.on_rq && !p->se.sched_delayed &&
\t       !(flags & ENQUEUE_RESTORE);
}

#ifdef CONFIG_UCLAMP_TASK
/*
 * Serializes updates of utilization clamp values
""")

# 4b. uclamp_rq_inc uses the shared predicate.
edit(CORE_C,
"""\tif (p->se.on_rq && !p->se.sched_delayed &&
\t    !(flags & ENQUEUE_RESTORE))
\t\treturn;
\tif (p->se.sched_delayed && !(flags & (ENQUEUE_DELAYED | ENQUEUE_WAKEUP)) &&
""",
"""\tif (sched_double_enqueue(p, flags))
\t\treturn;
\tif (p->se.sched_delayed && !(flags & (ENQUEUE_DELAYED | ENQUEUE_WAKEUP)) &&
""")

# 4c. enqueue_task quiet/PSI uses the shared predicate.
edit(CORE_C,
"""\tbool double_enqueue = p->se.on_rq && !was_delayed &&
\t\t\t      !(flags & ENQUEUE_RESTORE);
""",
"""\tbool double_enqueue = sched_double_enqueue(p, flags);
""")

# 1e. block_task: synthesized tail already released on_rq; a
# second __block_task() would re-add the phantom increments.
edit(CORE_C,
"""static void block_task(struct rq *rq, struct task_struct *p, int flags)
{
\tif (dequeue_task(rq, p, DEQUEUE_SLEEP | flags))
\t\t__block_task(rq, p);
}
""",
"""static void block_task(struct rq *rq, struct task_struct *p, int flags)
{
\t/*
\t * eevdf-mainline6: p->on_rq is still queued after a normal
\t * sleep dequeue; a synthesized delayed finish already
\t * released it and must not be blocked (accounted) again.
\t */
\tif (dequeue_task(rq, p, DEQUEUE_SLEEP | flags) && p->on_rq)
\t\t__block_task(rq, p);
}
""")

# 4d. RT class guard: no pushable-list double-add / count leak.
edit(RT_C,
"""enqueue_task_rt(struct rq *rq, struct task_struct *p, int flags)
{
\tstruct sched_rt_entity *rt_se = &p->rt;
\tbool sync = !!(flags & ENQUEUE_WAKEUP_SYNC);
""",
"""enqueue_task_rt(struct rq *rq, struct task_struct *p, int flags)
{
\tstruct sched_rt_entity *rt_se = &p->rt;
\tbool sync = !!(flags & ENQUEUE_WAKEUP_SYNC);

\t/* eevdf-mainline6: already queued is a double enqueue. */
\tif (rt_se->on_rq) {
\t\tWARN_ONCE(1, "eevdf-mainline6: double enqueue RT %s flags=%#x\\n",
\t\t\t  p->comm, flags);
\t\treturn;
\t}
""")

# 4e. DL class guard: no rb double-add / count leak.  Replenish
# of a throttled task is dequeued first, so it is unaffected.
edit(DL_C,
"""static void enqueue_task_dl(struct rq *rq, struct task_struct *p, int flags)
{
\tif (is_dl_boosted(&p->dl)) {
""",
"""static void enqueue_task_dl(struct rq *rq, struct task_struct *p, int flags)
{
\t/* eevdf-mainline6: already queued is a double enqueue. */
\tif (on_dl_rq(&p->dl)) {
\t\tWARN_ONCE(1, "eevdf-mainline6: double enqueue DL %s flags=%#x\\n",
\t\t\t  p->comm, flags);
\t\treturn;
\t}

\tif (is_dl_boosted(&p->dl)) {
""")

print("eevdf_mainline6: done")
