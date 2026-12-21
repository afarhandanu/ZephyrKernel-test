#!/usr/bin/env python3
"""Wholesale mainline delayed-dequeue port for ZephyrKernel 6.1.195.

Run from the kernel tree root, after the SAGA eevdf-bore patch and
scripts/bore_701.py + bore_702.py, INSTEAD of
eevdf_delayed_fix{,2,3,4,5}.py / eevdf_delay_off.py.  Delayed
dequeue stays ON by default (sysctl_sched_delay_dequeue = 1).

Base model: torvalds/linux v6.16, commit
038d61fd642278bab63ee8ef722c50d10ab01e8f.  This replaces the SAGA
delayed-dequeue implementation with the mainline one whole, rather
than layering the fix2-fix5 backports on top of it.  Where a fix2-5
edit was itself a mainline backport it is re-derived here in its
mainline form; where fix2-5 added 6.1/vendor safety that mainline
does not need, it is kept and marked as a deviation below.

Accounting mapping (mainline 6.14+ queued/runnable split,
7b8a702d9438 + c2a295bffeaf + 3429dd57f0de; derived delayed =
queued - runnable, there is no stored nr_delayed in v6.16):

    mainline nr_queued    == 6.1 cfs_rq->nr_running   (leaf, queued)
    mainline h_nr_queued  == 6.1 cfs_rq->h_nr_running (hier, queued)
    mainline h_nr_runnable == cfs_rq->h_nr_runnable   (hier, runnable)
    mainline h_nr_idle    == 6.1 idle_h_nr_running    (unchanged)
    rq->nr_running        == queued, incl. delayed (unchanged)

nr_running/h_nr_running keep their 6.1 names, offsets and queued
semantics because vendor modules read them.  The one new counter,
h_nr_runnable, lives in the existing hole in struct cfs_rq after
nr_spread_over (offset 100, before sched_avg at 128 under
zephyr_defconfig, CONFIG_SCHED_DEBUG=y), hidden from genksyms with
the same __GENKSYMS__ trick SAGA used for avg_vruntime/avg_load
over last/skip, so sizeof/offsetof/CRC are identical to stock.
struct cfs_rq is NOT copied from mainline.

Group entities CAN delay, as in mainline: dequeue_entity() has no
entity_is_task() gate (SAGA had one).  The whole mainline model is
taken together to avoid the 3429dd57f0de double-count: set_delayed/
clear_delayed adjust h_nr_runnable only for task entities, and
dequeue_entities()/enqueue_task_fair() hierarchy loops account the
blocked task below a delayed group entity.

Kept from SAGA/BORE (no mainline counterpart, deliberate):
  * BORE 7.0.2: lag clamp in update_entity_lag(), protect_slice,
    place_entity credit guarded by !se->sched_delayed, sleep burst
    restart once only (!was_delayed), yield rescale, reweight via
    effective_prio_bore().  BORE base_slice replaces mainline
    custom_slice/min_slice (not ported, see below).
  * Vendor pick hooks, validated: a hook-injected entity/task that
    is delayed, off-rq or from another cfs_rq is ignored, never
    run asleep; pick_next_entity() NULL always means a delayed
    entity was dropped (progress), never a repick spin.
  * sysctl shim: kernel.sched_delay_dequeue (bore.c table) instead
    of SCHED_FEAT DELAY_DEQUEUE, and SAGA_DELAY_ZERO constant
    instead of SCHED_FEAT DELAY_ZERO; adding feats would change
    sched_feat CRCs vendor modules import.
  * void sched_class->dequeue_task (CRC); core dequeue_task()
    returns !sched_delayed as the bool substitute.
  * KABI sched_delayed slot in struct sched_entity (u16 in
    ANDROID_KABI slot 4), flag values as in SAGA/6.1:
    DEQUEUE_SPECIAL 0x10, DEQUEUE_DELAYED/ENQUEUE_DELAYED 0x200,
    ENQUEUE_INITIAL 0x100 (mainline renumbered ENQUEUE_INITIAL to
    0x80; not imported, 6.1 callers/vendor use 0x100).
  * core.c "quiet" suppression of PSI/sched_info/android_rvh
    enqueue/dequeue hooks for delayed transit/finish: 6.1
    psi_enqueue/psi_dequeue take a bool, not mainline flags, and
    have no delayed awareness, so mainline's unconditional PSI
    calls would double-count here.  uclamp ordering IS mainline
    v6.16: uclamp_rq_inc(rq, p, flags) before ->enqueue_task(),
    inc'ing an ENQUEUE_DELAYED wakeup before sched_delayed clears;
    uclamp_rq_dec() before ->dequeue_task(), skipping delayed.
    sched_core_enqueue/dequeue self-guard on sched_delayed.
  * Terminal-vs-transit distinction (fix3, no mainline equivalent
    because mainline has no deactivate_task SLEEP|SPECIAL legacy
    path): SLEEP|SPECIAL without SAVE|MOVE finishes a delayed
    entity; SAVE/MOVE/migration transit keeps the flag.
  * Throttled-hierarchy __block_task() tail (6.12-stable
    e67e3e738f08), switched_from_fair() finish-and-clear safety
    net, __sched_fork() clearing sched_delayed, check_preempt
    bail for a delayed pse, set_next_buddy/yield_to delayed
    guards, off-tree delayed wakeup fallthrough (fix4): 6.1
    vendor/legacy callers can reach states mainline callers
    cannot; each is marked at its edit site.

Not ported from mainline, with substitutes:
  * custom_slice/min_slice + cfs_rq_min_slice slice propagation:
    BORE sysctl_sched_base_slice in place_entity/update_deadline.
  * donor/dl_server/sched_ext (rq->donor, fair_server): no 6.1
    equivalent; pick paths keep the 6.1 prev/curr form.
  * bool sched_class->dequeue_task: void + core shim, above.
  * SCHED_FEAT DELAY_DEQUEUE/DELAY_ZERO/PLACE_* bits: sysctl +
    constant + existing SAGA PLACE_LAG/PLACE_REL_DEADLINE/
    PLACE_DEADLINE_INITIAL feats, above.
  * WARN_ON_ONCE spelling: SCHED_WARN_ON as in 6.1/SAGA.
  * yield_task_fair/update_deadline keep queued nr_running tests
    (mainline yield is queued too; update_deadline resched on
    curr+delayed helps finish delayed entities promptly).

Every edit must match exactly once (multi-site loop edits state
their expected count), otherwise the build stops.  Re-running the
script on an already-patched tree fails closed on the first edit.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline_delayed: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline_delayed: patched {path}")

def edit_n(path, old, new, count, what):
    src = open(path).read()
    n = src.count(old)
    if n != count:
        sys.exit(f"eevdf_mainline_delayed: {path}: {what}: expected {count}, found {n}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline_delayed: patched {path} ({what} x{count})")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"
SCHED_H = "kernel/sched/sched.h"
DEBUG_C = "kernel/sched/debug.c"

# Fail closed, without mutating anything, on an already-patched
# tree (or one with fix5's counters): h_nr_runnable/set_delayed
# must not exist yet.
for _path in (FAIR_C, SCHED_H):
    _src = open(_path).read()
    if "h_nr_runnable" in _src or "set_delayed" in _src:
        sys.exit(f"eevdf_mainline_delayed: {_path}: already patched, refusing")

# ---------------------------------------------------------------- sched.h

# S1. h_nr_runnable in the cfs_rq hole, genksyms-hidden (see header).
edit(SCHED_H,
"""#ifdef\tCONFIG_SCHED_DEBUG
\tunsigned int\t\tnr_spread_over;
#endif
""",
"""#ifdef\tCONFIG_SCHED_DEBUG
\tunsigned int\t\tnr_spread_over;
#endif
#ifndef __GENKSYMS__
\t/*
\t * DELAY_DEQUEUE accounting (mainline v6.16 queued/runnable
\t * split): nr_running/h_nr_running above are the queued
\t * counters (mainline nr_queued/h_nr_queued, incl. delayed),
\t * h_nr_runnable excludes delayed tasks; delayed is derived
\t * as h_nr_running - h_nr_runnable.  Lives in the existing
\t * hole before avg; genksyms must not see it or cfs_rq CRCs
\t * change (same trick as avg_vruntime over last/skip above).
\t * Layout is identical to stock.
\t */
\tunsigned int\t\th_nr_runnable;
#endif
""")

# S2. se_update_runnable: runnable_weight is h_nr_runnable (mainline
# sched.h se_update_runnable; SAGA used queued h_nr_running).
edit(SCHED_H,
"\t\tse->runnable_weight = se->my_q->h_nr_running;\n",
"\t\tse->runnable_weight = se->my_q->h_nr_runnable;\n")

# S3. Pick gate stays queued (mainline sched_fair_runnable =
# nr_queued > 0): a delayed-only rq must enter pick to finish them.
edit(SCHED_H,
"""static inline bool sched_fair_runnable(struct rq *rq)
{
\treturn rq->cfs.nr_running > 0;
}
""",
"""static inline bool sched_fair_runnable(struct rq *rq)
{
\t/* Queued semantics: a delayed-only rq must enter pick. */
\treturn rq->cfs.nr_running > 0;
}
""")

# S4. __block_task: smp_store_release on_rq (mainline sched.h).
edit(SCHED_H,
"""\tWRITE_ONCE(p->on_rq, 0);
\tASSERT_EXCLUSIVE_WRITER(p->on_rq);
""",
"""\tsmp_store_release(&p->on_rq, 0);
\tASSERT_EXCLUSIVE_WRITER(p->on_rq);
""")

# S5. sysctl_sched_delay_dequeue extern unconditional: bore.c's
# sysctl table references it regardless of CONFIG_SCHED_DEBUG.
edit(SCHED_H,
"""#ifdef CONFIG_SCHED_DEBUG
#ifdef CONFIG_SCHED_BORE
extern unsigned int sysctl_sched_min_base_slice;
extern void sched_update_min_base_slice(void);
#endif
extern unsigned int sysctl_sched_base_slice;
extern unsigned int sysctl_sched_delay_dequeue;
""",
"""extern unsigned int sysctl_sched_delay_dequeue;
#ifdef CONFIG_SCHED_DEBUG
#ifdef CONFIG_SCHED_BORE
extern unsigned int sysctl_sched_min_base_slice;
extern void sched_update_min_base_slice(void);
#endif
extern unsigned int sysctl_sched_base_slice;
""")

# ----------------------------------------------------------------- fair.c

# F1. set_delayed/clear_delayed/finish_delayed_dequeue_entity,
# mainline fair.c:5406-5454.  Task-only h_nr_runnable adjustment is
# the 3429dd57f0de group-entity rule.  cfs_rq_throttled() is
# defined further down fair.c (both CFS_BANDWIDTH variants).
edit(FAIR_C,
"""static inline void finish_delayed_dequeue_entity(struct sched_entity *se)
{
\tse->sched_delayed = 0;
\tif (SAGA_DELAY_ZERO && se->vlag > 0)
\t\tse->vlag = 0;
}
""",
"""static inline int cfs_rq_throttled(struct cfs_rq *cfs_rq);

