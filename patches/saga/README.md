# SAGA addon patches (vendored)

Copy of `kernel/addons/` and `kernel/core/` from
[Andrews571/SAGA-Build](https://github.com/Andrews571/SAGA-Build) at commit
`4a8f40d07947071197c1be85e956c96f03fa40b1` (2026-12-09), the last public
commit carrying them. Upstream removed the public `kernel/` mirror on
2026-12-11 (`05d49b7`) and moved the patches to a private repo, which broke
the build workflows that cloned SAGA-Build and read from `saga_build/kernel/`.

Vendored here on 2026-12-13 so the 190/193/194 workflows no longer depend on
that repo. Files are byte-identical to upstream at that commit; the workflows
use only these paths:

- `addons/adios/adios-android14-6.1-v3.3.5.patch`
- `addons/bbrv3/enforcer.py`
- `addons/eevdf-bore/patches/0001-eevdf-bore-7.0-delay-dequeue.patch`
- `addons/kcompressd/kcompressd-android14-6.1-v0.5.patch`
- `addons/le9uo/le9uo-android14-6.1-v1.15.patch`
- `addons/lz4zstd/lz4zstd.sh`
- `addons/rekernel/inject.py`
- `core/schedutil_catchup/lote6_schedutil.patch`
- `core/ufs_writebooster_catchup/lote4_ufs_writebooster.patch`
- `core/workqueue_catchup/lote5_workqueue.patch`

Everything else in this directory is kept as-is for reference and future use.
All credit for these patches belongs to the SAGA project and the original
authors of each feature (BORE/ADIOS by firelzrd, le9uo, Kcompressd, ...).
