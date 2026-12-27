#!/usr/bin/env python3
"""unityfix: WALT sched_lib_name / sched_lib_mask_force support.

Unity-engine games read cpuinfo_max_freq per CPU and pin their threads
to the cores reporting the maximum capacity, which overloads the big
cores. Qualcomm WALT kernels expose two sysctls under /proc/sys/kernel/:

  sched_lib_name       comma-separated library names (e.g. libunity.so)
  sched_lib_mask_force CPU bitmask (0-255)

When a process that has one of the named libraries mapped reads
cpuinfo_max_freq for a CPU whose bit is set in the mask, the kernel
reports an inflated maximum (twice the highest real cpuinfo.max_freq,
same trick as the OnePlusOSS sm8350 donor), so the game spreads its
threads over the masked cores instead of only the prime core.

Adapted from OnePlusOSS/android_kernel_oneplus_sm8350
(kernel/sched/core.c is_sched_lib_based_app, drivers/cpufreq/cpufreq.c
show_cpuinfo_max_freq, kernel/sysctl.c entries) for ACK GKI 6.1:

  * current-task based check (the cpufreq sysfs reader is the game),
    no pid lookup;
  * 6.1 VMA maple-tree iteration (for_each_vma + mmap_read_lock);
  * empty list tokens are skipped (donor would match everything);
  * d_path errors skip that VMA instead of aborting the scan;
  * defaults are neutral: empty sched_lib_name and mask 0 mean the
    check returns false immediately and nothing changes until a
    module (UnityFix) writes both nodes.

Every anchor must match exactly once or the script exits nonzero,
same as the other ZephyrKernel patch scripts.
"""
import pathlib, sys

CORE = pathlib.Path("kernel/sched/core.c")
SYSCTL = pathlib.Path("kernel/sysctl.c")
CPUFREQ = pathlib.Path("drivers/cpufreq/cpufreq.c")
HEADER = pathlib.Path("include/linux/sched/sysctl.h")

def edit(path, old, new, label):
    s = path.read_text()
    n = s.count(old)
    if n != 1:
        sys.exit(f"unityfix: anchor for {label} found {n} times in {path}, expected 1")
    path.write_text(s.replace(old, new))
    print(f"unityfix: {label} ok")

for p in (CORE, SYSCTL, CPUFREQ, HEADER):
    if "sched_lib_mask_force" in p.read_text():
        sys.exit(f"unityfix: already applied in {p}")

# 1. Declarations (donor: include/linux/sched/sysctl.h).
edit(HEADER,
     "int sysctl_numa_balancing(struct ctl_table *table, int write, void *buffer,\n"
     "\t\tsize_t *lenp, loff_t *ppos);\n",
     "int sysctl_numa_balancing(struct ctl_table *table, int write, void *buffer,\n"
     "\t\tsize_t *lenp, loff_t *ppos);\n"
     "\n"
     "/* unityfix: WALT sched_lib sysctls, neutral until set by userspace */\n"
     "#define SCHED_LIB_NAME_LENGTH 512\n"
     "extern char sched_lib_name[SCHED_LIB_NAME_LENGTH];\n"
     "extern unsigned int sched_lib_mask_force;\n"
     "extern bool is_sched_lib_based_app(void);\n",
     "header declarations")

# 2. core.c includes for mm/VMA walk and d_path.
edit(CORE,
     "#include <linux/mmu_context.h>\n",
     "#include <linux/dcache.h>\n"
     "#include <linux/mm.h>\n"
     "#include <linux/mmu_context.h>\n",
     "core.c includes")

