#!/usr/bin/env python3
"""Force zram compressor to lz4kd: vendor init writes lz4 to
comp_algorithm before disksize, overriding ZRAM_DEF_COMP_LZ4KD.
Ignore non-lz4kd writes (report success so init does not fail)."""
import pathlib, sys
p = pathlib.Path("drivers/block/zram/zram_drv.c")
s = p.read_text()
old = """\tif (!zcomp_available_algorithm(compressor))
\t\treturn -EINVAL;
"""
new = """\tif (!zcomp_available_algorithm(compressor))
\t\treturn -EINVAL;

\t/* Zephyr: keep lz4kd; vendor init tries to force lz4 */
\tif (strcmp(compressor, "lz4kd")) {
\t\tpr_info("zram: ignoring comp_algorithm '%s', keeping lz4kd\\n",
\t\t\tcompressor);
\t\treturn len;
\t}
"""
if s.count(old) != 1:
    sys.exit(f"zram_lz4kd_enforcer: anchor found {s.count(old)} times")
p.write_text(s.replace(old, new))
print("zram_lz4kd_enforcer: patched drivers/block/zram/zram_drv.c")
