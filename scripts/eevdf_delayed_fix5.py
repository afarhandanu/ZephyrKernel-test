#!/usr/bin/env python3
"""EEVDF delayed-dequeue fix5: embed nr_delayed accounting.

Run AFTER eevdf_delayed_fix4.py.  Delayed dequeue stays ON.

SAGA accounting is mainline 6.12 semantics: delayed sleepers are
counted in cfs_rq->nr_running, h_nr_running and rq->nr_running,
with no runnable/queued split.  Mainline added the split in 6.14
(Guittot series: 76f2f783294d h_nr_delayed, c2a295bffeaf
h_nr_runnable, 1a49104496d3 consumers).  This ports the 76f2
h_nr_delayed form: existing counters stay "queued", runnable is
derived (h_nr_running - h_nr_delayed).

Storage, KMI-safe: nr_delayed + h_nr_delayed live in the existing
28-byte hole in struct cfs_rq after nr_spread_over (offset 100,
before sched_avg at 128 under zephyr_defconfig), hidden from
genksyms with the same __GENKSYMS__ trick SAGA used for
avg_vruntime/avg_load over last/skip.  sizeof/offsetof/CRC are
identical to stock; vendor modules keep their compiled offsets.
rq->nr_running semantics are NOT changed (mainline 1a49104496d3:
delayed dequeue is meaningless at core level); rq runnable is
derived as nr_running - cfs.h_nr_delayed, clamped for lockless
remote readers.

Accounting hooks (invariant: nr_delayed == delayed entities
counted in this cfs_rq->nr_running; h_nr_delayed == delayed
tasks counted in this cfs_rq->h_nr_running):
 H1 become delayed while counted (dequeue_entity early return):
    leaf nr_delayed++, hierarchy h_nr_delayed++ (stop at throttle)
 H2 requeue on wakeup: leaf--, hierarchy--
 H3 real dequeue while delayed (finish or transit):
    leaf-- in dequeue_entity, hierarchy-- in dequeue_entities
    loops (partitioned like h_nr_running, no double subtract)
 H4 transit re-enqueue while delayed: leaf++ in enqueue_entity,
    hierarchy++ in enqueue_task_fair loops
 throttle/unthrottle: delayed_delta mirrored on ancestors.
No accounting at switched_from/fork/off-tree-clear flag writes:
those entities are counted nowhere.

Consumers switched to runnable (mainline 1a49 list + aa3ee):
 update_numa_stats, sched_reduced_capacity, update_sg_lb_stats
 and update_sg_wakeup_stats sum_h, need_active_balance,
 wake_affine_idle sync test, yield_task_fair, update_deadline
 leaf test, debug print.
Deliberately NOT switched (mainline kept queued): pick gate
sched_fair_runnable (delayed-only rq must enter pick to finish
them), place_entity PLACE_LAG, hrtick, idle_cpu, sum_nr_running,
can_stop_tick, entity_eligible/avg.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_delayed_fix5: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_delayed_fix5: patched {path}")

FAIR_C = "kernel/sched/fair.c"
SCHED_H = "kernel/sched/sched.h"
DEBUG_C = "kernel/sched/debug.c"

# 1. sched.h: fields in cfs_rq hole, genksyms-hidden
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
\t * DELAY_DEQUEUE accounting (mainline 76f2f783294d form):
\t * delayed sleepers counted in nr_running/h_nr_running.
\t * Lives in the existing hole before avg; genksyms must not
\t * see it or cfs_rq CRCs change (same trick as avg_vruntime
\t * over last/skip above).  Layout is identical to stock.
\t */
\tunsigned int\t\tnr_delayed;
\tunsigned int\t\th_nr_delayed;
#endif
""")

# 2. sched.h: runnable helpers next to sched_fair_runnable (gate stays queued)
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

static inline unsigned int cfs_h_nr_runnable(struct cfs_rq *cfs_rq)
{
\tunsigned int queued = READ_ONCE(cfs_rq->h_nr_running);
\tunsigned int delayed = READ_ONCE(cfs_rq->h_nr_delayed);

\treturn queued > delayed ? queued - delayed : 0;
}

