#!/usr/bin/env python3
"""Default DELAY_DEQUEUE off in SAGA's EEVDF backport (variant No.1).

Run from the kernel tree root, after the SAGA eevdf-bore patch,
scripts/bore_701.py + bore_702.py and scripts/eevdf_delayed_fix.py
have been applied -- i.e. exactly the 0731 build plus this one change,
so the HyperOS 4 bootloop test discriminates a single variable.

SAGA sets the default in kernel/sched/fair.c:

    unsigned int sysctl_sched_delay_dequeue __read_mostly = 1;

(extern in kernel/sched/sched.h; the kernel.sched_delay_dequeue
sysctl table entry lives in kernel/sched/bore.c, mode 0644, range
0..1.) That variable is the only gate on the only place an entity
becomes delayed, in dequeue_entity():

    if (sysctl_sched_delay_dequeue && delay && entity_is_task(se) &&
        !entity_eligible(cfs_rq, se)) {
        ...
        se->sched_delayed = 1;
        return false;
    }

Flipping the initializer to 0 therefore means no entity ever becomes
->sched_delayed from boot, and every delayed-dequeue path (requeue,
finish, pick, migration) stays idle, while EEVDF itself, BORE 7.0.2
and the eevdf_delayed_fix.py invariant repairs are byte-identical to
0731. The sysctl stays writable, so DELAY_DEQUEUE can still be turned
back on at runtime (echo 1 > /proc/sys/kernel/sched_delay_dequeue)
for an A/B on the same image; a fresh boot always starts off.

If this variant boots HyperOS 4 and 0731 does not, the delayed
dequeue machinery (not EEVDF proper) is the bootloop cause. If it
still bootloops, delayed dequeue is exonerated and the next
discriminator is CFS+BORE (variant No.3).

The edit must match exactly once, otherwise the build stops.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_delay_off: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_delay_off: patched {path}")

FAIR_C = "kernel/sched/fair.c"

# The gate this default feeds must still be the SAGA one; without it
# flipping the initializer would silently do nothing.
gate = "\t\tif (sysctl_sched_delay_dequeue && delay && entity_is_task(se) &&\n"
if open(FAIR_C).read().count(gate) != 1:
    sys.exit("eevdf_delay_off: DELAY_DEQUEUE gate not found exactly once in fair.c")

edit(FAIR_C,
"""/*
 * DELAY_DEQUEUE switch (kernel.sched_delay_dequeue, see bore.c). On by default
 * (Malachite); write 0 to turn it off at runtime: with it off no new entity
 * becomes ->sched_delayed and the paths that handle delayed entities go idle.
 */
unsigned int sysctl_sched_delay_dequeue __read_mostly = 1;
""",
"""/*
 * DELAY_DEQUEUE switch (kernel.sched_delay_dequeue, see bore.c). Zephyr 195
 * discriminator variant No.1: default OFF, unlike SAGA's on-by-default.
 * With it off no new entity becomes ->sched_delayed and the paths that
 * handle delayed entities go idle; write 1 to turn it back on at runtime.
 */
unsigned int sysctl_sched_delay_dequeue __read_mostly = 0;
""")

src = open(FAIR_C).read()
if src.count("unsigned int sysctl_sched_delay_dequeue __read_mostly = 0;") != 1:
    sys.exit("eevdf_delay_off: default-off initializer not in place after edit")
if "sysctl_sched_delay_dequeue __read_mostly = 1" in src:
    sys.exit("eevdf_delay_off: default-on initializer still present after edit")

print("eevdf_delay_off: done (kernel.sched_delay_dequeue defaults to 0)")