static void set_delayed(struct sched_entity *se)
{
\tse->sched_delayed = 1;

\t/*
\t * Delayed se of cfs_rq have no tasks queued on them.
\t * Do not adjust h_nr_runnable since dequeue_entities()
\t * will account it for blocked tasks.
\t */
\tif (!entity_is_task(se))
\t\treturn;

\tfor_each_sched_entity(se) {
\t\tstruct cfs_rq *cfs_rq = cfs_rq_of(se);

\t\tcfs_rq->h_nr_runnable--;
\t\tSCHED_WARN_ON((int)cfs_rq->h_nr_runnable < 0);
\t\tif (cfs_rq_throttled(cfs_rq))
\t\t\tbreak;
\t}
}

static void clear_delayed(struct sched_entity *se)
{
\tse->sched_delayed = 0;

\t/*
\t * Delayed se of cfs_rq have no tasks queued on them.
\t * Do not adjust h_nr_runnable since a dequeue has
\t * already accounted for it or an enqueue of a task
\t * below it will account for it in enqueue_task_fair().
\t */
\tif (!entity_is_task(se))
\t\treturn;

\tfor_each_sched_entity(se) {
\t\tstruct cfs_rq *cfs_rq = cfs_rq_of(se);

\t\tcfs_rq->h_nr_runnable++;
\t\tif (cfs_rq_throttled(cfs_rq))
\t\t\tbreak;
\t}
}