static inline unsigned int rq_nr_runnable(struct rq *rq)
{
\tunsigned int queued = READ_ONCE(rq->nr_running);
\tunsigned int delayed = READ_ONCE(rq->cfs.h_nr_delayed);

\treturn queued > delayed ? queued - delayed : 0;
}
""")

# 3. fair.c: hierarchy helpers + H1 become delayed
edit(FAIR_C,
"""static inline void finish_delayed_dequeue_entity(struct sched_entity *se)
{
\tse->sched_delayed = 0;
\tif (SAGA_DELAY_ZERO && se->vlag > 0)
\t\tse->vlag = 0;
}
""",
"""static inline void finish_delayed_dequeue_entity(struct sched_entity *se)
{
\tse->sched_delayed = 0;
\tif (SAGA_DELAY_ZERO && se->vlag > 0)
\t\tse->vlag = 0;
}

/*
 * nr_delayed/h_nr_delayed accounting (fix5).  Hierarchy walks
 * stop at a throttled cfs_rq: ancestors above a throttle already
 * had the counts subtracted by throttle_cfs_rq().
 * cfs_rq_throttled() is defined further down fair.c.
 */
static inline int cfs_rq_throttled(struct cfs_rq *cfs_rq);

static void delayed_hierarchy_add(struct sched_entity *se, int delta)
{
\tfor_each_sched_entity(se) {
\t\tstruct cfs_rq *cfs_rq = cfs_rq_of(se);

\t\tcfs_rq->h_nr_delayed += delta;
\t\tSCHED_WARN_ON((int)cfs_rq->h_nr_delayed < 0);
\t\tif (cfs_rq_throttled(cfs_rq))
\t\t\tbreak;
\t}
}
""")

edit(FAIR_C,
"""\t\t\tupdate_load_avg(cfs_rq, se, 0);
\t\t\tse->sched_delayed = 1;
\t\t\treturn false;
""",
"""\t\t\tupdate_load_avg(cfs_rq, se, 0);
\t\t\tif (!se->sched_delayed) {
\t\t\t\tse->sched_delayed = 1;
\t\t\t\tcfs_rq->nr_delayed++;
\t\t\t\tdelayed_hierarchy_add(se, 1);
\t\t\t}
\t\t\treturn false;
""")

# 4. H3 leaf dec on real dequeue while delayed
edit(FAIR_C,
"""\tif (se != cfs_rq->curr)
\t\t__dequeue_entity(cfs_rq, se);
\tse->on_rq = 0;
\taccount_entity_dequeue(cfs_rq, se);
""",
"""\tif (se != cfs_rq->curr)
\t\t__dequeue_entity(cfs_rq, se);
\tif (se->sched_delayed && se->on_rq) {
\t\tcfs_rq->nr_delayed--;
\t\tSCHED_WARN_ON((int)cfs_rq->nr_delayed < 0);
\t}
\tse->on_rq = 0;
\taccount_entity_dequeue(cfs_rq, se);
""")

# 5. H4 leaf inc on transit re-enqueue while delayed.
#    enqueue_entity account point:
edit(FAIR_C,
"""\tif (!curr)
\t\t__enqueue_entity(cfs_rq, se);
\tse->on_rq = 1;
""",
"""\tif (!curr)
\t\t__enqueue_entity(cfs_rq, se);
\tif (se->sched_delayed && !se->on_rq)
\t\tcfs_rq->nr_delayed++;
\tse->on_rq = 1;
""")

# 6. H2 requeue dec
edit(FAIR_C,
"""\tupdate_load_avg(cfs_rq, se, 0);
\tse->sched_delayed = 0;
}
""",
"""\tupdate_load_avg(cfs_rq, se, 0);
\tcfs_rq->nr_delayed--;
\tSCHED_WARN_ON((int)cfs_rq->nr_delayed < 0);
\tdelayed_hierarchy_add(se, -1);
\tse->sched_delayed = 0;
}
""")

# 7. enqueue_task_fair hierarchy inc (transit row)
edit(FAIR_C,
"""\tstruct cfs_rq *cfs_rq;
\tstruct sched_entity *se = &p->se;
\tint idle_h_nr_running = task_has_idle_policy(p);
\tint task_new = !(flags & ENQUEUE_WAKEUP);
""",
"""\tstruct cfs_rq *cfs_rq;
\tstruct sched_entity *se = &p->se;
\tint idle_h_nr_running = task_has_idle_policy(p);
\tint h_nr_delayed = se->sched_delayed && !(flags & ENQUEUE_DELAYED);
\tint task_new = !(flags & ENQUEUE_WAKEUP);
""")

# both enqueue loops share the h_nr_running++ text: handle via count check
src = open(FAIR_C).read()
old = """\t\tcfs_rq->h_nr_running++;
\t\tcfs_rq->idle_h_nr_running += idle_h_nr_running;
"""
new = """\t\tcfs_rq->h_nr_running++;
\t\tcfs_rq->h_nr_delayed += h_nr_delayed;
\t\tcfs_rq->idle_h_nr_running += idle_h_nr_running;
"""
n = src.count(old)
if n != 2:
    sys.exit(f"eevdf_delayed_fix5: enqueue loops: expected 2, found {n}")
open(FAIR_C, "w").write(src.replace(old, new))
print("eevdf_delayed_fix5: patched enqueue loops")

# 8. dequeue_entities hierarchy dec (finish or transit)
edit(FAIR_C,
"""\tint idle_h_nr_running = 0;
\tint h_nr_running = 0;
\tstruct cfs_rq *cfs_rq;
\tint ret = 0;

