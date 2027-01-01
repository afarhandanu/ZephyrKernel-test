#!/usr/bin/env python3
"""eevdf-mainline13: BORE RCU-walk cycle guard + RT/PI class-switch wakeup guard.

On top of eevdf-mainline12 (which includes mainline10 + idle drain guard):

Ramoops evidence 2027-01-01 (eevdf-mainline12, uptime ~2.65h):
hard freeze -> reboot_longkey. SYSTEM_LAST_KMSG shows:
  rcu: Tasks blocked on level-0 rcu_node (CPUs 0-7): P24209/1:b..l
  rcu: INFO: rcu_preempt detected expedited stalls on CPUs/tasks: { P24209 } 69193 jiffies
No mainline9/10/12 WARN fired, and CONFIG_RCU_BOOST=y (500ms) could not
unstick P24209 for 276+ seconds.

Two root causes fixed without disabling BORE or DELAY_DEQUEUE:

1. kernel/sched/bore.c (BORE 7.0.2, task_fork_bore() under rcu_read_lock()):
   - inherit_from_ancestor_hub() descends descendant->children via
     list_first_or_null_rcu() with NO depth limit and NO real_parent
     validation. Because children/sibling lists are mutated under
     tasklist_lock with non-RCU list_del_init()/list_move_tail() during
     exit/reparenting, a concurrent reparent or unlink can trap a forking
     task in an infinite loop inside rcu_read_lock() (rcu_read_lock_nesting=1,
     stuck in P<pid>/1:b..l forever even under RCU_BOOST).
   - Same upward ancestor climb has no depth cap / NULL guard, and
     count_children_upto2() lacks the real_parent check.
   Fix: keep sched_burst_inherit_type=2 fully active; add
   BURST_CACHE_DEPTH_LIMIT (32) and real_parent/self-loop checks on
   count_children_upto2(), upward climb, and downward leaf walk.

2. kernel/sched/core.c (rt_mutex_setprio() and __sched_setscheduler()):
   - mainline4 guarded pick_next_entity() against __block_task()'ing a
     sched_delayed task whose __state is already TASK_RUNNING (wakeup race),
     but rt_mutex_setprio() (used by rcu_boost!) and __sched_setscheduler()
     still called dequeue_task(DEQUEUE_SLEEP | DEQUEUE_DELAYED) unconditionally.
   - If a sched_delayed task has __state == TASK_RUNNING during a fair->RT
     boost, __block_task() sets p->on_rq = 0, so queued becomes 0 and the
     runnable task is permanently lost from the runqueue.
   Fix: if READ_ONCE(p->__state) == TASK_RUNNING while sched_delayed before
   a class switch, requeue it runnable via enqueue_task(ENQUEUE_DELAYED)
   instead of __block_task()-ing it, and also clear any lingering
   sched_delayed in __sched_setscheduler().

Every mandatory anchor must match exactly once or exit nonzero.
Requires mainline12 markers.
"""
import pathlib, sys

BORE = pathlib.Path("kernel/sched/bore.c")
CORE = pathlib.Path("kernel/sched/core.c")

def edit(path, old, new, label):
    s = path.read_text()
    n = s.count(old)
    if n != 1:
        sys.exit(f"eevdf-mainline13: anchor for {label} found {n} times in {path}, expected 1")
    path.write_text(s.replace(old, new))
    print(f"eevdf-mainline13: {label} ok")

bore = BORE.read_text()
core = CORE.read_text()
if "eevdf-mainline12: deactivate idle skipped" not in core:
    sys.exit("eevdf-mainline13: mainline12 marker missing in core.c (run mainline12 first)")
if "eevdf-mainline10: clear delayed on class switch" not in core:
    sys.exit("eevdf-mainline13: mainline10 marker missing in core.c (run mainline10 first)")
if "eevdf-mainline13" in bore or "eevdf-mainline13" in core:
    sys.exit("eevdf-mainline13: already applied")

# 1a. count_children_upto2: stop on concurrent reparent/unlink.
edit(BORE,
"""static inline u32 count_children_upto2(struct task_struct *p)
{
\tstruct task_struct *child;
\tu32 count = 0;

\tlist_for_each_entry_rcu(child, &p->children, sibling) {
\t\tif (++count >= 2)
\t\t\tbreak;
\t}
\treturn count;
}
""",
"""#define BURST_CACHE_DEPTH_LIMIT 32

static inline u32 count_children_upto2(struct task_struct *p)
{
\tstruct task_struct *child;
\tu32 count = 0;

\t/* eevdf-mainline13: stop on concurrent reparent/unlink under RCU. */
\tlist_for_each_entry_rcu(child, &p->children, sibling) {
\t\tif (rcu_access_pointer(child->real_parent) != p)
\t\t\tbreak;
\t\tif (++count >= 2)
\t\t\tbreak;
\t}
\treturn count;
}
""",
    "count_children_upto2 real_parent guard")

# 1b. inherit_from_ancestor_hub: bound upward climb.
edit(BORE,
"""\tfor (struct task_struct *next;
\t\t\t(next = rcu_dereference(ancestor->real_parent)) != ancestor &&
\t\t\tcount_children_upto2(ancestor) <= sole_child_count;
\t\t\tancestor = next, sole_child_count = 1) {}
""",
"""\t/* eevdf-mainline13: bound upward RCU climb against reparent cycles. */
\tfor (u32 depth = 0; depth < BURST_CACHE_DEPTH_LIMIT; depth++) {
\t\tstruct task_struct *next = rcu_dereference(ancestor->real_parent);

\t\tif (!next || next == ancestor ||
\t\t    count_children_upto2(ancestor) > sole_child_count)
\t\t\tbreak;
\t\tancestor = next;
\t\tsole_child_count = 1;
\t}
""",
    "inherit_from_ancestor_hub upward depth bound")