static inline void finish_delayed_dequeue_entity(struct sched_entity *se)
{
\tclear_delayed(se);
\tif (SAGA_DELAY_ZERO && se->vlag > 0)
\t\tse->vlag = 0;
}
""")

# F2. place_entity PLACE_LAG gate gains se->vlag (mainline
# fair.c:5223).  BORE credit/futex/vslice handling untouched.
edit(FAIR_C,
"\tif (sched_feat(PLACE_LAG) && cfs_rq->nr_running) {\n",
"\tif (sched_feat(PLACE_LAG) && cfs_rq->nr_running && se->vlag) {\n")

# F3. dequeue_entity: mainline fair.c:5456-5535 form.  Group
# entities may delay (entity_is_task gate dropped), set_delayed()
# does the accounting, clear_buddies() up front.  Terminal
# conversion is the 6.1 deviation documented in the header.
edit(FAIR_C,
"""\tupdate_curr(cfs_rq);

\tif (flags & DEQUEUE_DELAYED) {
\t\tSCHED_WARN_ON(!se->sched_delayed);
\t} else {
\t\tbool delay = sleep;
\t\t/*
\t\t * DELAY_DEQUEUE relies on spurious wakeups, special task
\t\t * states must not suffer spurious wakeups, exempt them.
\t\t */
\t\tif (flags & DEQUEUE_SPECIAL)
\t\t\tdelay = false;

\t\tSCHED_WARN_ON(delay && se->sched_delayed);

\t\tif (sysctl_sched_delay_dequeue && delay && entity_is_task(se) &&
\t\t    !entity_eligible(cfs_rq, se)) {
\t\t\tif (cfs_rq->next == se)
\t\t\t\tcfs_rq->next = NULL;
\t\t\tupdate_load_avg(cfs_rq, se, 0);
\t\t\tse->sched_delayed = 1;
\t\t\treturn false;
\t\t}
\t}
""",
"""\tupdate_curr(cfs_rq);
\tclear_buddies(cfs_rq, se);

\t/*
\t * 6.1 deviation: terminal dequeue (SLEEP/SPECIAL, not
\t * SAVE/MOVE transit) of an already-delayed entity finishes
\t * the delayed dequeue; transit keeps the flag (still asleep).
\t */
\tif (se->sched_delayed && !(flags & DEQUEUE_DELAYED) &&
\t    (flags & (DEQUEUE_SLEEP | DEQUEUE_SPECIAL)) &&
\t    !(flags & (DEQUEUE_SAVE | DEQUEUE_MOVE)))
\t\tflags |= DEQUEUE_DELAYED;