# 3. core.c helper, placed before get_user_cpu_mask like the donor.
helper = '''/* unityfix: WALT sched_lib support (see scripts/unityfix_sched_lib.py) */
char sched_lib_name[SCHED_LIB_NAME_LENGTH];
unsigned int sched_lib_mask_force;

bool is_sched_lib_based_app(void)
{
\tchar *libname, *lib_list, *tmp_lib_name;
\tchar path_buf[SCHED_LIB_NAME_LENGTH];
\tstruct vm_area_struct *vma;
\tstruct mm_struct *mm;
\tbool found = false;
\tVMA_ITERATOR(vmi, NULL, 0);

\t/* Neutral defaults: nothing set by userspace, nothing changes. */
\tif (!sched_lib_mask_force ||
\t    strnlen(sched_lib_name, SCHED_LIB_NAME_LENGTH) == 0)
\t\treturn false;

\ttmp_lib_name = kmalloc(SCHED_LIB_NAME_LENGTH, GFP_KERNEL);
\tif (!tmp_lib_name)
\t\treturn false;

\tmm = get_task_mm(current);
\tif (!mm) {
\t\tkfree(tmp_lib_name);
\t\treturn false;
\t}

\tmmap_read_lock(mm);
\tvma_iter_init(&vmi, mm, 0);
\tfor_each_vma(vmi, vma) {
\t\tconst char *name;

\t\tif (!vma->vm_file || !(vma->vm_flags & VM_EXEC))
\t\t\tcontinue;
\t\tname = d_path(&vma->vm_file->f_path, path_buf,
\t\t\t      SCHED_LIB_NAME_LENGTH);
\t\tif (IS_ERR(name))
\t\t\tcontinue;
\t\tstrscpy(tmp_lib_name, sched_lib_name, SCHED_LIB_NAME_LENGTH);
\t\tlib_list = tmp_lib_name;
\t\twhile ((libname = strsep(&lib_list, ",")) != NULL) {
\t\t\tsize_t len;

\t\t\tlibname = skip_spaces(libname);
\t\t\tlen = strlen(libname);
\t\t\twhile (len && libname[len - 1] == ' ')
\t\t\t\tlibname[--len] = '\\0';
\t\t\tif (!len)
\t\t\t\tcontinue;
\t\t\tif (strnstr(name, libname, strlen(name))) {
\t\t\t\tfound = true;
\t\t\t\tgoto out;
\t\t\t}
\t\t}
\t}
out:
\tmmap_read_unlock(mm);
\tmmput(mm);
\tkfree(tmp_lib_name);
\treturn found;
}

'''
edit(CORE,
     "static int get_user_cpu_mask(unsigned long __user *user_mask_ptr, unsigned len,\n",
     helper +
     "static int get_user_cpu_mask(unsigned long __user *user_mask_ptr, unsigned len,\n",
     "core.c is_sched_lib_based_app")

# 4. sysctl nodes under /proc/sys/kernel/ (donor entries, no WALT ifdef).
edit(SYSCTL,
     "static struct ctl_table kern_table[] = {\n",
     "static unsigned int sched_lib_mask_max = 255;\n"
     "\n"
     "static struct ctl_table kern_table[] = {\n"
     "\t{\n"
     "\t\t.procname\t= \"sched_lib_name\",\n"
     "\t\t.data\t\t= sched_lib_name,\n"
     "\t\t.maxlen\t\t= SCHED_LIB_NAME_LENGTH,\n"
     "\t\t.mode\t\t= 0644,\n"
     "\t\t.proc_handler\t= proc_dostring,\n"
     "\t},\n"
     "\t{\n"
     "\t\t.procname\t= \"sched_lib_mask_force\",\n"
     "\t\t.data\t\t= &sched_lib_mask_force,\n"
     "\t\t.maxlen\t\t= sizeof(unsigned int),\n"
     "\t\t.mode\t\t= 0644,\n"
     "\t\t.proc_handler\t= proc_douintvec_minmax,\n"
     "\t\t.extra1\t\t= SYSCTL_ZERO,\n"
     "\t\t.extra2\t\t= &sched_lib_mask_max,\n"
     "\t},\n",
     "sysctl nodes")

# 5. cpufreq: inflated cpuinfo_max_freq for masked CPUs, lib apps only.
edit(CPUFREQ,
     "#include <linux/suspend.h>\n",
     "#include <linux/sched/sysctl.h>\n"
     "#include <linux/suspend.h>\n",
     "cpufreq include")
edit(CPUFREQ,
     "static ssize_t show_cpuinfo_max_freq(struct cpufreq_policy *policy, char *buf)\n"
     "{\n"
     "\tunsigned int max_freq = policy->cpuinfo.max_freq;\n"
     "\n"
     "\ttrace_android_rvh_show_max_freq(policy, &max_freq);\n"
     "\treturn sprintf(buf, \"%u\\n\", max_freq);\n"
     "}\n",
     "static ssize_t show_cpuinfo_max_freq(struct cpufreq_policy *policy, char *buf)\n"
     "{\n"
     "\tunsigned int max_freq = policy->cpuinfo.max_freq;\n"
     "\n"
     "\ttrace_android_rvh_show_max_freq(policy, &max_freq);\n"
     "\t/* unityfix: masked CPUs report an inflated max to lib apps */\n"
     "\tif ((BIT(policy->cpu) & sched_lib_mask_force) &&\n"
     "\t    is_sched_lib_based_app()) {\n"
     "\t\tunsigned int cpu, global_max = max_freq;\n"
     "\n"
     "\t\tfor_each_possible_cpu(cpu) {\n"
     "\t\t\tstruct cpufreq_policy *p = cpufreq_cpu_get(cpu);\n"
     "\n"
     "\t\t\tif (p) {\n"
     "\t\t\t\tglobal_max = max(global_max, p->cpuinfo.max_freq);\n"
     "\t\t\t\tcpufreq_cpu_put(p);\n"
     "\t\t\t}\n"
     "\t\t}\n"
     "\t\tmax_freq = global_max << 1;\n"
     "\t}\n"
     "\treturn sprintf(buf, \"%u\\n\", max_freq);\n"
     "}\n",
     "cpufreq show_cpuinfo_max_freq")

print("unityfix: done")
