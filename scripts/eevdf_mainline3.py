#!/usr/bin/env python3
"""eevdf-mainline3: orphan nr=1 fix on top of eevdf_mainline2.py.

Ramoops (20261221_0352 eevdf-mainline2, HyperOS 4): bootloop,
WARN at 17.345s "eevdf-mainline2: pick_next no progress nr=1 h=1",
several CPUs stuck ~17.34-17.37s.  The progress guard works
(escape to idle instead of rq-lock spin), but root cfs_rq holds
nr_running=1 h_nr_running=1 with nothing pickable: the counted
entity is neither curr-on_rq nor in the rb-tree.  Mainline's
representation invariant is

    nr_queued == (# entities in tree) + (curr && curr->on_rq)

and pick_eevdf() has an nr_queued==1 shortcut returning
curr-or-leftmost unconditionally.  The SAGA/6.1 tree breaks the
invariant in vendor-shaped paths mainline does not have:

1. dequeue_entity() only cleared cfs_rq->curr on DEQUEUE_DELAYED.
   A plain dequeue of curr (group entity finished under a delayed
   leaf, throttle, class change) left a stale curr pointer with
   on_rq=0.  A later enqueue_entity() of that entity took the
   curr-skip branch: account_entity_enqueue() nr_running++ but
   no __enqueue_entity(), so the entity is counted, not in tree,
   and curr only by stale pointer.  Fix: clear curr on every
   real dequeue; enqueue_entity() treats curr==se && !se->on_rq
   as stale (clear pointer, enqueue into tree normally).

2. Vendor replace_next_task_fair repick (simple path) returned p
   via goto done without set_next_entity() chain: curr chain
   never installed.  When p later blocks delayed (still in tree)
   and is put_prev_entity()'d, prev->on_rq triggered a duplicate
   __enqueue_entity() rb_add of an already-linked node, losing
   the entity from the tree while nr_running stays 1.
   Fix: install set_next chain on repick like the normal simple
   pick; put_prev_entity() only __enqueue_entity()s prev when
   prev == cfs_rq->curr (curr is the not-in-tree representation),
   and only clears curr when curr == prev.

3. set_next_entity() rb-erased se whenever se->on_rq, including
   se == curr (already out of tree: vendor/interleaved paths),
   corrupting the cached rb_root.  Fix: erase only se != curr.

4. Wakeup enqueue of an on-rq delayed task without
   ENQUEUE_DELAYED fell into the hierarchy loops: requeue at the
   leaf break, then second loop h_nr_running++/add_nr_running()
   double-counted an already-queued task.  Fix: treat as
   ENQUEUE_DELAYED (requeue + return), as ttwu_runnable does.

5. pick_eevdf() sole-entity shortcut (mainline): nr_running==1
   returns curr-on_rq or leftmost before eligibility/BORE
   protect-slice search, so a sole delayed curr is always
   returned and finished by pick_next_entity() with progress.

Diagnostics: progress-guard WARNs now print cpu, rq curr comm,
root curr/leftmost/next state, h_nr_runnable and rq->nr_running
so a recurrence identifies the orphan shape in one line.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline3: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline3: patched {path}")

FAIR_C = "kernel/sched/fair.c"

_src = open(FAIR_C).read()
if "eevdf-mainline2: pick_next no progress" not in _src or \
   "eevdf-mainline3" in _src:
    sys.exit("eevdf_mainline3: fair.c not in eevdf-mainline2 state, refusing")

# 5. pick_eevdf sole-entity shortcut (mainline).
edit(FAIR_C,
"""static struct sched_entity *pick_eevdf(struct cfs_rq *cfs_rq)
{
\tstruct sched_entity *se = __pick_eevdf(cfs_rq);
""",
"""static struct sched_entity *pick_eevdf(struct cfs_rq *cfs_rq)
{
\tstruct sched_entity *se;

\t/* eevdf-mainline3: sole entity is curr-on_rq or leftmost. */
\tif (cfs_rq->nr_running == 1) {
\t\tstruct sched_entity *curr = cfs_rq->curr;

\t\treturn curr && curr->on_rq ? curr :
\t\t\t__pick_first_entity(cfs_rq);
\t}

\tse = __pick_eevdf(cfs_rq);
""")

# 1b. enqueue_entity: stale curr is not the curr representation.
edit(FAIR_C,
"""enqueue_entity(struct cfs_rq *cfs_rq, struct sched_entity *se, int flags)
{
\tbool curr = cfs_rq->curr == se;
""",
"""enqueue_entity(struct cfs_rq *cfs_rq, struct sched_entity *se, int flags)
{
\tbool curr = cfs_rq->curr == se && se->on_rq;

\t/* eevdf-mainline3: stale curr pointer, enqueue into tree. */
\tif (cfs_rq->curr == se && !se->on_rq)
\t\tcfs_rq->curr = NULL;
""")

# 1a. dequeue_entity: clear curr on every real dequeue.
edit(FAIR_C,
"""\tif (flags & DEQUEUE_DELAYED) {
\t\tfinish_delayed_dequeue_entity(se);
\t\tif (cfs_rq->curr == se)
\t\t\tcfs_rq->curr = NULL;
\t}
""",
"""\tif (flags & DEQUEUE_DELAYED)
\t\tfinish_delayed_dequeue_entity(se);

\t/* eevdf-mainline3: never leave a stale curr behind. */
\tif (cfs_rq->curr == se && !(flags & DEQUEUE_SAVE))
\t\tcfs_rq->curr = NULL;
""")

# 3. set_next_entity: curr==se early return (double rb_erase of a
# detached node corrupts the timeline), recover curr overwrite.
edit(FAIR_C,
"""void set_next_entity(struct cfs_rq *cfs_rq, struct sched_entity *se)
{
\t/* eevdf-mainline2: orphan-curr detector. */
\tSCHED_WARN_ON(cfs_rq->curr && cfs_rq->curr != se);
\tclear_buddies(cfs_rq, se);
""",
"""void set_next_entity(struct cfs_rq *cfs_rq, struct sched_entity *se)
{
\t/* eevdf-mainline2: orphan-curr detector. */
\tSCHED_WARN_ON(cfs_rq->curr && cfs_rq->curr != se);
\tclear_buddies(cfs_rq, se);

\t/* eevdf-mainline3: already curr, already out of tree. */
\tif (cfs_rq->curr == se)
\t\treturn;

\t/* eevdf-mainline3: never orphan a live curr by overwriting. */
\tif (cfs_rq->curr && cfs_rq->curr->on_rq)
\t\t__enqueue_entity(cfs_rq, cfs_rq->curr);
""")

# 2b. put_prev_entity: only curr goes back into the tree.
edit(FAIR_C,
"""\tSCHED_WARN_ON(cfs_rq->curr && cfs_rq->curr != prev);
\tif (prev->on_rq) {
\t\tupdate_stats_wait_start_fair(cfs_rq, prev);
\t\t/* Put 'current' back into the tree. */
\t\t__enqueue_entity(cfs_rq, prev);
\t\t/* in !on_rq case, update occurred at dequeue */
\t\tupdate_load_avg(cfs_rq, prev, 0);
\t}
\tcfs_rq->curr = NULL;
""",
"""\tSCHED_WARN_ON(cfs_rq->curr && cfs_rq->curr != prev);
\tif (prev->on_rq && prev == cfs_rq->curr) {
\t\tupdate_stats_wait_start_fair(cfs_rq, prev);
\t\t/* Put 'current' back into the tree. */
\t\t__enqueue_entity(cfs_rq, prev);
\t\t/* in !on_rq case, update occurred at dequeue */
\t\tupdate_load_avg(cfs_rq, prev, 0);
\t} else if (prev->on_rq) {
\t\t/*
\t\t * eevdf-mainline3: prev on_rq but not curr is already
\t\t * in the tree (delayed / vendor repick); a duplicate
\t\t * __enqueue_entity() would lose it from the tree.
\t\t */
\t\tWARN_ONCE(1, "eevdf-mainline3: put_prev non-curr on_rq nr=%u delayed=%d\\n",
\t\t\t  cfs_rq->nr_running, prev->sched_delayed);
\t}
\tif (cfs_rq->curr == prev)
\t\tcfs_rq->curr = NULL;
""")

# 4. Wakeup of on-rq delayed task without ENQUEUE_DELAYED.
edit(FAIR_C,
"""\t/* eevdf-mainline2: already enqueued by a racing wakeup. */
\tif (se->on_rq && !se->sched_delayed)
\t\treturn;
""",
"""\t/* eevdf-mainline2: already enqueued by a racing wakeup. */
\tif (se->on_rq && !se->sched_delayed)
\t\treturn;

\t/*
\t * eevdf-mainline3: wakeup of a queued delayed task is a
\t * requeue, never a second hierarchy enqueue (double count).
\t */
\tif (se->on_rq && se->sched_delayed && (flags & ENQUEUE_WAKEUP)) {
\t\trequeue_delayed_entity(se);
\t\treturn;
\t}
""")

# 2a. Simple repick: install set_next chain before done.
edit(FAIR_C,
"""\tif (repick && p)
\t\tse = &p->se;
\tif (repick)
\t\tgoto done;
""",
"""\tif (repick && p)
\t\tse = &p->se;
\tif (repick) {
\t\t/* eevdf-mainline3: curr chain must be installed. */
\t\tfor_each_sched_entity(se)
\t\t\tset_next_entity(cfs_rq_of(se), se);
\t\tgoto done;
\t}
""")

# Diagnostics: richer progress-guard WARNs.
for _where in ("pick_task", "pick_next", "simple pick"):
    edit(FAIR_C,
f"""\t\t\t\tWARN_ONCE(1, "eevdf-mainline2: {_where} no progress nr=%u h=%u\\n",
\t\t\t\t\t  rq->cfs.nr_running, rq->cfs.h_nr_running);
""" if _where != "simple pick" else
"""\t\t\tWARN_ONCE(1, "eevdf-mainline2: simple pick no progress nr=%u h=%u\\n",
\t\t\t\t  rq->cfs.nr_running, rq->cfs.h_nr_running);
""",
f"""\t\t\t\tWARN_ONCE(1, "eevdf-mainline3: {_where} no progress cpu=%d nr=%u h=%u hr=%u rq_nr=%u curr=%p curr_onrq=%d curr_delayed=%d left=%p next=%p rqcurr=%s\\n",
\t\t\t\t\t  cpu_of(rq), rq->cfs.nr_running,
\t\t\t\t\t  rq->cfs.h_nr_running, rq->cfs.h_nr_runnable,
\t\t\t\t\t  rq->nr_running, rq->cfs.curr,
\t\t\t\t\t  rq->cfs.curr ? rq->cfs.curr->on_rq : -1,
\t\t\t\t\t  rq->cfs.curr ? rq->cfs.curr->sched_delayed : -1,
\t\t\t\t\t  __pick_first_entity(&rq->cfs), rq->cfs.next,
\t\t\t\t\t  rq->curr->comm);
""" if _where != "simple pick" else
"""\t\t\tWARN_ONCE(1, "eevdf-mainline3: simple pick no progress cpu=%d nr=%u h=%u hr=%u rq_nr=%u curr=%p curr_onrq=%d curr_delayed=%d left=%p next=%p rqcurr=%s\\n",
\t\t\t\t  cpu_of(rq), rq->cfs.nr_running,
\t\t\t\t  rq->cfs.h_nr_running, rq->cfs.h_nr_runnable,
\t\t\t\t  rq->nr_running, rq->cfs.curr,
\t\t\t\t  rq->cfs.curr ? rq->cfs.curr->on_rq : -1,
\t\t\t\t  rq->cfs.curr ? rq->cfs.curr->sched_delayed : -1,
\t\t\t\t  __pick_first_entity(&rq->cfs), rq->cfs.next,
\t\t\t\t  rq->curr->comm);
""")

print("eevdf_mainline3: done")