\tif (flags & DEQUEUE_DELAYED) {
\t\tSCHED_WARN_ON(!se->sched_delayed);
\t} else {
\t\tbool delay = sleep;
\t\t/*
\t\t * DELAY_DEQUEUE relies on spurious wakeups, special task
\t\t * states must not suffer spurious wakeups, exempt them.
\t\t */
\t\tif (flags & DEQUEUE_SPECIAL)
\t\t\tdelay = false;

\t\tSCHED_WARN_ON(delay && se->sched_delayed);

\t\tif (sysctl_sched_delay_dequeue && delay &&
\t\t    !entity_eligible(cfs_rq, se)) {
\t\t\tupdate_load_avg(cfs_rq, se, 0);
\t\t\tset_delayed(se);
\t\t\treturn false;
\t\t}
\t}
""")

# F3b. clear_buddies moved up front; drop the later call.
edit(FAIR_C,
"""\tclear_buddies(cfs_rq, se);

\tif (se != cfs_rq->curr)
\t\t__dequeue_entity(cfs_rq, se);
""",
"""\tif (se != cfs_rq->curr)
\t\t__dequeue_entity(cfs_rq, se);
""")

# F3c. Delayed finish clears a stale curr (fix4 safety; a delayed
# curr left behind corrupts requeue rb order).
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

# F4. pick_next_entity: mainline fair.c:5580-5611 (next-buddy and
# pick_eevdf results both go through the delayed finish, NULL =
# dropped, repick) plus validated vendor hook and NULL-progress
# fallback (6.1 deviations, see header).
edit(FAIR_C,
"""\ttrace_android_rvh_pick_next_entity(cfs_rq, curr, &se);
\tif (se)
\t\tgoto picked;

\t/*
\t * Enforce the "next" buddy if it is eligible.
\t */
\tif (sched_feat(NEXT_BUDDY) &&
\t    cfs_rq->next && entity_eligible(cfs_rq, cfs_rq->next)) {
\t\t/* ->next will never be delayed */
\t\tSCHED_WARN_ON(cfs_rq->next->sched_delayed);
\t\treturn cfs_rq->next;
\t}

