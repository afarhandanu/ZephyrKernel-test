#!/usr/bin/env python3
"""eevdf-mainline8: PSI io phantom on top of mainline7.

mainline7 PASSES on HyperOS 4 (load 19.17 peak drains to 0.39
by min 5, cpu0 freq falls to 450 MHz at idle, no freeze), but
PSI io stays phantom: some avg10 ~99%, full ~75%, total rising
continuously, while D-state tasks are only normal kernel
threads (wdtk-*, hang_detect, ccci_poll, ...).

Audit: a delayed D-state task's initial sleep dequeue calls
psi_dequeue(sleep=true), setting TSK_IOWAIT.  Vendor
deactivate_task(SLEEP|SPECIAL) then finishes it via the
mainline6 synthesized finish, which correctly skips
nr_uninterruptible/nr_iowait accounting and leaves PSI flags
untouched (still TSK_IOWAIT, off-rq: balanced).  Vendor
activate_task() requeues bypassing ttwu_do_activate(): at core
enqueue was_delayed=false (synthesized finish cleared it),
delayed_wakeup=false, no ENQUEUE_WAKEUP, so mainline5's call
was psi_enqueue(p, false).  wakeup=false sets TSK_RUNNING but
does not clear TSK_IOWAIT/TSK_MEMSTALL: the task is running
and io-stalled at once, one permanent phantom iowait per
vendor-thawed task until a real ttwu wakeup clears it.  Many
such tasks on idle CPUs = PSI io some ~99 / full ~75 with a
clean loadavg.

Fix: every psi_enqueue() mainline5's predicate lets through
is a becoming-runnable transition (double enqueue and asleep
SAVE/RESTORE transit are already excluded), so pass wakeup
semantics unconditionally.  Fork/initial enqueue has no stall
bits to clear; migrate RESTORE of a runnable task stays
excluded by the predicate, preserving PSI state across
SAVE/RESTORE; delayed wakeup already passed true.

Success criteria (flash): load drains, cpu0 freq falls at
idle, no freeze, PLUS PSI io avg10 collapses toward the idle
baseline.  Phantom counts on a running kernel do not heal;
reboot required to validate.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline8: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline8: patched {path}")

FAIR_C = "kernel/sched/fair.c"
CORE_C = "kernel/sched/core.c"

for _path, _marker in ((FAIR_C, "eevdf-mainline7: decrement h_nr_runnable"),
                       (CORE_C, "eevdf-mainline5: PSI transition exactly once")):
    _src = open(_path).read()
    if _marker not in _src or "eevdf-mainline8" in _src:
        sys.exit(f"eevdf_mainline8: {_path} not in eevdf-mainline7 state, refusing")

# Becoming-runnable enqueue always clears PSI stall bits:
# vendor activate_task() of a synthesized-finished delayed
# task arrives with was_delayed=false and no ENQUEUE_WAKEUP,
# and wakeup=false left TSK_IOWAIT set on a running task.
edit(CORE_C,
"""\t/*
\t * eevdf-mainline5: PSI transition exactly once per
\t * delayed-to-runnable, wakeup=true (false re-sets
\t * TSK_MEMSTALL and never clears TSK_IOWAIT: phantom
\t * NR_IOWAIT leak, PSI io some 96 with healthy zram).
\t */
\tif (!double_enqueue &&
\t    (!was_delayed || delayed_wakeup) &&
\t    (!(flags & ENQUEUE_RESTORE) || delayed_wakeup))
\t\tpsi_enqueue(p, delayed_wakeup || (flags & ENQUEUE_WAKEUP));
""",
"""\t/*
\t * eevdf-mainline5: PSI transition exactly once per
\t * delayed-to-runnable.  eevdf-mainline8: always wakeup
\t * semantics.  Every enqueue this predicate lets through
\t * is becoming-runnable (double enqueue and asleep
\t * SAVE/RESTORE transit excluded), but vendor
\t * activate_task() after a synthesized finish arrives
\t * with was_delayed=false and no ENQUEUE_WAKEUP, so
\t * wakeup=false set TSK_RUNNING without clearing
\t * TSK_IOWAIT/TSK_MEMSTALL: running + io-stalled phantom,
\t * PSI io some ~99 on an idle phone (mainline7).
\t */
\tif (!double_enqueue &&
\t    (!was_delayed || delayed_wakeup) &&
\t    (!(flags & ENQUEUE_RESTORE) || delayed_wakeup))
\t\tpsi_enqueue(p, true);
""")

print("eevdf_mainline8: done")