# 1c. inherit_from_ancestor_hub: bound downward leaf walk + verify real_parent.
edit(BORE,
"""\t\t\tstruct task_struct *descendant = direct_child;
\t\t\tfor (struct task_struct *next_descendant;
\t\t\t\t\t(next_descendant = list_first_or_null_rcu(
\t\t\t\t\t\t&descendant->children, struct task_struct, sibling));
\t\t\t\t\tdescendant = next_descendant) {}
""",
"""\t\t\t/* eevdf-mainline13: bound downward RCU leaf walk and verify
\t\t\t * real_parent; non-RCU reparent/unlink can otherwise cycle
\t\t\t * forever inside rcu_read_lock() (P<pid>/1:b..l RCU stall). */
\t\t\tstruct task_struct *descendant = direct_child;
\t\t\tfor (u32 depth = 0; depth < BURST_CACHE_DEPTH_LIMIT; depth++) {
\t\t\t\tstruct task_struct *next_descendant =
\t\t\t\t\tlist_first_or_null_rcu(&descendant->children,
\t\t\t\t\t\tstruct task_struct, sibling);
\t\t\t\tif (!next_descendant || next_descendant == descendant ||
\t\t\t\t    rcu_access_pointer(next_descendant->real_parent) != descendant)
\t\t\t\t\tbreak;
\t\t\t\tdescendant = next_descendant;
\t\t\t}
""",
    "inherit_from_ancestor_hub downward cycle/depth guard")

# 2a. rt_mutex_setprio: never __block_task a TASK_RUNNING delayed task.
edit(CORE,
"""\tif (prev_class != next_class && p->se.sched_delayed &&
\t    prev_class == &fair_sched_class && task_on_rq_queued(p) &&
\t    p->se.on_rq) {
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);
\t\t/* eevdf-mainline10: clear delayed on class switch. The
\t\t * dequeue above reconciled the fair accounting; make sure
\t\t * no sched_delayed state leaks into the RT class. */
\t\tif (p->se.sched_delayed) {
\t\t\tWARN_ONCE(1, "eevdf-mainline10: class-switch guard hit comm=%s pid=%d\\n",
\t\t\t\t  p->comm, p->pid);
\t\t\tp->se.sched_delayed = false;
\t\t}
\t} else if (prev_class != next_class && p->se.sched_delayed &&""",
"""\tif (prev_class != next_class && p->se.sched_delayed &&
\t    prev_class == &fair_sched_class && task_on_rq_queued(p) &&
\t    p->se.on_rq) {
\t\t/* eevdf-mainline13: if a wakeup raced (TASK_RUNNING),
\t\t * requeue runnable so it migrates cleanly to RT/DL
\t\t * instead of __block_task() losing it off-rq. */
\t\tif (READ_ONCE(p->__state) == TASK_RUNNING) {
\t\t\tWARN_ONCE(1, "eevdf-mainline13: rt_mutex_setprio requeue running delayed comm=%s pid=%d\\n",
\t\t\t\t  p->comm, p->pid);
\t\t\tenqueue_task(rq, p, ENQUEUE_NOCLOCK | ENQUEUE_WAKEUP | ENQUEUE_DELAYED);
\t\t} else {
\t\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);
\t\t}
\t\t/* eevdf-mainline10: clear delayed on class switch. The
\t\t * dequeue/requeue above reconciled fair accounting; make sure
\t\t * no sched_delayed state leaks into the RT class. */
\t\tif (p->se.sched_delayed) {
\t\t\tWARN_ONCE(1, "eevdf-mainline10: class-switch guard hit comm=%s pid=%d\\n",
\t\t\t\t  p->comm, p->pid);
\t\t\tp->se.sched_delayed = false;
\t\t}
\t} else if (prev_class != next_class && p->se.sched_delayed &&""",
    "rt_mutex_setprio running-delayed requeue guard")

# 2b. __sched_setscheduler: same TASK_RUNNING requeue + delayed clear guard.
edit(CORE,
"""\tif (p->sched_class != __setscheduler_class(p, newprio) &&
\t    p->se.sched_delayed && p->sched_class == &fair_sched_class &&
\t    task_on_rq_queued(p) && p->se.on_rq)
\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);
\telse if (p->sched_class != __setscheduler_class(p, newprio) &&""",
"""\tif (p->sched_class != __setscheduler_class(p, newprio) &&
\t    p->se.sched_delayed && p->sched_class == &fair_sched_class &&
\t    task_on_rq_queued(p) && p->se.on_rq) {
\t\t/* eevdf-mainline13: requeue runnable if wakeup raced. */
\t\tif (READ_ONCE(p->__state) == TASK_RUNNING) {
\t\t\tWARN_ONCE(1, "eevdf-mainline13: setscheduler requeue running delayed comm=%s pid=%d\\n",
\t\t\t\t  p->comm, p->pid);
\t\t\tenqueue_task(rq, p, ENQUEUE_NOCLOCK | ENQUEUE_WAKEUP | ENQUEUE_DELAYED);
\t\t} else {
\t\t\tdequeue_task(rq, p, DEQUEUE_SLEEP | DEQUEUE_DELAYED | DEQUEUE_NOCLOCK);
\t\t}
\t\tif (p->se.sched_delayed)
\t\t\tp->se.sched_delayed = false;
\t} else if (p->sched_class != __setscheduler_class(p, newprio) &&""",
    "__sched_setscheduler running-delayed requeue guard")

print("eevdf-mainline13: done")