\tse = pick_eevdf(cfs_rq);
picked:
\tif (se->sched_delayed) {
\t\tdequeue_entities(rq_of(cfs_rq), se, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\t/* Must not reference @se again, see __block_task(). */
\t\treturn NULL;
\t}
\treturn se;
""",
"""\ttrace_android_rvh_pick_next_entity(cfs_rq, curr, &se);
\tif (se && se->on_rq && cfs_rq_of(se) == cfs_rq)
\t\tgoto picked;
\tse = NULL;

\t/*
\t * Picking the ->next buddy will affect latency but not fairness.
\t */
\tif (sched_feat(NEXT_BUDDY) && cfs_rq->next) {
\t\tif (!cfs_rq->next->on_rq)
\t\t\tcfs_rq->next = NULL;
\t\telse if (entity_eligible(cfs_rq, cfs_rq->next)) {
\t\t\t/* ->next will never be delayed; verify anyway. */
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
\t\tdequeue_entities(rq_of(cfs_rq), se, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\t/* Must not reference @se again, see __block_task(). */
\t\treturn NULL;
\t}
\treturn se;
""")

# F5. throttle/unthrottle: queued+runnable deltas (mainline
# fair.c:5922-5924, 6032-6034).  Compiled out with
# CFS_BANDWIDTH=n today; kept in mainline form if config flips.
edit(FAIR_C,
"\tlong task_delta, idle_task_delta, dequeue = 1;\n",
"\tlong queued_delta, runnable_delta, idle_task_delta, dequeue = 1;\n")
edit(FAIR_C,
"\tlong task_delta, idle_task_delta;\n",
"\tlong queued_delta, runnable_delta, idle_task_delta;\n")
edit_n(FAIR_C,
"""\ttask_delta = cfs_rq->h_nr_running;
\tidle_task_delta = cfs_rq->idle_h_nr_running;
""",
"""\tqueued_delta = cfs_rq->h_nr_running;
\trunnable_delta = cfs_rq->h_nr_runnable;
\tidle_task_delta = cfs_rq->idle_h_nr_running;
""", 2, "throttle/unthrottle deltas")
edit_n(FAIR_C,
"""\t\tqcfs_rq->h_nr_running -= task_delta;
\t\tqcfs_rq->idle_h_nr_running -= idle_task_delta;
""",
"""\t\tqcfs_rq->h_nr_running -= queued_delta;
\t\tqcfs_rq->h_nr_runnable -= runnable_delta;
\t\tqcfs_rq->idle_h_nr_running -= idle_task_delta;
""", 2, "throttle loops")
edit_n(FAIR_C,
"""\t\tqcfs_rq->h_nr_running += task_delta;
\t\tqcfs_rq->idle_h_nr_running += idle_task_delta;
""",
"""\t\tqcfs_rq->h_nr_running += queued_delta;
\t\tqcfs_rq->h_nr_runnable += runnable_delta;
\t\tqcfs_rq->idle_h_nr_running += idle_task_delta;
""", 2, "unthrottle loops")
edit(FAIR_C,
"\tsub_nr_running(rq, task_delta);\n",
"\tsub_nr_running(rq, queued_delta);\n")
edit(FAIR_C,
"\tadd_nr_running(rq, task_delta);\n",
"\tadd_nr_running(rq, queued_delta);\n")

# F6. requeue_delayed_entity: mainline fair.c:6896-6925, plus
# update_curr() before lag maths (upstream Apr 2025, fix2 #2) and
# clear_delayed() accounting.  place_entity(flags=0) gets no BORE
# wakeup credit, as required.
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
edit(FAIR_C,
"""\tupdate_load_avg(cfs_rq, se, 0);
\tse->sched_delayed = 0;
}
""",
"""\tupdate_load_avg(cfs_rq, se, 0);
\tclear_delayed(se);
}
""")

# F7. enqueue_task_fair: mainline fair.c:6927-7057 accounting
# (h_nr_runnable, task_new delayed transit adds queued only,
# util_est !sched_delayed || ENQUEUE_DELAYED) plus off-tree
# delayed wakeup fallthrough (fix4 deviation: never drop a
# wakeup; flag cleared at the end so place_entity BORE credit,
# guarded by !se->sched_delayed, does not fire for a task that
# never really left, and runnable is added by the loops below
# instead of clear_delayed()).
edit(FAIR_C,
"""\tint idle_h_nr_running = task_has_idle_policy(p);
\tint task_new = !(flags & ENQUEUE_WAKEUP);
\tint should_iowait_boost;
""",
"""\tint idle_h_nr_running = task_has_idle_policy(p);
\tint h_nr_runnable = 1;
\tint task_new = !(flags & ENQUEUE_WAKEUP);
\tbool clear_delayed_at_end = false;
\tint should_iowait_boost;
""")
edit(FAIR_C,
"""\tif (!(p->se.sched_delayed && (task_on_rq_migrating(p) || (flags & ENQUEUE_RESTORE))))
\t\tutil_est_enqueue(&rq->cfs, p);

\tif (flags & ENQUEUE_DELAYED) {
\t\trequeue_delayed_entity(se);
\t\treturn;
\t}
""",
"""\tif (!p->se.sched_delayed || (flags & ENQUEUE_DELAYED) ||
\t    ((flags & ENQUEUE_WAKEUP) && !se->on_rq))
\t\tutil_est_enqueue(&rq->cfs, p);

\tif (flags & ENQUEUE_DELAYED) {
\t\tif (se->on_rq) {
\t\t\trequeue_delayed_entity(se);
\t\t\treturn;
\t\t}
\t\t/* Off-tree delayed: enqueue as runnable, do not drop wakeup. */
\t\tclear_delayed_at_end = true;
\t} else if (se->sched_delayed && !se->on_rq &&
\t\t   (flags & ENQUEUE_WAKEUP)) {
\t\t/* Wakeup of a transit-delayed task: same fallthrough. */
\t\tclear_delayed_at_end = true;
\t}

\tif (task_new && se->sched_delayed && !clear_delayed_at_end)
\t\th_nr_runnable = 0;
""")
edit_n(FAIR_C,
"""\t\tcfs_rq->h_nr_running++;
\t\tcfs_rq->idle_h_nr_running += idle_h_nr_running;
""",
"""\t\tcfs_rq->h_nr_runnable += h_nr_runnable;
\t\tcfs_rq->h_nr_running++;
\t\tcfs_rq->idle_h_nr_running += idle_h_nr_running;
""", 2, "enqueue loops")
edit(FAIR_C,
"""enqueue_throttle:
\tassert_list_leaf_cfs_rq(rq);
""",
"""enqueue_throttle:
\tif (clear_delayed_at_end)
\t\tp->se.sched_delayed = 0;
\tassert_list_leaf_cfs_rq(rq);
""")

# F8. dequeue_entities: mainline fair.c:7061-7180 accounting
# (h_nr_runnable counted only if task_sleep || task_delayed ||
# !se->sched_delayed) plus terminal task_delayed (fix3) and the
# throttled __block_task() tail (e67e3e738f08, fix2 #3).
edit(FAIR_C,
"""\tint idle_h_nr_running = 0;
\tint h_nr_running = 0;
\tstruct cfs_rq *cfs_rq;

\tif (entity_is_task(se)) {
\t\tp = task_of(se);
\t\th_nr_running = 1;
\t\tidle_h_nr_running = task_has_idle_policy(p);
\t}
""",
"""\tint idle_h_nr_running = 0;
\tint h_nr_running = 0;
\tint h_nr_runnable = 0;
\tstruct cfs_rq *cfs_rq;
\tint ret = 0;

\t/*
\t * Terminal dequeue (SLEEP/SPECIAL, not SAVE/MOVE transit) of
\t * an already-delayed task finishes the delayed dequeue:
\t * __block_task() tail must run or p->on_rq stays queued.
\t */
\tif (!task_delayed && entity_is_task(se) && se->sched_delayed &&
\t    (flags & (DEQUEUE_SLEEP | DEQUEUE_SPECIAL)) &&
\t    !(flags & (DEQUEUE_SAVE | DEQUEUE_MOVE)))
\t\ttask_delayed = true;

\tif (entity_is_task(se)) {
\t\tp = task_of(se);
\t\th_nr_running = 1;
\t\tidle_h_nr_running = task_has_idle_policy(p);
\t\tif (task_sleep || task_delayed || !se->sched_delayed)
\t\t\th_nr_runnable = 1;
\t}
""")
edit_n(FAIR_C,
"""\t\tcfs_rq->h_nr_running -= h_nr_running;
\t\tcfs_rq->idle_h_nr_running -= idle_h_nr_running;
""",
"""\t\tcfs_rq->h_nr_runnable -= h_nr_runnable;
\t\tcfs_rq->h_nr_running -= h_nr_running;
\t\tcfs_rq->idle_h_nr_running -= idle_h_nr_running;
""", 2, "dequeue loops")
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
""",
"""\t\t__block_task(rq, p);
\t}

\treturn ret;
}
""")

