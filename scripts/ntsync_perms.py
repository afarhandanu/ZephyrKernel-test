#!/usr/bin/env python3
"""Keep re-applying /dev/ntsync 0666 + gpu_device label for 2 minutes.

The WildKernels ntsync patch runs its perm-fix worker once, 2s after
misc_register. On Android that is before ueventd creates /dev/ntsync
(or ueventd recreates it afterwards with the default 0600), so the
node ends up root-only. Re-running the idempotent worker every 2s
for 60 tries covers ueventd creation whenever it happens.
"""
import pathlib
import sys

path = pathlib.Path("drivers/misc/ntsync.c")
text = path.read_text()

edits = [
    (
        "static struct delayed_work ntsync_perm_work;",
        "static struct delayed_work ntsync_perm_work;\n"
        "static int ntsync_perm_tries;",
    ),
    (
        "        path_put(&path);\n    }\n}",
        "        path_put(&path);\n    }\n"
        "    if (++ntsync_perm_tries < 60)\n"
        "        schedule_delayed_work(&ntsync_perm_work, msecs_to_jiffies(2000));\n"
        "}",
    ),
]

for old, new in edits:
    if text.count(old) != 1:
        sys.exit("ntsync_perms: expected exactly 1 match for %r, got %d"
                 % (old[:60], text.count(old)))
    text = text.replace(old, new)

path.write_text(text)
print("ntsync_perms: worker now retries 60x every 2s")
