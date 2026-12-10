#!/usr/bin/env python3
"""Bring SAGA's EEVDF+BORE 7.0.0 up to BORE 7.0.1 (functional changes only).

Run from the kernel tree root, after the SAGA eevdf-bore patch is applied.
Ports the code delta between firelzrd/bore-scheduler 7.0.0 (stable) and
7.0.1 (testing) that SAGA's EEVDF backport does not have yet:

  1. kernel/sched/bore.c  count_children_upto2(): walk the children list
     with list_for_each_entry_rcu() instead of raw READ_ONCE() pointer reads.
  2. kernel/sched/bore.c  sched_init_bore(): initialise bore_reciprocal_lut[0].
  3. kernel/sched/fair.c  place_entity(): convert the wakeup credit to
     virtual time (calc_delta_fair) before subtracting it from the deadline.

The 4th upstream change (reset credit_sleep at fork) is already present in
SAGA's patch (p->rt.bore_credit_sleep = 0), so it is only verified.
Every edit must match exactly once, otherwise the build stops.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"bore_701: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"bore_701: patched {path}")

BORE_C = "kernel/sched/bore.c"
FAIR_C = "kernel/sched/fair.c"
BORE_H = "include/linux/sched/bore.h"

if open(BORE_C).read().count("p->rt.bore_credit_sleep = 0;") < 1:
    sys.exit("bore_701: fork-time credit_sleep reset not found in bore.c")

edit(BORE_C,
"""static inline u32 count_children_upto2(struct task_struct *p) {
	struct list_head *head = &p->children;
	struct list_head *first = READ_ONCE(head->next);
	struct list_head *second = READ_ONCE(first->next);
	return (first != head) + (second != head);
}
""",
"""static inline u32 count_children_upto2(struct task_struct *p)
{
	struct task_struct *child;
	u32 count = 0;

	list_for_each_entry_rcu(child, &p->children, sibling) {
		if (++count >= 2)
			break;
	}
	return count;
}
""")

edit(BORE_C,
"""	for (int i = 1; i <= BURST_CACHE_SAMPLE_LIMIT; i++)
		bore_reciprocal_lut[i] = (u32)div64_u64(0xffffffffULL + i, i);
""",
"""	bore_reciprocal_lut[0] = 0;
	for (int i = 1; i <= BURST_CACHE_SAMPLE_LIMIT; i++)
		bore_reciprocal_lut[i] = (u32)div64_u64(0xffffffffULL + i, i);
""")

edit(FAIR_C,
"""		if (credit && se->deadline > credit)
			se->deadline -= credit;
""",
"""		if (credit) {
			u64 vcredit = calc_delta_fair(credit, se);

			if (se->deadline > vcredit)
				se->deadline -= vcredit;
		}
""")

edit(BORE_H,
     '#define SCHED_BORE_VERSION  "7.0.0"',
     '#define SCHED_BORE_VERSION  "7.0.1"')