# F9. dequeue_task_fair: util_est/BORE sleep accounting once only
# (mainline fair.c:7189 !sched_delayed; BORE burst restart is the
# 7.0.2 integration and must not re-run for an already-delayed
# task).  cfs_h_nr_delayed() derived counter, mainline
# fair.c:7204-7207, clamped for lockless readers.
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
edit(FAIR_C,
"""\t/* A task that already went through here asleep was accounted then. */
\tif (!was_delayed)
\t\tutil_est_update(&rq->cfs, p, flags & DEQUEUE_SLEEP);

\tif (dequeue_entities(rq, &p->se, flags) < 0)
\t\treturn;

\t/*
\t * Must not reference @p after dequeue_entities(DEQUEUE_DELAYED).
\t */
\thrtick_update(rq);
}
""",
"""\t/* A task that already went through here asleep was accounted then. */
\tif (!was_delayed)
\t\tutil_est_update(&rq->cfs, p, flags & DEQUEUE_SLEEP);

\tif (dequeue_entities(rq, &p->se, flags) < 0)
\t\treturn;

\t/*
\t * Must not reference @p after dequeue_entities(DEQUEUE_DELAYED).
\t */
\thrtick_update(rq);
}

/* Derived delayed count: queued - runnable (mainline v6.16). */
static inline unsigned int cfs_h_nr_delayed(struct rq *rq)
{
\tunsigned int queued = READ_ONCE(rq->cfs.h_nr_running);
\tunsigned int runnable = READ_ONCE(rq->cfs.h_nr_runnable);

\treturn queued > runnable ? queued - runnable : 0;
}
""")

# F10. set_next_buddy: never nominate a delayed entity (mainline
# guards at check_preempt; 6.1 has other callers, guard here too).
edit(FAIR_C,
"""static void set_next_buddy(struct sched_entity *se)
{
\tfor_each_sched_entity(se) {
\t\tif (SCHED_WARN_ON(!se->on_rq))
\t\t\treturn;
""",
"""static void set_next_buddy(struct sched_entity *se)
{
\tfor_each_sched_entity(se) {
\t\t/* A delayed entity is asleep; never become ->next. */
\t\tif (se->sched_delayed)
\t\t\treturn;
\t\tif (SCHED_WARN_ON(!se->on_rq))
\t\t\treturn;
""")

# F11. check_preempt_wakeup: NEXT_BUDDY guard !pse->sched_delayed
# (mainline fair.c:8783) plus bail for a delayed pse (fix3: still
# asleep, no preempt/buddy/vendor preempt).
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

\tif (sched_feat(NEXT_BUDDY) && !(wake_flags & WF_FORK) &&
\t    !pse->sched_delayed) {
""")

# F12. pick_next_task_fair vendor hooks validated: an injected
# delayed/off-rq task is never run (see header).
edit(FAIR_C,
"""\ttrace_android_rvh_before_pick_task_fair_v2(rq, &p, &se, prev, rf);
again:
""",
"""\ttrace_android_rvh_before_pick_task_fair_v2(rq, &p, &se, prev, rf);
\tif (p && (p->se.sched_delayed || !task_on_rq_queued(p))) {
\t\tp = NULL;
\t\tse = NULL;
\t}
again:
""")
edit(FAIR_C,
"""\ttrace_android_rvh_before_pick_task_fair(rq, &p, prev, rf);
\tif (!p) {
\t\tp = task_of(se);
\t\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, false, prev);
\t}
""",
"""\ttrace_android_rvh_before_pick_task_fair(rq, &p, prev, rf);
\tif (p && (p->se.sched_delayed || !task_on_rq_queued(p)))
\t\tp = NULL;
\tif (!p) {
\t\tp = task_of(se);
\t\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, false, prev);
\t\tif (!p || p->se.sched_delayed || !task_on_rq_queued(p))
\t\t\tp = task_of(se);
\t}
""")
edit(FAIR_C,
"""\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, true, prev);
\tif (repick)
\t\tgoto done;
""",
"""\ttrace_android_rvh_replace_next_task_fair(rq, &p, &se, &repick, true, prev);
\tif (p && (p->se.sched_delayed || !task_on_rq_queued(p))) {
\t\tp = NULL;
\t\trepick = false;
\t}
\tif (repick)
\t\tgoto done;
""")

# F13. yield_to_task_fair: never buddy a delayed (asleep) task.
edit(FAIR_C,
"""\t/* throttled hierarchies are not runnable */
\tif (!se->on_rq || throttled_hierarchy(cfs_rq_of(se)))
\t\treturn false;
""",
"""\t/* throttled hierarchies are not runnable */
\tif (!se->on_rq || se->sched_delayed ||
\t    throttled_hierarchy(cfs_rq_of(se)))
\t\treturn false;
""")

# F14. can_migrate_task: do not migrate delayed unless migrate_load
# (upstream 61b82dfb6b7e, mainline fair.c:9412), before the vendor
# hook so it cannot override the guard.
edit(FAIR_C,
"""\tlockdep_assert_rq_held(env->src_rq);

