#!/usr/bin/env python3
"""Re:Kernel 11.7: binder async-cleanup hook failure must not be fatal.

Run from the kernel tree root after drivers/rekernel has been copied
from Sakion-Team/Re-Kernel tag 11.7 (e67cd94c).

start_rekernel() registers the genl family first, then binder, signal
and netfilter hooks, then the optional CLEAN_UP_ASYNC_BINDER hook.
Upstream treats a cleanup-hook failure as fatal: the error path
unregisters netfilter/signal/binder and stops netlink, so the whole
Re:Kernel (including the genl family) disappears while boot continues
normally (device_initcall return is ignored). On mainline9 the genl
family `rekernel` was missing in Zephyr Tuner Diagnose (35/36) for
exactly this shape of failure; the cleanup hook has the most failure
points (kprobe kallsyms_lookup_name, non-exported binder symbols,
tracepoints, workqueue) and self-cleans on every failure path.

Fix: log pr_warn and continue with core hooks + genl alive, like RKX
already does for its binder kprobe. The now-unused
unregister_netfilter_hook label is dropped. Built-in exit never runs,
so unregister_binder_cleanup() on a failed register is unreachable.
Every edit must match exactly once, otherwise the build stops.
"""
import sys

def edit(path, old, new):
    src = open(path).read()
    n = src.count(old)
    if n != 1:
        sys.exit(f"rekernel_nonfatal: {path}: expected 1 match, found {n}:\n{old}")
    open(path, "w").write(src.replace(old, new))
    print(f"rekernel_nonfatal: patched {path}")

MAIN_C = "drivers/rekernel/rekernel_main.c"

edit(MAIN_C,
"""#ifdef CLEAN_UP_ASYNC_BINDER
\tif (register_binder_cleanup() != LINE_SUCCESS) {
\t\tpr_err("%s: Failed to hook binder async cleanup!\\n", __func__);
\t\tgoto unregister_netfilter_hook;
\t}
#endif
""",
"""#ifdef CLEAN_UP_ASYNC_BINDER
\t/* Zephyr: async cleanup is optional; its failure must not tear
\t * down the core hooks or the genl family registered above. */
\tif (register_binder_cleanup() != LINE_SUCCESS)
\t\tpr_warn("%s: binder async cleanup unavailable, continuing without it\\n",
\t\t\t__func__);
#endif
""")

edit(MAIN_C,
"""#ifdef CLEAN_UP_ASYNC_BINDER
unregister_netfilter_hook:
#endif
\tunregister_netfilter();
""",
"""\tunregister_netfilter();
""")

print("rekernel_nonfatal: done")
