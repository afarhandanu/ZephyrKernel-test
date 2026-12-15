#!/usr/bin/env python3
"""Bring SAGA's EEVDF+BORE 7.0.1 up to BORE 7.0.2 (functional changes only).

Run from the kernel tree root, after the SAGA eevdf-bore patch and
scripts/bore_701.py have been applied. Ports the code delta between
firelzrd/bore-scheduler 7.0.1 and 7.0.2 (stable) to SAGA's 6.1 layout:

  1. bore.c: stop child scans when a child's real_parent no longer
     matches (reparenting race), in both inherit paths.
  2. bore.c: sole-descendant walk as a for loop (same semantics,
     upstream form).
  3. bore.c: clear the subtree/group burst caches at fork. SAGA keeps
     the group cache in signal_struct (shared by threads), so it is
     only cleared for a new thread group, not on CLONE_THREAD.
  4. bore.c: readjust_all_task_weights() walks every thread, not only
     thread-group leaders.
  5. fair.c: no wakeup credit for a delayed entity, and the credit is
     subtracted directly again (7.0.2 dropped 7.0.1's calc_delta_fair
     conversion).
  6. fair.c: reweight after reset_task_bore() in switched_to_fair()
     (upstream set_load_weight() is static in core.c on 6.1, so the
     equivalent reweight_task() with the BORE effective prio is used).

The 7.0.2 delayed-dequeue credit guard (!(flags & DEQUEUE_DELAYED))
is already present in SAGA's patch, so it is only verified.
Every edit must match exactly once, otherwise the build stops.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"bore_702: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"bore_702: patched {path}")

BORE_C = "kernel/sched/bore.c"
FAIR_C = "kernel/sched/fair.c"
BORE_H = "include/linux/sched/bore.h"

if "(flags & DEQUEUE_SLEEP) && !(flags & DEQUEUE_DELAYED)" not in open(FAIR_C).read():
    sys.exit("bore_702: delayed-dequeue credit guard not found in fair.c")

edit(BORE_C,
"""\t\tfor_each_child_task(parent, child) {
\t\t\tif (count >= BURST_CACHE_SAMPLE_LIMIT) break;
""",
"""\t\tfor_each_child_task(parent, child) {
\t\t\tif (rcu_access_pointer(child->real_parent) != parent) break;
\t\t\tif (count >= BURST_CACHE_SAMPLE_LIMIT) break;
""")

edit(BORE_C,
"""\t\tfor_each_child_task(ancestor, direct_child) {
\t\t\tif (count >= BURST_CACHE_SAMPLE_LIMIT) break;
""",
"""\t\tfor_each_child_task(ancestor, direct_child) {
\t\t\tif (rcu_access_pointer(direct_child->real_parent) != ancestor) break;
\t\t\tif (count >= BURST_CACHE_SAMPLE_LIMIT) break;
""")

edit(BORE_C,
"""\t\t\tstruct task_struct *descendant = direct_child;
\t\t\twhile (count_children_upto2(descendant) == 1) {
\t\t\t\tstruct task_struct *next_descendant =
\t\t\t\t\tlist_first_or_null_rcu(&descendant->children,
\t\t\t\t\t\t\t\t\t\t\tstruct task_struct, sibling);
\t\t\t\tif (!next_descendant) break;
\t\t\t\tdescendant = next_descendant;
\t\t\t}
""",
"""\t\t\tstruct task_struct *descendant = direct_child;
\t\t\tfor (struct task_struct *next_descendant;
\t\t\t\t\t(next_descendant = list_first_or_null_rcu(
\t\t\t\t\t\t&descendant->children, struct task_struct, sibling));
\t\t\t\t\tdescendant = next_descendant) {}
""")

edit(BORE_C,
"""\tp->rt.bore_ms.stop_update   = false;
\tp->rt.bore_ms.futex_waiting = false;
\tupdate_penalty(p);
""",
"""\tp->rt.bore_ms.stop_update   = false;
\tp->rt.bore_ms.futex_waiting = false;
\tp->rt.bore_subtree.value = 0;
\tif (!(clone_flags & CLONE_THREAD))
\t\tp->signal->bore_group.value = 0;
\tupdate_penalty(p);
""")

edit(BORE_C,
"""static void readjust_all_task_weights(void) {
\tstruct task_struct *task;
\tstruct rq *rq;
\tstruct rq_flags rf;

\twrite_lock_irq(&tasklist_lock);
\tfor_each_process(task) {
""",
"""static void readjust_all_task_weights(void) {
\tstruct task_struct *process, *task;
\tstruct rq *rq;
\tstruct rq_flags rf;

\twrite_lock_irq(&tasklist_lock);
\tfor_each_process_thread(process, task) {
""")

edit(FAIR_C,
"""\tif (static_branch_likely(&sched_bore_key) &&
\t    static_branch_unlikely(&sched_credit_key) &&
\t    entity_is_task(se) && (flags & ENQUEUE_WAKEUP)) {
\t\tu64 credit = bore_credit_ns(task_of(se));
""",
"""\tif (static_branch_likely(&sched_bore_key) &&
\t    static_branch_unlikely(&sched_credit_key) &&
\t    entity_is_task(se) && (flags & ENQUEUE_WAKEUP) &&
\t    !se->sched_delayed) {
\t\tu64 credit = bore_credit_ns(task_of(se));
""")

edit(FAIR_C,
"""\t\tif (credit) {
\t\t\tu64 vcredit = calc_delta_fair(credit, se);

\t\t\tif (se->deadline > vcredit)
\t\t\t\tse->deadline -= vcredit;
\t\t}
""",
"""\t\tif (credit && se->deadline > credit)
\t\t\tse->deadline -= credit;
""")

edit(FAIR_C,
"""\tattach_task_cfs_rq(p);
#ifdef CONFIG_SCHED_BORE
\treset_task_bore(p);
#endif
""",
"""\tattach_task_cfs_rq(p);
#ifdef CONFIG_SCHED_BORE
\treset_task_bore(p);
\treweight_task(p, effective_prio_bore(p));
#endif
""")

edit(BORE_H,
     '#define SCHED_BORE_VERSION  "7.0.1"',
     '#define SCHED_BORE_VERSION  "7.0.2"')