\ttrace_android_rvh_can_migrate_task(p, env->dst_cpu, &can_migrate);
\tif (!can_migrate)
\t\treturn 0;

\t/*
\t * We do not migrate tasks that are:
\t * 1) throttled_lb_pair, or
\t * 2) cannot be migrated to this CPU due to cpus_ptr, or
\t * 3) running (obviously), or
\t * 4) are cache-hot on their current CPU.
\t */
""",
"""\tlockdep_assert_rq_held(env->src_rq);

\t/*
\t * We do not migrate tasks that are:
\t * 1) delayed dequeued unless we migrate load, or
\t * 2) throttled_lb_pair, or
\t * 3) cannot be migrated to this CPU due to cpus_ptr, or
\t * 4) running (obviously), or
\t * 5) are cache-hot on their current CPU.
\t */
\tif ((p->se.sched_delayed) && (env->migration_type != migrate_load))
\t\treturn 0;

\ttrace_android_rvh_can_migrate_task(p, env->dst_cpu, &can_migrate);
\tif (!can_migrate)
\t\treturn 0;

""")

# F15. Runnable consumers (mainline h_nr_runnable sites):
# update_numa_stats, sched_reduced_capacity, update_sg_lb_stats,
# update_sg_wakeup_stats, need_active_balance, find_busiest_queue,
# nohz ILB kick, wake_affine_idle
# sync test (mainline fair.c:7373 derived-delayed form).
edit(FAIR_C,
"\t\tns->nr_running += rq->cfs.h_nr_running;\n",
"\t\tns->nr_running += rq->cfs.h_nr_runnable;\n")
edit(FAIR_C,
"""\tif (rq->cfs.h_nr_running != 1)
\t\treturn false;
""",
"""\tif (rq->cfs.h_nr_runnable != 1)
\t\treturn false;
""")
edit(FAIR_C,
"\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_running;\n",
"\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_runnable;\n")
edit(FAIR_C,
"\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_running - local;\n",
"\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_runnable - local;\n")
edit(FAIR_C,
"""\tif ((env->idle != CPU_NOT_IDLE) &&
\t    (env->src_rq->cfs.h_nr_running == 1)) {
""",
"""\tif ((env->idle != CPU_NOT_IDLE) &&
\t    (env->src_rq->cfs.h_nr_runnable == 1)) {
""")
edit(FAIR_C,
"\t\tnr_running = rq->cfs.h_nr_running;\n",
"\t\tnr_running = rq->cfs.h_nr_runnable;\n")
edit(FAIR_C,
"\t\tif (rq->cfs.h_nr_running >= 1 && check_cpu_capacity(rq, sd)) {\n",
"\t\tif (rq->cfs.h_nr_runnable >= 1 && check_cpu_capacity(rq, sd)) {\n")
edit(FAIR_C,
"\tif (sync && cpu_rq(this_cpu)->nr_running == 1)\n",
"\tif (sync && (cpu_rq(this_cpu)->nr_running -\n\t\t     cfs_h_nr_delayed(cpu_rq(this_cpu))) == 1)\n")

# F16. switched_from/to: mainline switched_to WARNs on delayed
# (fair.c:13260); switched_from finish-and-clear is the fix2
# safety net for vendor class-change paths that bypass the core
# pre-dequeue.  BORE reset/reweight untouched.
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
edit(FAIR_C,
"""static void switched_to_fair(struct rq *rq, struct task_struct *p)
{
\tattach_task_cfs_rq(p);
""",
"""static void switched_to_fair(struct rq *rq, struct task_struct *p)
{
\tSCHED_WARN_ON(p->se.sched_delayed);

\tattach_task_cfs_rq(p);
""")

# F17. init_cfs_rq zeroing (group cfs_rqs are kzalloc'd, root is
# static; be explicit so a reused cfs_rq cannot carry stale counts).
edit(FAIR_C,
"""void init_cfs_rq(struct cfs_rq *cfs_rq)
{
\tcfs_rq->tasks_timeline = RB_ROOT_CACHED;
""",
"""void init_cfs_rq(struct cfs_rq *cfs_rq)
{
\tcfs_rq->h_nr_runnable = 0;
\tcfs_rq->tasks_timeline = RB_ROOT_CACHED;
""")

# --------------------------------------------------------------- debug.c

# D1. print_cfs_rq: runnable counter next to queued counters.
edit(DEBUG_C,
"""\tSEQ_printf(m, "  .%-30s: %d\\n", "h_nr_running", cfs_rq->h_nr_running);
""",
"""\tSEQ_printf(m, "  .%-30s: %d\\n", "h_nr_running", cfs_rq->h_nr_running);
\tSEQ_printf(m, "  .%-30s: %d\\n", "h_nr_runnable", cfs_rq->h_nr_runnable);
""")

# ----------------------------------------------------------------- core.c

# C1. uclamp_rq_inc takes flags, mainline core.c:1756-1782: only
# inc a delayed task that is being woken up (ENQUEUE_DELAYED, or
# the off-tree wakeup fallthrough in enqueue_task_fair).
edit(CORE_C,
"""static inline void uclamp_rq_inc(struct rq *rq, struct task_struct *p)
{
""",
"""static inline void uclamp_rq_inc(struct rq *rq, struct task_struct *p,
\t\t\t\t int flags)
{
""")
edit(CORE_C,
"""\tif (unlikely(!p->sched_class->uclamp_enabled))
\t\treturn;

\tif (p->se.sched_delayed)
\t\treturn;

\tfor_each_clamp_id(clamp_id)
\t\tuclamp_rq_inc_id(rq, p, clamp_id);
""",
"""\tif (unlikely(!p->sched_class->uclamp_enabled))
\t\treturn;

\t/* Only inc the delayed task which being woken up. */
\tif (p->se.sched_delayed && !(flags & ENQUEUE_DELAYED) &&
\t    !((flags & ENQUEUE_WAKEUP) && !p->se.on_rq))
\t\treturn;

\tfor_each_clamp_id(clamp_id)
\t\tuclamp_rq_inc_id(rq, p, clamp_id);
""")

edit(CORE_C,
"static inline void uclamp_rq_inc(struct rq *rq, struct task_struct *p) { }\n",
"static inline void uclamp_rq_inc(struct rq *rq, struct task_struct *p,\n"
"\t\t\t\t int flags) { }\n")

# C2. enqueue_task: mainline ordering (uclamp inc before class
# enqueue, core.c:2072-2093) with 6.1 quiet PSI/sched_info/vendor
# suppression kept (see header).  Wakeup of an off-tree delayed
# task is not quiet: PSI/vendor must see it become runnable.
edit(CORE_C,
"""\tbool quiet = p->se.sched_delayed && !(flags & ENQUEUE_DELAYED);

\tif (!(flags & ENQUEUE_NOCLOCK))
\t\tupdate_rq_clock(rq);

\tif (!(flags & ENQUEUE_RESTORE) && !quiet) {
\t\tsched_info_enqueue(rq, p);
\t\tpsi_enqueue(p, flags & ENQUEUE_WAKEUP);
\t}

\tif (!quiet)
\t\ttrace_android_rvh_enqueue_task(rq, p, flags);
\tp->sched_class->enqueue_task(rq, p, flags);
\t/*
\t * Must be after ->enqueue_task() because ENQUEUE_DELAYED can clear
\t * ->sched_delayed.
\t */
\tuclamp_rq_inc(rq, p);
\tif (!quiet)
""",
"""\tbool quiet = p->se.sched_delayed && !(flags & ENQUEUE_DELAYED) &&
\t\t     !((flags & ENQUEUE_WAKEUP) && !p->se.on_rq);

\tif (!(flags & ENQUEUE_NOCLOCK))
\t\tupdate_rq_clock(rq);

\tif (!(flags & ENQUEUE_RESTORE) && !quiet) {
\t\tsched_info_enqueue(rq, p);
\t\tpsi_enqueue(p, flags & ENQUEUE_WAKEUP);
\t}

\t/*
\t * Can be before ->enqueue_task() because uclamp considers the
\t * ENQUEUE_DELAYED task before its ->sched_delayed gets cleared
\t * in ->enqueue_task().
\t */
\tuclamp_rq_inc(rq, p, flags);

\tif (!quiet)
\t\ttrace_android_rvh_enqueue_task(rq, p, flags);
\tp->sched_class->enqueue_task(rq, p, flags);
\tif (!quiet)
""")

# C3. wait_task_inactive: force-finish a delayed task, mainline
# core.c:2291-2295 (v6.16 form, unconditional under rq lock).
edit(CORE_C,
"""\t\trq = task_rq_lock(p, &rf);
\t\ttrace_sched_wait_task(p);
\t\trunning = task_on_cpu(rq, p);
\t\tqueued = task_on_rq_queued(p);
""",
"""\t\trq = task_rq_lock(p, &rf);
\t\t/*
\t\t * If task is sched_delayed, force dequeue it, to avoid always
\t\t * hitting the tick timeout in the queued case.
\t\t */
\t\tif (p->se.sched_delayed)
\t\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED);
\t\ttrace_sched_wait_task(p);
\t\trunning = task_on_cpu(rq, p);
\t\tqueued = task_on_rq_queued(p);
""")

# C4. __sched_fork: child must not inherit sched_delayed (mainline
# only WARNs; clearing is harmless and covers init_idle).
edit(CORE_C,
"""\tp->se.vlag\t\t\t= 0;
\tp->se.rel_deadline\t\t= 0;
\tp->se.deadline\t\t\t= 0;
""",
"""\tp->se.vlag\t\t\t= 0;
\tp->se.rel_deadline\t\t= 0;
\tp->se.sched_delayed\t\t= 0;
\tp->se.deadline\t\t\t= 0;
""")

# C5. Class-change-only pre-dequeue of a delayed task
# (98442f0ccd82, mainline core.c:7244-7245 + syscalls.c
# __sched_setscheduler): same-class nice/PI keeps the task
# delayed-queued through the SAVE/MOVE cycle.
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

print("eevdf_mainline_delayed: done")
