#!/usr/bin/env python3
"""Fingerprint of every floating input the Zephyr 194 build pulls.

The build workflow clones several upstream repos at their branch tip, so a
new build can differ from the last release even when this repo did not change
(ZephyrSU kernel changes are the usual cause). This script prints one line
per input: name and the commit it currently points at. Comparing the output
with release/upstream-fingerprint.txt tells whether a rebuild would produce
anything new.

Pinned inputs (Luminaire 194, vendored SAGA patches, Reflex, Re:Kernel-X,
zstd, Neutron clang) are deliberately not listed: they only change when this
repo changes, which the fingerprint of this repo already covers.
"""
import subprocess
import sys

SOURCES = [
    ("zephyrsu", "https://github.com/afarhandanu/ZephyrSU.git", "refs/heads/main"),
    ("susfs", "https://gitlab.com/simonpunk/susfs4ksu.git", "refs/heads/gki-android14-6.1"),
    ("nomount", "https://github.com/maxsteeel/nomount.git", "refs/heads/master"),
    ("baseband-guard", "https://github.com/vc-teahouse/Baseband-guard.git", "refs/heads/main"),
    ("wild-patches", "https://github.com/WildKernels/kernel_patches.git", "refs/heads/main"),
    ("sukisu-patch", "https://github.com/SukiSU-Ultra/SukiSU_patch.git", "HEAD"),
    ("mrcx-patches", "https://github.com/mrcxlinux/kernel_patches.git", "refs/heads/main"),
    ("anykernel3", "https://github.com/chainonyourdoor/AnyKernel3-Luminaire.git", "HEAD"),
]


def head(url, ref):
    out = subprocess.run(
        ["git", "ls-remote", url, ref],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0 or not out.stdout.strip():
        raise SystemExit(f"cannot read {url} {ref}: {out.stderr.strip()}")
    return out.stdout.split()[0]


def main():
    lines = [f"{name} {head(url, ref)}" for name, url, ref in SOURCES]
    print("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