\tif (entity_is_task(se)) {
\t\tp = task_of(se);
\t\th_nr_running = 1;
\t\tidle_h_nr_running = task_has_idle_policy(p);
\t}
""",
"""\tint idle_h_nr_running = 0;
\tint h_nr_running = 0;
\tint h_nr_delayed = 0;
\tstruct cfs_rq *cfs_rq;
\tint ret = 0;

\tif (entity_is_task(se)) {
\t\tp = task_of(se);
\t\th_nr_running = 1;
\t\tidle_h_nr_running = task_has_idle_policy(p);
\t\t/* Delayed counted in h_nr_running leaves with us. */
\t\th_nr_delayed = se->sched_delayed && se->on_rq;
\t}
""")

src = open(FAIR_C).read()
old = """\t\tcfs_rq->h_nr_running -= h_nr_running;
\t\tcfs_rq->idle_h_nr_running -= idle_h_nr_running;
"""
new = """\t\tcfs_rq->h_nr_running -= h_nr_running;
\t\tcfs_rq->h_nr_delayed -= h_nr_delayed;
\t\tcfs_rq->idle_h_nr_running -= idle_h_nr_running;
"""
n = src.count(old)
if n != 2:
    sys.exit(f"eevdf_delayed_fix5: dequeue loops: expected 2, found {n}")
open(FAIR_C, "w").write(src.replace(old, new))
print("eevdf_delayed_fix5: patched dequeue loops")

# 9. throttle/unthrottle delayed_delta (compiled out with
#    CFS_BANDWIDTH=n today; kept correct if config flips)
# throttle ancestor loops subtract h_nr_running in two
# partitioned loops; mirror with h_nr_delayed via loop edits below.
src = open(FAIR_C).read()
old = """\t\tqcfs_rq->h_nr_running -= task_delta;
\t\tqcfs_rq->idle_h_nr_running -= idle_task_delta;
"""
new = """\t\tqcfs_rq->h_nr_running -= task_delta;
\t\tqcfs_rq->h_nr_delayed -= cfs_rq->h_nr_delayed;
\t\tqcfs_rq->idle_h_nr_running -= idle_task_delta;
"""
n = src.count(old)
if n != 2:
    sys.exit(f"eevdf_delayed_fix5: throttle loops: expected 2, found {n}")
open(FAIR_C, "w").write(src.replace(old, new))
print("eevdf_delayed_fix5: patched throttle loops")

src = open(FAIR_C).read()
old = """\t\tqcfs_rq->h_nr_running += task_delta;
\t\tqcfs_rq->idle_h_nr_running += idle_task_delta;
"""
new = """\t\tqcfs_rq->h_nr_running += task_delta;
\t\tqcfs_rq->h_nr_delayed += cfs_rq->h_nr_delayed;
\t\tqcfs_rq->idle_h_nr_running += idle_task_delta;
"""
n = src.count(old)
if n != 2:
    sys.exit(f"eevdf_delayed_fix5: unthrottle loops: expected 2, found {n}")
open(FAIR_C, "w").write(src.replace(old, new))
print("eevdf_delayed_fix5: patched unthrottle loops")

# 10. init zeroing (group cfs_rqs are kzalloc'd, root is static;
#     be explicit so a reused cfs_rq cannot carry stale counts)
edit(FAIR_C,
"""void init_cfs_rq(struct cfs_rq *cfs_rq)
{
\tcfs_rq->tasks_timeline = RB_ROOT_CACHED;
""",
"""void init_cfs_rq(struct cfs_rq *cfs_rq)
{
\tcfs_rq->nr_delayed = 0;
\tcfs_rq->h_nr_delayed = 0;
\tcfs_rq->tasks_timeline = RB_ROOT_CACHED;
""")

# 11. consumers -> runnable
edit(FAIR_C,
"\t\tns->nr_running += rq->cfs.h_nr_running;\n",
"\t\tns->nr_running += cfs_h_nr_runnable(&rq->cfs);\n")

edit(FAIR_C,
"""\tif (rq->cfs.h_nr_running != 1)
\t\treturn false;
""",
"""\tif (cfs_h_nr_runnable(&rq->cfs) != 1)
\t\treturn false;
""")

edit(FAIR_C,
"\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_running;\n",
"\t\tsgs->sum_h_nr_running += cfs_h_nr_runnable(&rq->cfs);\n")

edit(FAIR_C,
"\t\tsgs->sum_h_nr_running += rq->cfs.h_nr_running - local;\n",
"\t\tsgs->sum_h_nr_running += cfs_h_nr_runnable(&rq->cfs) - local;\n")

edit(FAIR_C,
"""\tif ((env->idle != CPU_NOT_IDLE) &&
\t    (env->src_rq->cfs.h_nr_running == 1)) {
""",
"""\tif ((env->idle != CPU_NOT_IDLE) &&
\t    (cfs_h_nr_runnable(&env->src_rq->cfs) == 1)) {
""")

edit(FAIR_C,
"\tif (sync && cpu_rq(this_cpu)->nr_running == 1)\n",
"\tif (sync && rq_nr_runnable(cpu_rq(this_cpu)) == 1)\n")

# yield_task_fair (BORE build: the rq->nr_running==1 early return
# is inside #ifndef CONFIG_SCHED_BORE; convert both yield sites)
src = open(FAIR_C).read()
old = "\tif (unlikely(rq->nr_running == 1))\n"
n = src.count(old)
if n != 2:
    sys.exit(f"eevdf_delayed_fix5: yield sites: expected 2, found {n}")
open(FAIR_C, "w").write(src.replace(old,
    "\tif (unlikely(rq_nr_runnable(rq) == 1))\n"))
print("eevdf_delayed_fix5: patched yield sites")

# update_deadline leaf test
edit(FAIR_C,
"\tif (cfs_rq->nr_running > 1) {\n",
"\tif (cfs_rq->nr_running - cfs_rq->nr_delayed > 1) {\n")

# 12. debug print
edit(DEBUG_C,
"""\tSEQ_printf(m, "  .%-30s: %d\\n", "nr_spread_over",
\t\t\tcfs_rq->nr_spread_over);
""",
"""\tSEQ_printf(m, "  .%-30s: %d\\n", "nr_spread_over",
\t\t\tcfs_rq->nr_spread_over);
\tSEQ_printf(m, "  .%-30s: %u\\n", "nr_delayed",
\t\t\tcfs_rq->nr_delayed);
\tSEQ_printf(m, "  .%-30s: %u\\n", "h_nr_delayed",
\t\t\tcfs_rq->h_nr_delayed);
""")

print("eevdf_delayed_fix5: done")
