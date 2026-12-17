---
description: "How pairbench works on a machine others use: checks, pinning, locks, witnesses, the load beside the verdicts, thread teams, runs beside generated load."
---

# Can I benchmark on a shared or busy machine?

Yes, with care: pairbench checks the machine before the run, records witnesses during every launch, prints the load of other work beside the verdicts, records each side's thread team, widens the noise floor with the random noise the twins see, and says loudly whatever it could not check. It does not pretend the machine is empty, and it can run the same comparison beside load it generates itself, to show whether a verdict holds under load.

## Modes

`gates.mode`, or `--gates`, is `off`, `warn` (the default) or `enforce`.

- **`warn`**: checks run and findings are printed. When one fails, the results are stamped `machine_state.status = "busy"` and the run goes on. The twins run under the same load, so random noise from it widens the noise floor instead of voiding the run. Load that slows one side more than the other is not noise and does not widen it: see [what the twins cannot see](#what-the-twins-cannot-see).
- **`enforce`**: a failed check refuses with exit 4.
- **`off`**: the checks before the run are skipped. Witnesses are still recorded and disturbed rounds are still reported.

A check that cannot run has the status `unavailable` or `degraded`. Under `enforce` that is a refusal; under `warn` it is a loud note. It is never a pass. Every degraded, unavailable or failed check appears in three places: a line on standard error, a record in the capture, and `machine_state.degraded` in the results, with a footnote in every report. The checks run once before the locks and once at the short re-check after them, and pooled results hold the checks of every capture, so an entry can be in the results more than once; a report says each entry once, and two entries of one check that differ in status or reason both appear.

## Quiet at the start is not quiet throughout

The quiet check samples the machine and passes when it has been quiet for a streak of samples. With `--wait-quiet` it keeps sampling until the streak is reached or `gates.quiet.max_wait_s` has passed; without it the check takes one streak, records pass or fail, and the run goes on as the mode says.

| Setting | Default | Meaning |
|---|---|---|
| `gates.quiet.max_busy_cores` | 1.0 | busy cores, summed over the machine, from processor time counters |
| `gates.quiet.gpu_idle` | true when a side selects a GPU | no other compute process on the GPUs any side selects |
| `gates.quiet.samples` | 5 | consecutive quiet samples needed |
| `gates.quiet.interval_s` | 2 | seconds between samples |
| `gates.quiet.max_wait_s` | 1800 | then the check fails |

A probe that fails to read counts as busy. `pairbench gate wait-quiet -- COMMAND` runs a command once the machine is quiet and exits with the command's own exit code, or with 4, without running it, when the machine does not become quiet in time. It reads the same config file, `PAIRBENCH__` variables and `--set` as `run`.

A quiet start says nothing about the next hour. Someone else's job can start in round 3. That is what the witnesses are for.

## Pinning

`--cpus LIST` pins every launch to the same CPUs.

- **One type of core.** The set must hold one type of core, read from the processor identification the kernel gives per CPU, with the maximum frequency as a fallback. A set that mixes types is refused (`E_CPUS_MIXED_TYPES`) unless `--allow-mixed-core-types` is given. A side's own set (`sides.NAME.launch.cpus`) is checked the same way, and the refusal names the side. Running unpinned on a machine with more than one type of core is a loud note.
- **Recorded.** A line describing the CPUs of every set a side runs on, its own set or the shared one, is written into the capture, and two captures pooled together must have the same set of core types.
- **The tool moves aside.** pairbench moves its own process and its sampler threads onto CPUs outside the pinned set, where the platform allows it, and records where it moved. When no CPU is left outside the set, it stays where it is and says so. When the run ends, also when it fails or is interrupted, the tool moves back. A side with no set of its own runs on the CPUs the tool could use before it moved, not on those left outside another side's set.
- **Every side applies it.** A side that cannot apply a pinned set at launch is refused before the run (`E_PIN_UNSUPPORTED`, exit 4).

## Neighbor census

The census lists the other running containers and, over one second, how much CPU each used and which CPUs it may use. An unpinned container using more than `gates.census.max_busy_cores` (0.5 by default) fails the check and is named; so does a container allowed on CPUs that share a last-level cache with the pinned set and using more than that. The pinned set covers every side's set; when one side runs unpinned, nothing counts as pinned and every busy container fails the check. Without access to the container engine the census is `unavailable`. The census looks at CPUs only: it does not read which GPUs a container may use, so a container busy on a selected GPU is not counted here. The quiet check counts the other compute processes on the GPUs the sides select. The capture keeps how many containers the census saw and, for each container that failed the check, its name, its CPUs, the cores it used and the rule it broke; it keeps no container id and no name of a container that broke no rule.

## Locks

`--lock PATH`, repeated, takes advisory file locks with `flock` in the order given, after the quiet wait and until the end of the run. An existing lock file is opened read-only, so a file owned by another user can still be locked; a missing one is created. `--lock-timeout` bounds the wait, 30 minutes by default. A timeout or any error is exit 4 (`E_LOCK`) in every mode: a run never proceeds without a lock it was asked to take. Locks work only between programs that take the same lock; agree on a path with the other users of the machine.

The order of events is: refusals that need no launch, the plan exit if asked for, the quiet wait (holding no lock) and the readiness checks that are on, the locks, one short re-check with the same readiness checks, then warm-up.

## Readiness checks

Three checks let the users of a machine say when a run may start. Each is off until its key is set; a check that is off writes no record, and a key that is not set changes neither the recorded config nor its hash. None has a flag: set them in the config file, with `PAIRBENCH__GATES__...` variables or with `--set`.

| Check | Key | Not ready while |
|---|---|---|
| `stop_file` | `gates.stop_file`, a path | a file of any kind exists at that path |
| `gpu_memory` | `gates.min_gpu_free_mib`, a number above 0 | a watched GPU has less free memory than that many MiB |
| `check_locks` | `gates.check_locks`, a list of paths | another process holds one of those locks |

```toml
[gates]
stop_file = "/made/up/hold.stop"
min_gpu_free_mib = 2000
check_locks = ["/made/up/train.lock"]
```

Each check that is on runs once after the quiet check, before the locks and again in the re-check, in the order of the table. It is a check of its own, with its own record and its own line, and the mode decides what a failure means: under `warn` a run with the stop file present goes on and its results are stamped `busy`, `enforce` stops the run, and `off` skips it with the other checks before the run.

- **Stop file.** The path is looked up without following a final link, so a link counts as a file. pairbench never creates, reads or removes the file: whoever made it removes it when runs may start again. A path that cannot be looked up is `unavailable`.
- **Free GPU memory.** The watched GPUs are those the quiet check watches: every GPU any side selects, or every GPU when no side selects one. Each watched GPU must have at least the floor free on its own. Free memory is read through the GPU management library when the `gpu` extra is installed, else with `nvidia-smi`. A line names the GPU index and the floor, never a process. A selected GPU the machine does not have, or free memory that cannot be read, is `unavailable`; so is a watched GPU for which no figure of free memory is reported. A GPU that is not watched is not judged, and may report no figure.
- **Check-only locks.** A lock counts as held when another process holds it with `flock` or with a POSIX record lock (`fcntl` or `lockf`) on any part of the file. Each lock file is opened read-only, asked for a record lock of another process, which takes no lock, then tried once with an exclusive `flock` that does not wait, and released at once; pairbench never holds it. A held lock fails the check, and the line names the lock's place in the list, never its path. A missing file is free and is not created. A file that cannot be opened or asked is `unavailable`, and so is every check-only lock on a platform whose record locks pairbench cannot read. A check-only lock says nothing about the moment after the check: a lock the run must hold for its whole length belongs in `gates.locks`, and a path in both lists is refused with `E_CONFIG`.

With `--wait-quiet`, a sample of the quiet wait counts as quiet only when every readiness check that is on would pass at that sample, so the run waits until the machine is quiet and ready in the same streak, or until `gates.quiet.max_wait_s` has passed. The time is looked at after each sample, so a slow read, such as a readiness check that waits on `nvidia-smi`, can end the wait later than that. A readiness check that cannot run counts as not ready there. When the time runs out on a machine that was quiet but not ready, the quiet record passes and only the readiness check that was not ready fails. Without `--wait-quiet`, and in the re-check, the quiet check samples without them, and each readiness check runs once after it.

A record keeps only the outcome: whether the stop file is present; the floor, the GPU selection and the indices under the floor; how many check-only locks there are and the places of those held. It keeps no path, no amount of free memory and no process. The paths enter the config hash as typed, as those of `gates.locks` do.

`pairbench gate check` runs the readiness checks whose key is set on their own, and `pairbench gate wait-quiet` waits for them as `--wait-quiet` does ([commands](../reference/commands.md#gate)).

## Witnesses

During every launch the runner records witnesses that do not depend on the measurement:

- busy cores used by everything except the launch itself;
- the same, restricted to the CPUs that share a cache with the pinned set (recorded, with no threshold of its own);
- the number of other compute processes on the selected GPUs;
- any throttle events the GPU reports.

### The busy-core witness

The busy-core witness is counted in one of three ways:

1. **A pinned run** (`--cpus`): the busy cores on the CPUs outside the pinned set, less the CPU time of pairbench's own process and its witness thread. The launch's own CPU time is not needed, so this works for every kind of side. Load of others on the pinned CPUs themselves is not seen. The helper processes of a container engine count as load of others in a pinned run. When every CPU is pinned, the run is counted as an unpinned one.
2. **An unpinned run whose side reports the CPU time of its own processes** (command and Python environment sides): the busy cores of the whole machine, less that time.
3. **An unpinned run whose side reports none** (image and serving sides): the busy cores of the whole machine with the launch's own load in, marked as such in the witness (`includes_launch`). This is an upper bound on the load of others. At or under the threshold, the launch is not disturbed. Above it, the launch is **undecided**: it neither exceeds the threshold nor passes, and it does not mark its round as disturbed. Another launch in the same round can still mark it as disturbed, and a last round that lacks a launch is left out under `--allow-incomplete`. The results count the undecided launches in `machine_state.undecided_launches`, list the CPU checks as degraded with one message saying how many launches could not be judged, add the note `witness_undecided`, and give `machine_state.status` as `unknown` unless it is `busy`.

For image and serving sides, `--cpus` gives the full witness: pin the launches and the witness counts the load of others on the CPUs outside the set, whatever the side reports.

A witness that could not be read counts as exceeding its threshold; that is kept apart from an undecided launch. The GPU witnesses are counted the same way in every case.

## The load beside the verdicts

Every report prints, under the title of each verdict table, how busy other work kept the machine during the rounds analyzed, and the noise floor the twins measured. A made-up example:

```text
new against old (baseline)
Load: quiet, other work kept a median of 0.1 and at most 0.4 of 16 CPUs busy over 12 rounds; no round above 2.0.
Noise floor from the twins: new 1.2% (spread 3.1%), old 0.8% (spread 2.4%), the largest over the primary cases; a gap counts as a difference only when it is wider than the bar, the floors of both sides added together.
```

The figures come from the busy-core witness of every launch: a round's figure is the most busy cores of other work any of its launches saw, and the line gives their median and their largest value over the rounds, out of the CPUs of the machine. The label is `quiet` when the median is at or under `gates.quiet.max_busy_cores`, the threshold of the quiet check, `LOADED` when it is above it, and `not known` when it is above it but some figure counts a side's own load in (an unpinned image or serving side, as [the busy-core witness](#the-busy-core-witness) says), so the load of others could be lower. For an unpinned image side whose container's processes pairbench can read, it estimates that own load from the processor time of the container's control group, read every tenth of a second, and leaves it out; the line then says so. The estimate is a little high, as the last read comes before the container ends, and it is for the line only: it marks no round as disturbed. The rounds above `gates.discard.max_busy_cores` are the disturbed rounds below.

The noise floor of each side is its largest over the pair's primary cases, with the spread of its ratios to its twin, their interquartile range over their median: the floor says how far a side sits from its twin in the middle round, and the spread how much that moves from round to round. Twins run beside every side by default; a run without them prints no such line, and its table gives the reason it has no verdict.

The results hold the same figures under `machine_state.load`, and the figures `load.label`, `load.cpus`, `load.median` and `load.max` let a document quote the load beside a ratio with `pairbench fill`. A verdict holds for the machine and the load it was measured at: quote the load with it. A capture of a release before 0.6.0 does not record the CPU count, and its results have no `load`.

## Thread teams

During every launch of the rounds, pairbench reads, about once a second after a quicker start, the threads of the side's processes, or of its container: how many there are, how many ran or waited to run at once, the CPUs each may run on, and how long each waited for a CPU while it was ready to run. It also reads the variables that shape a thread team, such as `OMP_NUM_THREADS`, `OMP_PROC_BIND`, `OMP_PLACES`, `OMP_WAIT_POLICY`, `KMP_AFFINITY`, `GOMP_CPU_AFFINITY`, `OPENBLAS_NUM_THREADS` and `MKL_NUM_THREADS`, from the side's first process when it can be read; for an image side whose container's processes cannot be read, from the image's own variables and the launch settings; and from the launch settings otherwise. It reads files of the kernel only and starts no program. The footer of every report gives one line per side; a made-up example:

```text
Team of new: 17 threads, 16 busy at once, allowed on 16 CPUs; not pinned; at least 0.31 s waiting for a CPU per launch; OMP_NUM_THREADS=<hidden>; 24 launches seen.
```

The results hold each side's team under `teams`. They name the thread-shaping variables that were set and show none of their values, as they show no value of the environment, unless `report.include_thread_env` is on: then a value is shown when it is made of numbers, CPU lists and the words such settings use, such as `close`, `spread`, `cores` or `granularity=fine`, and any other value shows as `<hidden>`, so no path or name reaches the shared files. A side's processes are watched on Linux only, and an image side's only when its container engine runs on this machine; a thread that lives between two samples is not seen, and the wait is a lower bound.

Two notes warn about teams that load makes fragile. Neither changes a verdict.

- `team_full_width`: a side ran two threads or more at once, as many as the CPUs it may use, or more. Any other work on those CPUs then slows the whole team, so its figures depend on the load beside it. Give the team fewer threads than CPUs, or report the load with the result.
- `team_pinned_under_load`: such a team was pinned one thread to each CPU while other work kept the machine above the quiet threshold. A pinned thread cannot move off a busy CPU, and the team waits for it. This note is louder: the side's figures hold only at this load.

## What the twins cannot see

The twins measure noise that hits a side and its twin alike. Load that slows one side more than the other is not noise: a side whose thread team is as wide as the machine can slow down many times beside one busy neighbor, while a side with one thread barely moves. Both copies of each side slow the same way, so the floors stay narrow, and the verdict is confident and holds only at that load. A verdict measured on a quiet machine can change size, or turn the other way, on a busy one. To see whether it does, run the comparison beside generated load.

## Generated load beside the sides

`beside.levels`, or `--beside LIST`, runs every round of the comparison once without generated load and once at each level, in an order that turns by one place from round to round and runs the other way round in every second cycle of rounds, so that each level runs in each place, and before and after each other level, equally often:

```console
$ pairbench run --side new=cmd:./new --side old=cmd:./old --beside cpu:25,cache:50 -- bench
```

| Level | What runs beside the sides |
|---|---|
| `cpu:P` | P percent of the machine's CPUs as processes that always run: `cpu:25` on 16 CPUs is 4 processes, `cpu:100` is 16, at least 1 |
| `cache:P` | as many processes, each sweeping a buffer of its own of `beside.buffer_mib` MiB (64 by default), one read and one write per cache line, so they load the caches and the memory as well as the CPUs |

The processes are the Python interpreter that runs pairbench, each running a short program of the standard library; nothing is installed. They start before a level's launches, run in a process group of their own, and stop when the level's launches end. They never outlive the run: they are stopped however the run ends, and each exits by itself when pairbench exits, also when pairbench is killed. On Linux, each caps its own memory at its buffer and a margin, and a `cache` level whose buffers would take more than half of the memory the machine has available is refused before it starts. On macOS neither is done: give a `cache` level buffers that fit in the memory the machine has free. A level whose processes cannot start fails the run with `E_BESIDE_FAILED`.

The processes are not pinned, as other users' work is not: they may run on every CPU pairbench could use when the run started, the pinned set included, although pairbench moves its own threads off that set. The cores they use are left out of the load of other work that the witnesses record, and the results give them apart. In a pinned run the busy-core witness counts the CPUs outside the pinned set only, and all of the generated load's cores are left out of it all the same: the kernel puts the processes mostly on the CPUs the launch leaves idle, outside the set, and what they ran on the pinned CPUs is left out with the rest, so the load of other work can read low by that much, never high. The witness of the CPUs that share a cache with the pinned set leaves out a share of those cores: the share of the CPUs the processes may use that lie in those caches, as an even spread of the processes over their CPUs gives it.

Each level has a capture and results of its own, under `beside/LEVEL/` in the run folder, such as `beside/cpu-25/results.json`. Each level is analyzed on its own, as a run of its own is: its own twins, floors and correction over its primary cases; the correction does not span the levels. The run's own `capture.jsonl` and `results.json` hold the rounds without generated load: only they set the verdicts of `comparisons` and the exit code. The results hold under `beside` every primary case of every pair at every level, and the reports show them side by side; a made-up example:

```text
Beside generated load

case    pair        idle                cpu:25                         cache:50
matmul  new vs old  1.30x faster FASTER  1.10x slower SLOWER (FLIPPED)  1.02x slower TIE (direction lost)
```

A level is `FLIPPED` when the verdict without load and the verdict at the level both have a direction and the two are opposite; the note `beside_sign_flipped` names each such case and level. `direction lost` and `direction appeared` say when only one of the two has a direction. A ratio that crosses 1 with no verdict on either side is not a flip.

The note `beside_level_short` says a level fell short: some of its processes stopped during a round, so the level ran with less load than it asks for; or its rounds could not be analyzed, and the summary shows no figure for it. It changes no verdict.

A run with two levels takes about three times as long as the same run without them, and one with N levels about N + 1 times; `pairbench plan` says how many more launches it makes. `pairbench compare` refuses to pool captures of different levels (`E_POOL_BESIDE`), since a pool would mix rounds with and without load into one verdict.

## Disturbed rounds

A launch is **disturbed** when a witness exceeds its threshold: more than `gates.discard.max_busy_cores` busy cores (2.0 by default), any other GPU compute process, or any throttle event. A disturbed launch marks its whole round, for every lineup entry.

The thresholds are written into the capture before round 1, and the function that decides takes a type that has no measurement fields: the decision cannot depend on the values being compared. A hash of the decision is recorded in the capture and in the results.

The verdict is computed from all rounds. The analysis is then repeated without the disturbed rounds and printed beside it. If the outcome differs, the verdict is downgraded to `UNRESOLVED (sensitive_to_disturbed_rounds)`. Setting rounds aside never produces or upgrades a verdict. The repeat is not computed, and the report says why, when fewer than the fewest rounds that can give a verdict would remain, or when more than half of the rounds are disturbed; in the second case the machine state is `busy`, and when a primary case still has a direction the results carry the note `most_rounds_disturbed`, which every report repeats: the verdict stands as measured beside that load, and holds at that load only.

## Settings that change timing

A run reads the machine's settings that change timing twice: once the capture is open, before the checks and the first launch, and again after the last launch, before the end record. Each reading is a `machine_state` record of the capture, with `when` set to `start` or `end`:

| Name | Read from (Linux) |
|---|---|
| `cpufreq_driver`, `cpufreq_governor` | `scaling_driver` and `scaling_governor` of each policy under `/sys/devices/system/cpu/cpufreq`, each value once |
| `boost` | `on` or `off`: `cpufreq/boost`, else `intel_pstate/no_turbo`, else each policy's `boost` |
| `smt` | `/sys/devices/system/cpu/smt/control` |
| `microcode` | the `microcode` lines of `/proc/cpuinfo`, each value once |
| `kernel_release` | `/proc/sys/kernel/osrelease` |
| `kernel_cmdline` | only the parameters of `/proc/cmdline` that change scheduling, interrupts, frequency, idle states, memory, timers or speculation mitigations, such as `isolcpus`, `nohz_full`, `mitigations` and `intel_pstate`; empty when it holds none |
| `thp_enabled`, `thp_defrag` | the chosen value of transparent huge pages |
| `numa_nodes` | how many NUMA nodes are online |
| `platform_profile` | `/sys/firmware/acpi/platform_profile` |
| `vulnerability.NAME` | each line under `/sys/devices/system/cpu/vulnerabilities` |

A file that cannot be read gives `unknown`; it never stops the run. The kernel command line is kept only through that list of parameters, so the root device, addresses and paths it may hold stay out of the capture, and no reading holds a host name or a user name. On a platform other than Linux every value is `unknown` but the kernel release. A run whose sides are result files launches nothing and reads neither.

When a value differs between the start and the end, the run gives the note `machine_state_changed`, naming each setting with its two values, such as `cpufreq_governor powersave -> performance`: launches before and after the change ran under different settings. When the settings at the end cannot be read, recorded in the capture or compared, the run still ends and gives the note `end_check_failed`, which names the step and says a change would not show; an interrupt while they are read leaves the reading to the end that follows it, so the capture still holds it, and a second interrupt during that end leaves it with the same note. When the settings at the start cannot be read, the run goes on without them, at the start and at the end, and gives the note `machine_state_unread`.

## Cool-down before each round

A long run can heat the machine, and a hot processor may run slower. With `gates.cooldown.below_c` set, the run waits before each measured round until the temperature is below that many degrees Celsius, reading it every `gates.cooldown.interval_s` seconds (2 by default), for at most `gates.cooldown.max_wait_s` seconds (600 by default). It is off by default, needs `--gates warn` or `enforce`, and has no flag: set it in the config file, with `--set gates.cooldown.below_c=60` or with `PAIRBENCH__GATES__COOLDOWN__BELOW_C`.

The temperature is the highest reading of the thermal zones under `/sys/class/thermal` and the temperature inputs under `/sys/class/hwmon`; a reading below -40 or above 150 degrees counts as none. A disk or a board sensor can be the hottest one, so `gates.cooldown.sensors` can name the sensors to read, by a thermal zone's type or a hardware monitor's name, as the record shows them.

The wait comes once per round, before its first launch, and it reads no measured value: without generated load, every side of a round starts after the same wait. With [generated load beside the sides](#generated-load-beside-the-sides), the levels of a round run one after another after that one wait, so only the round's first level starts straight after it, and each later level starts after the launches and the generated load of the level before it; the capture of every level holds the round's wait. Each wait is a `cooldown` record of the capture: the round, the limit, the seconds waited, the temperature at the start and the last one read, the sensor of that last reading and whether the limit was reached. A reading that fails during the wait, or that misses a sensor the wait's first reading had, counts as not cool enough, so the wait goes on: a sensor that stops reading never lets a cooler one end the wait. When the wait runs out, the round starts anyway and the run gives the note `cooldown_not_reached`, with how many rounds started warm. When no sensor can be read as a wait begins, the round starts without waiting, with the note `cooldown_no_sensor`. When a sensor that the first wait of the run read cannot be read as a later wait begins, that wait reads the others, with the note `cooldown_sensor_lost` naming it. The wait is outside every timed window and outside the time budget's estimate.

## By platform

| Check | Linux host | Inside a container | macOS | Automated pipelines |
|---|---|---|---|---|
| Quiet wait | full | machine-wide view, labeled | load average only, `degraded` | recorded; not waited on unless asked |
| Pinning and core types | full | limited to the container's own CPUs | refused with the reason | full |
| Neighbor census | full | `unavailable` without the engine socket | scoped to the engine's virtual machine, labeled | full |
| Locks | full | full | full | full |
| Stop file | full | the container's own files | full | full |
| Free GPU memory | full | the GPUs the container sees | `unavailable` | full |
| Check-only locks | full | full | full | full |
| Disturbed rounds | full | full | off: no independent witness | full |
| Load beside the verdicts | full | machine-wide view, labeled | `not known`: no independent witness | full |
| Thread teams | full | the container's own processes | not recorded | full |
| Generated load | full | full | runs; no memory cap or check, its cores not left out | full |

"Full" means the check works there; it does not mean the run waits. An automated pipeline is detected by the `CI` environment variable holding a true value.
