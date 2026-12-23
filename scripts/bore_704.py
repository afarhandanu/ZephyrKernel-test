#!/usr/bin/env python3
"""Bring SAGA's EEVDF+BORE 7.0.2 up to BORE 7.0.4 (functional changes only).

Run from the kernel tree root, after the SAGA eevdf-bore patch and
scripts/bore_701.py + scripts/bore_702.py have been applied. Ports the
code delta between firelzrd/bore-scheduler 7.0.2 and 7.0.4 (stable,
19cfa07; inheritance rework landed in 7.0.3, restart guard in 7.0.4)
to SAGA's 6.1 layout (bore state in p->rt.bore_ms / p->rt.bore_subtree
instead of upstream p->bore):

  1. bore.c: BURST_CACHE_THREAD_LIMIT (126) bound on thread scans.
  2. bore.c: count_children_upto2() -> has_more_children(p, limit),
     counting children across every thread of the group (bounded),
     with the reparenting real_parent check.
  3. bore.c: shared update_subtree_cache(p, use_leaves, now): the
     subtree burst cache lives on the group leader, children are
     sampled across all threads of the group (bounded), optionally
     descending to leaf descendants (ancestor-hub path).
  4. bore.c: inherit_from_parent() reads/refreshes the leader's
     subtree cache via update_subtree_cache(parent, false, now).
  5. bore.c: inherit_from_ancestor_hub() only climbs while the
     ancestor cache is expired and it has no more children than the
     known sole-child chain; refresh via update_subtree_cache(
     ancestor, true, now) on the leader's cache.
  6. fair.c: dequeue sleep restart_burst_bore() only for iowait or
     non-uninterruptible sleepers (7.0.4); D-state non-iowait tasks
     keep their burst penalty.
  7. bore.h: version 7.0.4.

SAGA's thread-group cache (leader->signal->bore_group) and top-app
discount are untouched. Every edit must match exactly once, otherwise
the build stops.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"bore_704: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"bore_704: patched {path}")

BORE_C = "kernel/sched/bore.c"
FAIR_C = "kernel/sched/fair.c"
BORE_H = "include/linux/sched/bore.h"

if '#define SCHED_BORE_VERSION  "7.0.2"' not in open(BORE_H).read():
    sys.exit("bore_704: bore.h not at 7.0.2, refusing")

edit(BORE_C,
"""#define BURST_CACHE_SAMPLE_LIMIT 63
#define BURST_CACHE_SCAN_LIMIT (BURST_CACHE_SAMPLE_LIMIT * 2)
""",
"""#define BURST_CACHE_SAMPLE_LIMIT 63
#define BURST_CACHE_SCAN_LIMIT (BURST_CACHE_SAMPLE_LIMIT * 2)
#define BURST_CACHE_THREAD_LIMIT 126
""")

edit(BORE_C,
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
"""static bool has_more_children(struct task_struct *p, u32 limit)
{
\tstruct task_struct *thread = p, *child;
\tu32 count = 0, thread_count = 0;

\tdo {
\t\tfor_each_child_task(thread, child) {
\t\t\tif (rcu_access_pointer(child->real_parent) != thread) break;
\t\t\tif (++count > limit) return true;
\t\t}
\t\tthread = next_thread(thread);
\t} while (thread != p && ++thread_count < BURST_CACHE_THREAD_LIMIT);

\treturn false;
}
""")

# Shared subtree-cache refresh on the group leader, sampling children
# across all threads; inserted before inherit_from_parent().
edit(BORE_C,
"""static u32 inherit_from_parent(struct task_struct *parent,
""",
"""static void update_subtree_cache(struct task_struct *p, bool use_leaves, u64 now) {
\tstruct task_struct *leader = p->group_leader, *thread = p, *child;
\tu32 count = 0, total = 0, scan_count = 0, thread_count = 0;

\tdo {
\t\tfor_each_child_task(thread, child) {
\t\t\tif (rcu_access_pointer(child->real_parent) != thread) break;
\t\t\tif (count >= BURST_CACHE_SAMPLE_LIMIT) goto done;
\t\t\tif (scan_count++ >= BURST_CACHE_SCAN_LIMIT) goto done;

\t\t\tstruct task_struct *sample = child;
\t\t\tif (use_leaves)
\t\t\t\tfor (struct task_struct *next;
\t\t\t\t\t\t(next = list_first_or_null_rcu(&sample->children,
\t\t\t\t\t\t\tstruct task_struct, sibling));
\t\t\t\t\t\tsample = next) {}

\t\t\tif (!task_is_bore_eligible(sample)) continue;
\t\t\tcount++;
\t\t\ttotal += sample->rt.bore_ms.penalty;
\t\t}
\t\tthread = next_thread(thread);
\t} while (thread != p && ++thread_count < BURST_CACHE_THREAD_LIMIT);
done:
\tupdate_burst_cache(&leader->rt.bore_subtree, leader, count, total, now);
}

static u32 inherit_from_parent(struct task_struct *parent,
""")

edit(BORE_C,
"""\tstruct bore_bc *bc = &parent->rt.bore_subtree;

\tif (burst_cache_expired(bc, now)) {
\t\tstruct task_struct *child;
\t\tu32 count = 0, total = 0, scan_count = 0;
\t\tfor_each_child_task(parent, child) {
\t\t\tif (rcu_access_pointer(child->real_parent) != parent) break;
\t\t\tif (count >= BURST_CACHE_SAMPLE_LIMIT) break;
\t\t\tif (scan_count++ >= BURST_CACHE_SCAN_LIMIT) break;

\t\t\tif (!task_is_bore_eligible(child)) continue;
\t\t\tcount++;
\t\t\ttotal += child->rt.bore_ms.penalty;
\t\t}

\t\tupdate_burst_cache(bc, parent, count, total, now);
\t}
""",
"""\tstruct bore_bc *bc = &parent->group_leader->rt.bore_subtree;

\tif (burst_cache_expired(bc, now))
\t\tupdate_subtree_cache(parent, false, now);
""")

edit(BORE_C,
"""\tstruct task_struct *ancestor = parent;
\tu32 sole_child_count = 0;

\tif (clone_flags & CLONE_PARENT) {
\t\tancestor = rcu_dereference(ancestor->real_parent);
\t\tsole_child_count = 1;
\t}

\tfor (struct task_struct *next;
\t\t\t(next = rcu_dereference(ancestor->real_parent)) != ancestor &&
\t\t\tcount_children_upto2(ancestor) <= sole_child_count;
\t\t\tancestor = next, sole_child_count = 1) {}

\tstruct bore_bc *bc = &ancestor->rt.bore_subtree;

\tif (burst_cache_expired(bc, now)) {
\t\tstruct task_struct *direct_child;
\t\tu32 count = 0, total = 0, scan_count = 0;
\t\tfor_each_child_task(ancestor, direct_child) {
\t\t\tif (rcu_access_pointer(direct_child->real_parent) != ancestor) break;
\t\t\tif (count >= BURST_CACHE_SAMPLE_LIMIT) break;
\t\t\tif (scan_count++ >= BURST_CACHE_SCAN_LIMIT) break;

\t\t\tstruct task_struct *descendant = direct_child;
\t\t\tfor (struct task_struct *next_descendant;
\t\t\t\t\t(next_descendant = list_first_or_null_rcu(
\t\t\t\t\t\t&descendant->children, struct task_struct, sibling));
\t\t\t\t\tdescendant = next_descendant) {}

\t\t\tif (!task_is_bore_eligible(descendant)) continue;
\t\t\tcount++;
\t\t\ttotal += descendant->rt.bore_ms.penalty;
\t\t}

\t\tupdate_burst_cache(bc, ancestor, count, total, now);
\t}
""",
"""\tstruct task_struct *ancestor = parent;
\tu32 known_children = 0;

\tif (clone_flags & CLONE_PARENT) {
\t\tancestor = rcu_dereference(ancestor->real_parent);
\t\tknown_children = 1;
\t}

\tfor (struct task_struct *next;
\t\t\t(next = rcu_dereference(ancestor->real_parent)) != ancestor &&
\t\t\tburst_cache_expired(&ancestor->group_leader->rt.bore_subtree, now) &&
\t\t\t!has_more_children(ancestor, known_children);
\t\t\tancestor = next, known_children = 1) {}

\tstruct bore_bc *bc = &ancestor->group_leader->rt.bore_subtree;

\tif (burst_cache_expired(bc, now))
\t\tupdate_subtree_cache(ancestor, true, now);
""")

edit(FAIR_C,
"""\t\tbore_note_sleep(p, rq_clock(rq));
\t\trestart_burst_bore(p);
""",
"""\t\tbore_note_sleep(p, rq_clock(rq));
\t\tif (p->in_iowait ||
\t\t    !(READ_ONCE(p->__state) & TASK_UNINTERRUPTIBLE))
\t\t\trestart_burst_bore(p);
""")

edit(BORE_H,
     '#define SCHED_BORE_VERSION  "7.0.2"',
     '#define SCHED_BORE_VERSION  "7.0.4"')

print("bore_704: done")
