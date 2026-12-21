#!/usr/bin/env python3
"""eevdf-mainline7: h_nr_runnable double-decrement on top of mainline6.

Review (Antigravity, mainline1-5 + mainline6): dequeue_entities()
computed the h_nr_runnable decrement as

    if (task_sleep || task_delayed || !se->sched_delayed)
        h_nr_runnable = 1;

set_delayed() already decremented h_nr_runnable when the task
became delayed.  A delayed task dequeued with DEQUEUE_SLEEP plus
DEQUEUE_SAVE/DEQUEUE_MOVE (transit: terminal conversion excluded,
task_delayed stays false, clear_delayed() not called) still had
task_sleep true, so h_nr_runnable was decremented a second time
for a task that no longer counted as runnable: underflow, and
derived delayed (h_nr_running - h_nr_runnable) inflated.

The task_sleep term is redundant: every case it legitimately
covered is already covered by !se->sched_delayed (a runnable
task leaving) or task_delayed (finish, where clear_delayed()
increments and the decrement balances it).  Drop it:

    if (task_delayed || !se->sched_delayed)
        h_nr_runnable = 1;

Balance per path:
- sleep, not delayed: decrement 1, net -1 (if it becomes
  delayed instead, set_delayed() decrements and dequeue_entity()
  returns false at the leaf before the loop decrement, net -1).
- finish delayed (explicit or synthesized): clear_delayed() +1,
  decrement 1, net 0.
- transit SAVE/MOVE of a delayed task, with or without
  DEQUEUE_SLEEP: no clear_delayed(), decrement 0, net 0.
- migrate/save of a runnable task: decrement 1 here, enqueue
  on the other side increments, net 0.

Success criteria (flash, unchanged): load drains toward the
delay-off baseline, cpu0 freq falls at idle, no freeze.  A
running kernel's phantom counts do not heal; reboot to validate.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"eevdf_mainline7: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"eevdf_mainline7: patched {path}")

FAIR_C = "kernel/sched/fair.c"

_src = open(FAIR_C).read()
if "eevdf-mainline6: synthesized finish" not in _src or \
   "eevdf-mainline7" in _src:
    sys.exit(f"eevdf_mainline7: {FAIR_C} not in eevdf-mainline6 state, refusing")

# Drop the task_sleep term: delayed transit (SAVE/MOVE, even with
# DEQUEUE_SLEEP) must not decrement h_nr_runnable a second time.
edit(FAIR_C,
"""\tif (entity_is_task(se)) {
\t\tp = task_of(se);
\t\th_nr_running = 1;
\t\tidle_h_nr_running = task_has_idle_policy(p);
\t\tif (task_sleep || task_delayed || !se->sched_delayed)
\t\t\th_nr_runnable = 1;
\t}
""",
"""\tif (entity_is_task(se)) {
\t\tp = task_of(se);
\t\th_nr_running = 1;
\t\tidle_h_nr_running = task_has_idle_policy(p);
\t\t/*
\t\t * eevdf-mainline7: decrement h_nr_runnable only if the
\t\t * task still counts as runnable (!sched_delayed) or
\t\t * clear_delayed() is about to increment it back
\t\t * (task_delayed finish).  A delayed task in SAVE/MOVE
\t\t * transit, even with DEQUEUE_SLEEP, was already
\t\t * decremented by set_delayed(); counting task_sleep
\t\t * here decremented it twice and underflowed.
\t\t */
\t\tif (task_delayed || !se->sched_delayed)
\t\t\th_nr_runnable = 1;
\t}
""")

print("eevdf_mainline7: done")
