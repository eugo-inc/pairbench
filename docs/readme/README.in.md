pairbench is a command-line tool and Python package that benchmarks two sides of a workload and says whether the difference between them is real or noise, then profiles each side untimed.

<h1 align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="https://github.com/eugo-inc/pairbench/raw/main/docs/readme/banner-dark.svg"><img alt="pairbench" src="https://github.com/eugo-inc/pairbench/raw/main/docs/readme/banner-light.svg" width="100%"></picture></h1>

[Documentation](https://eugo.io/docs/pairbench/latest/) · [Website](https://eugo.io/docs/pairbench/latest/) · [Quick start](https://eugo.io/docs/pairbench/latest/quickstart/) · [Demo recording](https://github.com/eugo-inc/pairbench/blob/main/docs/readme/demo.gif) · [PyPI](https://pypi.org/project/pairbench/) · [Discussions](https://github.com/eugo-inc/pairbench/discussions) · [Issues](https://github.com/eugo-inc/pairbench/issues)

<div align="center">

<a href="https://pypi.org/project/pairbench/"><img alt="PyPI version" src="https://img.shields.io/pypi/v/pairbench?label=pypi&color=6a5cff&labelColor=160f3d"></a> <a href="https://github.com/eugo-inc/pairbench/blob/main/pyproject.toml"><img alt="Python versions" src="https://img.shields.io/pypi/pyversions/pairbench?label=python&color=1a74c4&labelColor=160f3d"></a> <a href="https://github.com/eugo-inc/pairbench/blob/main/LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-55566b?labelColor=160f3d"></a> <a href="https://eugo.io/docs/pairbench/latest/"><img alt="Documentation" src="https://img.shields.io/badge/docs-latest-6a5cff?labelColor=160f3d"></a> <a href="https://m8ven.ai/mcp/eugo-inc-pairbench-p7xkdn?s=readme"><img alt="M8ven Score" src="https://m8ven.ai/badge/mcp/eugo-inc-pairbench-p7xkdn?v=da8ba2e476da89389853bd14737e37ec"></a> <a href="https://glama.ai/mcp/servers/eugo-inc/pairbench"><img alt="eugo-inc/pairbench MCP server" src="https://glama.ai/mcp/servers/eugo-inc/pairbench/badges/score.svg" height="20"></a>

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-eugo-inc-pairbench-8d8dbef2/badge.svg)](https://www.tensorblock.co/mcp/servers/github-eugo-inc-pairbench-8d8dbef2)

**Is one side really faster than another on this workload, on this machine, or is the difference noise?**

**[Website and documentation](https://eugo.io/docs/pairbench/latest/)** · [Quick start](https://eugo.io/docs/pairbench/latest/quickstart/) · [How it works](#how-it-works) · [FAQ](#faq) · [Examples](#examples) · [Documentation](#documentation) · [For AI agents](#for-ai-agents) · [Questions and help](#questions-help-and-links)

</div>

<p align="center"><img alt="A terminal recording with made-up values. pairbench plan prints the first lines of a plan for two command sides, new and old: the lineup with their twins, the positive control, sixteen rounds and the balance of the order. pairbench run then compares the two sides, reading the values a made-up benchmark prints through the lines driver, and ends on its verdict table: parse FASTER, encode TIE and resize SLOWER. The demo switches off the machine checks, so the footer under the table reads Machine state: unknown. The recording colors the verdict words; pairbench prints no color." src="https://github.com/eugo-inc/pairbench/raw/main/docs/readme/demo.gif" width="100%"></p>

<p align="center"><i>Made-up values from <a href="https://github.com/eugo-inc/pairbench/blob/main/docs/readme/demo/made_up_bench.py">a seeded generator</a>; the session is <a href="https://github.com/eugo-inc/pairbench/blob/main/docs/readme/demo/tape.sh">docs/readme/demo/tape.sh</a>.</i></p>

pairbench runs both sides in paired, alternating rounds, measures the noise in the same
rounds, and gives a verdict per case with its noise bar and an exact p-value.

```
pip install pairbench
pairbench run --side new=venv:.venv-new --side old=venv:.venv-old -- python bench.py
```

Two Python environments, one script, a verdict per case. More ways in
[Install and quick start](#install-and-quick-start) and the
[headline command](#the-headline-command).

- **Paired, alternating rounds.** Every side runs once per round, in an order that rotates and
  reverses, so no side keeps running before another.
- **A measured noise floor.** Every side has a twin, an identical copy in the same rounds; the
  gap between them is the noise the verdict has to beat.
- **An exact test, corrected.** An exact sign test per case, corrected for testing several
  cases at once.
- **A positive control.** The baseline's workload twice in one start must read as twice the
  value, or every comparison of the run gets `NO VERDICT`.
- **Any side.** A container image, a Python environment or any command, read by built-in
  drivers for common benchmark tools.
- **Built for agents.** A skill, a tool server, JSON Schemas and exit codes that say what
  happened.

## The headline command

```
pairbench run --side new=image:myorg/app:2.0 --side old=image:myorg/app:1.9 -- python bench.py
```

Example output (made-up numbers):

```
new against old (baseline)

case    new     old     change        noise  p        verdict
matmul  1.92 s  2.41 s  1.26x faster  ±1.8%  0.0010*  FASTER
fft     0.88 s  0.89 s  1.01x faster  ±2.1%  1.0*     TIE

Exact two-sided sign test over 16 paired rounds.
* corrected for testing 2 cases at once.
Rule: strict.
Machine state: quiet.
Baseline: old.
Positive control old~twice: ok.
```

`FASTER` needs two things at once: the gap is wider than the noise the run measured between
each side and an identical copy of itself, and the direction is significant after the
correction for testing several cases. `TIE` needs the same evidence the other way round.
Anything else is `UNRESOLVED` or `NO VERDICT`, with the reason in plain words.

## Four problems it solves

| Problem | What you get |
|---|---|
| [Real or noise](#real-or-noise) | a verdict for every case, with the noise and the p-value beside it |
| [Comparing whole environments](#comparing-whole-environments) | container images, Python environments or any command, identified before and after |
| [A busy shared machine](#a-busy-shared-machine) | wait for quiet, pin, lock, and set disturbed rounds aside |
| [Numbers into documents](#numbers-into-documents) | every number of a report filled from a results file, and checked |

### Real or noise

One command gives a verdict for every case of a benchmark, with the noise and the p-value
beside it. Here two Python environments run the same script, which prints its own timings:

```
pairbench run --side new=venv:.venv-new --side old=venv:.venv-old --driver lines -- python bench.py
```

Example output (made-up numbers):

```
case     new       old       change        noise  p        verdict
parse    0.310 s   0.402 s   1.30x faster  ±1.2%  0.0016*  FASTER
encode   1.020 s   1.010 s   1.01x slower  ±1.4%  0.21*    TIE
resize   0.555 s   0.571 s   1.03x faster  ±3.9%  0.0084*  UNRESOLVED (the difference is significant but lies inside the noise)
```

### Comparing whole environments

A side can be a container image, a Python environment or any command. Before a run,
`pairbench plan` prints what will run and checks that the sides are not the same thing:

```
pairbench plan --side pip=image:myorg/numpy-pip:1 --side conda=image:myorg/numpy-conda:1 -- python bench.py
```

<details>
<summary>Example output (made-up identities, shortened)</summary>

```
# lineup: pip, pip~same, conda, conda~same
# positive control: conda~twice, last in every round at position 5
# rounds: requested auto, planned 16
# launches: 82 (16 rounds of 5, and 2 warm-up launches)
# balance pip / conda: pip first in 8, conda first in 8, positions differ by 0 in sum
# verdict: reachable; 13 of 16 rounds must agree for one primary case when none tie (a tie is not counted)
# side pip: identified (image_id=sha256:aaaa..., digests=sha256:bbbb...)
# side conda: identified (image_id=sha256:cccc..., digests=sha256:dddd...)
```

</details>

Each side is identified before the run and again after it; two sides with the same identity
are refused, and so is a side whose identity changed during the run.

### A busy shared machine

On a machine other people use, pairbench can wait for quiet, pin the workload to a CPU set,
take a lock, and watch every launch for load that is not the run's own:

```
pairbench run --side new=cmd:./bench-new --side old=cmd:./bench-old --cpus 4-7 --wait-quiet --lock /tmp/bench.lock
```

Example footer (made-up numbers):

```
Machine state: busy.
Without disturbed rounds 3, 11, matmul (new against old): 0.80x FASTER, agrees.
```

A round is set aside by a witness that never looks at the timings, and the analysis is
repeated without it. Setting rounds aside can only downgrade a verdict, never create one.

### Numbers into documents

Every number in a report can come from a results file instead of being typed by hand. A
template holds tokens such as &#123;&#123;fig:matmul.new_vs_old.ratio&#125;&#125;, and:

```
pairbench fill report.in.md --results results.json -o report.md
```

writes the document with each token replaced by its figure, for example `0.80x` (a made-up
value). A missing figure stops the command with exit code 7 and lists every missing key.
`--check` proves in an automated pipeline that a document still matches its results.

## Install and quick start

### Requirements

- Python 3.11 or newer, on Linux or macOS; Windows is not supported.
- Nothing else for command and Python environment sides: the core uses only the standard
  library.
- Docker or Podman, which you install yourself, for container image and serving sides.
- The benchmark tool a driver reads, and `perf` for counters, only when a run uses them; the
  [install page](https://eugo.io/docs/pairbench/latest/install/) lists every external program.

```
pip install pairbench
pairbench doctor
pairbench selftest
```

`doctor` says what this machine supports and which external tools it found. `selftest`
runs the known answers and controls of the statistics. Then print a plan, and run it:

```
pairbench plan --side new=venv:.venv-new --side old=venv:.venv-old -- python bench.py
pairbench run  --side new=venv:.venv-new --side old=venv:.venv-old -- python bench.py
```

The [quick start](https://eugo.io/docs/pairbench/latest/quickstart/) walks through a first
run and what each part of the output means.

<details>
<summary><b>Optional extras</b></summary>

The core imports only the Python standard library. Optional extras add what some features
need:

| Extra | Adds |
|---|---|
| `pairbench[plot]` | draws charts |
| `pairbench[mcp]` | adds the tool server for AI agents |
| `pairbench[gpu]` | reads GPU power |
| `pairbench[llm]` | installs load tools for serving sides |
| `pairbench[micro]` | installs a benchmark tool for the `pytest-benchmark` driver |
| `pairbench[pyspy]` | installs py-spy, a stack sampler the explain step can use |

```
pip install "pairbench[plot,mcp]"
```

Container images run under docker or podman, which you install yourself; the
[install page](https://eugo.io/docs/pairbench/latest/install/) lists every external program.

</details>

## How it works

How a run reaches a verdict, step by step: paired, alternating rounds, a twin of every side for the noise floor, an exact sign test, a positive control, and then untimed profiling. The [FAQ](#faq) below answers the questions people ask most, such as why a case reads `UNRESOLVED` or `NO VERDICT`.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://github.com/eugo-inc/pairbench/raw/main/docs/readme/rounds-dark.svg">
    <img alt="Eight rounds of one plan for two sides, new and old. Each round runs new, its twin new~same, old, its twin old~same, and the positive control old~twice, in an order that rotates and reverses from round to round, with the positive control last." src="https://github.com/eugo-inc/pairbench/raw/main/docs/readme/rounds-light.svg" width="100%">
  </picture>
</p>

<p align="center"><i>One plan for two sides, as <code>pairbench plan</code> prints it. The twins measure the noise in the same rounds as the comparison.</i></p>

1. Every side runs once per round, in an order that rotates and reverses from round to
   round, so no side keeps running before another
   ([paired rounds](https://eugo.io/docs/pairbench/latest/method/paired-rounds/)).
2. Every side has a twin, an identical copy in the same rounds, and the gap between them is
   the measured noise floor
   ([noise floor](https://eugo.io/docs/pairbench/latest/method/noise-floor/)).
3. The values of a side and the baseline are paired round by round, and their ratio per
   round is summarized by its median.
4. An exact sign test counts the rounds in which the subject was lower and those in which
   it was higher ([sign test](https://eugo.io/docs/pairbench/latest/method/sign-test/)).
5. The p-values are corrected for testing several cases at once
   ([multiple comparisons](https://eugo.io/docs/pairbench/latest/method/multiple-comparisons/)).
6. A verdict needs a gap wider than the sum of both noise floors and a significant
   direction; a tie needs the opposite, and everything else says why it has no verdict
   ([verdicts](https://eugo.io/docs/pairbench/latest/method/verdicts/)).
7. One more entry in every round, the positive control, runs the baseline's workload twice in one start and must read as twice the value; if it does not, every comparison of the run gets `NO VERDICT` ([positive control](https://eugo.io/docs/pairbench/latest/method/positive-control/)).
8. After the measured rounds, each side is launched again under instruments, untimed, for resource figures, counters and sampled stacks; these findings describe a difference and never name a cause ([diagnostics](https://eugo.io/docs/pairbench/latest/method/diagnostics/)).

The rule `strict`, for a case where lower is better:

| | **Gap wider than the noise bar** | **Gap inside the noise bar** |
|---|---|---|
| **Direction significant** | `FASTER` or `SLOWER` | `UNRESOLVED`: significant, but inside the noise |
| **Direction not significant** | `UNRESOLVED`: outside the noise, but not significant | `TIE` |

A case that cannot be graded, for example because the positive control failed or a side has
no twin, reads `NO VERDICT` with its reason.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://github.com/eugo-inc/pairbench/raw/main/docs/readme/chart-dark.svg">
    <img alt="The verdict chart of a run with made-up values, as pairbench run draws it with the plot extra: for each case, the median ratio of new to old as a dot on a log scale centered at 1, with the noise band around 1. parse lies left of the band and reads FASTER, encode sits inside it and reads TIE, resize lies right of it and reads SLOWER." src="https://github.com/eugo-inc/pairbench/raw/main/docs/readme/chart-light.svg" width="100%">
  </picture>
</p>

<p align="center"><i>The verdict chart of the run in the recording, made-up values, as the <code>plot</code> extra draws it: a verdict needs the dot outside the band and a significant direction.</i></p>

## FAQ

Short answers from the [FAQ page](https://eugo.io/docs/pairbench/latest/faq/) of the documentation, which has more.

### Why so many launches?

Each round launches every side and its twin, plus the positive control: for two sides that is five launches per round, and 16 rounds by default. The twins measure the noise in the same run, and the control checks the instrument; without them a verdict would rest on an assumption. The plan prints the launches and the estimated time before anything runs.

### Why did I get UNRESOLVED?

Either the gap is outside the noise but the direction is not significant (`not_significant`), and more rounds may decide it; or the direction is significant but the gap is inside the noise (`inside_noise`), and a quieter machine, pinning with `--cpus`, or a workload with less variation may decide it; or a downgrade applied, `order_unbalanced` or `sensitive_to_disturbed_rounds`. See [verdicts](https://eugo.io/docs/pairbench/latest/method/verdicts/).

### Why NO VERDICT?

The comparison could not be graded, and `reason` says why: too few rounds, no twin, a value of zero, a failed positive control and others. See [the reasons](https://eugo.io/docs/pairbench/latest/method/verdicts/#reasons-for-no-verdict).

### Can I run on a shared or busy machine?

Yes. Under the default `warn` mode the random noise of a busy machine widens the noise floor instead of voiding the run, the results say the machine was busy, and every report prints how busy other work kept it beside the verdicts. Load that slows one side more than the other, such as a wide thread team beside a busy neighbor, does not widen the floor: `--beside cpu:25,cache:50` runs the same comparison beside generated load to show whether a verdict holds under it. Pin with `--cpus`, take a lock with `--lock` if others agree to use it, or wait with `--wait-quiet`. See [shared machines](https://eugo.io/docs/pairbench/latest/method/shared-machines/).

### Is there a config file that is read by default?

No. A config file launches containers and commands, so only `--config` or `PAIRBENCH_CONFIG` loads one. Treat a config from someone else as code.

## What a run tells you besides the verdict

- **The positive control.** One more entry in every round runs the baseline's workload twice
  in one start. It must read as twice the value. If it does not, something other than the
  work is inside the measurement, and every comparison of the run gets `NO VERDICT`
  ([positive control](https://eugo.io/docs/pairbench/latest/method/positive-control/)).
- **The cost of a launch.** For command and Python environment sides, every run times an
  empty command through the same launch path and reports it, with a note on any timed value
  that the cost could noticeably move
  ([launch cost](https://eugo.io/docs/pairbench/latest/method/launch-cost/)).
- **The diagnostics.** After the measured rounds, each side is launched again under
  instruments, untimed: resource figures, counters and sampled stacks, from `perf`, from a
  sampler of pairbench's own or, with `explain.stack_instrument = "pyspy"` and the `pyspy`
  extra, from py-spy, which also samples the processes a side starts. Findings describe a
  difference and never name a cause
  ([diagnostics](https://eugo.io/docs/pairbench/latest/method/diagnostics/)).
- **The output check.** With `[outputs]` in the config, every round launch keeps its outputs
  and each subject's are checked against each baseline's, exact, within a tolerance or token
  by token, beside the speed; a FASTER whose outputs differ reads `UNRESOLVED`
  ([output check](https://eugo.io/docs/pairbench/latest/method/output-check/)).
  `pairbench outputs` checks two saved outputs the same way.
- **Cold caches.** `launch.fresh_dirs` gives every launch of a command or Python environment
  side new empty folders for the caches you name, so a compile cache starts cold in every
  launch ([paired rounds](https://eugo.io/docs/pairbench/latest/method/paired-rounds/#cold-caches-in-every-launch)).
- **The charts and the report page.** With the `plot` extra a run draws its charts, and every
  run writes one self-contained `report.html` with the verdicts, the controls and the
  flame graphs.

## Why pairbench is not written in native code

The figures for this section come from one run of
[`tools/launch_cost.py`](https://github.com/eugo-inc/pairbench/blob/main/tools/launch_cost.py)
on one
[`c4a-standard-4`](https://github.com/eugo-inc/pairbench/blob/main/docs/figures/launch-cost/machine-class.txt)
machine, kept as
[`docs/figures/launch-cost/results.json`](https://github.com/eugo-inc/pairbench/blob/main/docs/figures/launch-cost/results.json).

- Between the clock reads that start and stop a launch, pairbench does nothing it can avoid:
  it starts no sampler, writes no record and reads no output until the second read
  ([how a launch is timed](https://eugo.io/docs/pairbench/latest/method/launch-cost/)).
- Every run measures the cost of a launch and reports it. On that machine an empty launch cost
  {{fig:launch_cost.median}} in the median, with {{fig:launch_cost.spread}} between the first
  and third quartiles.
- That cost is the same on every side. An image side is timed by the container engine, so
  the tool is outside its time altogether.
- In a run, the start of a process and the workload dominate; the tool's own part is small
  beside them. The run's workload, a few lines of Python, took {{fig:wall.default.median}} in
  the median with the interpreter's default start-up and {{fig:wall.nosite.median}} without
  its `site` module, against {{fig:launch_cost.median}} for an empty launch.
- A core in pure Python on the standard library installs anywhere with no compiler, and is
  easy to read and to audit.
- A native launcher can be added as a plug-in if a real case needs one.

<details>
<summary>How the run was made and kept</summary>

The script waits for a quiet machine on the host before the run starts; inside the container
the run records only what its own checks can see from there. The launch-cost results are kept
without their sidecar because the results hide the two side commands; the commands are the
constants of `tools/launch_cost.py`, so a reader runs that script to repeat the run rather than
recomputing the hashes.

</details>

## The tools it launches and reads

pairbench does not replace benchmark tools. It launches them, one launch per side per round,
and reads what they produce. Each has a guide:

| Driver | Reads |
|---|---|
| [`wall`](https://eugo.io/docs/pairbench/latest/guides/wall/) | the run time of each launch |
| [`lines`](https://eugo.io/docs/pairbench/latest/guides/lines/) | `::pairbench::` lines a workload prints |
| [`gbench`](https://eugo.io/docs/pairbench/latest/guides/gbench/) | Google Benchmark JSON output |
| [`nvbench`](https://eugo.io/docs/pairbench/latest/guides/nvbench/) | NVBench JSON output |
| [`pytest-benchmark`](https://eugo.io/docs/pairbench/latest/guides/pytest-benchmark/) | pytest-benchmark JSON output |
| [`hyperfine`](https://eugo.io/docs/pairbench/latest/guides/hyperfine/) | hyperfine JSON output |
| [`perf`](https://eugo.io/docs/pairbench/latest/guides/perf/) | `perf stat` counters |
| [`llama-bench`](https://eugo.io/docs/pairbench/latest/guides/llama-bench/) | llama-bench JSON output |
| [`guidellm`](https://eugo.io/docs/pairbench/latest/guides/guidellm/) | GuideLLM reports for a serving side |
| [`aiperf`](https://eugo.io/docs/pairbench/latest/guides/aiperf/) | AIPerf reports for a serving side |
| [`vllm-bench`](https://eugo.io/docs/pairbench/latest/guides/vllm-bench/) | `vllm bench serve` results for a serving side |

Container images run under docker or podman. `perf`, and GPU profilers you have installed
yourself, can be called for counters, sampled stacks and profiles; pairbench does not include,
download or redistribute any of them. See
[THIRD_PARTY_NOTICES.md](https://github.com/eugo-inc/pairbench/blob/main/THIRD_PARTY_NOTICES.md).

## Examples

Worked examples you can run, called showcases, in the [showcases folder](https://github.com/eugo-inc/pairbench/tree/main/showcases) of the repository and on the [showcases page](https://eugo.io/docs/pairbench/latest/showcases/) of the documentation site. Each showcase is a folder with a config, a one-command `run.sh`, images pinned by digest and its workload. No approved result is published for any of them yet.

| Showcase | Compares |
|---|---|
| [numpy-pip-vs-conda](https://github.com/eugo-inc/pairbench/blob/main/showcases/numpy-pip-vs-conda/README.md) | NumPy from pip against NumPy from conda |
| [noisy-neighbour](https://github.com/eugo-inc/pairbench/blob/main/showcases/noisy-neighbour/README.md) | one image against itself, quiet and beside a load generator |
| [pipeline-slowdown-check](https://github.com/eugo-inc/pairbench/blob/main/showcases/pipeline-slowdown-check/README.md) | two revisions of a small library, as a check in a pipeline |
| [python-versions](https://github.com/eugo-inc/pairbench/blob/main/showcases/python-versions/README.md) | two Python versions |
| [inference-server-versions](https://github.com/eugo-inc/pairbench/blob/main/showcases/inference-server-versions/README.md) | two versions of an inference server |
| [gpu-kernel](https://github.com/eugo-inc/pairbench/blob/main/showcases/gpu-kernel/README.md) | a GPU kernel in two CUDA development images |
| [vendor-container-vs-pip](https://github.com/eugo-inc/pairbench/blob/main/showcases/vendor-container-vs-pip/README.md) | a vendor framework container against a pip install |

For a first run, the [quick start](https://eugo.io/docs/pairbench/latest/quickstart/) walks through a workload, the plan, the run and the verdict, and the [driver guides](https://eugo.io/docs/pairbench/latest/guides/) show how pairbench reads each benchmark tool.

## For AI agents

| Entry point | What it is |
|---|---|
| [For AI agents](https://eugo.io/docs/pairbench/latest/agents/) | the loop, the exit codes and how to report a result |
| [llms.txt](https://github.com/eugo-inc/pairbench/blob/main/llms.txt) | a short map of the documentation |
| [skills/pairbench](https://github.com/eugo-inc/pairbench/blob/main/skills/pairbench/SKILL.md) | a skill, installed with `pairbench skill install --dir PATH` |
| `pairbench mcp` | a tool server over standard input and output, with the `mcp` extra ([tool server reference](https://eugo.io/docs/pairbench/latest/reference/tool-server/)) |
| `pairbench schema results` | the JSON Schema of the results; programs read `comparisons[].outcome` and `comparisons[].reason` |

A client that reads an MCP settings file starts the tool server with:

```json
{"mcpServers": {"pairbench": {"command": "pairbench", "args": ["mcp"]}}}
```

Listed on MCPRush:

[![pairbench MCP server](https://mcprush.com/badge/pairbench-mcp/card.svg)](https://mcprush.com/to/pairbench-mcp?ref=badge)

<!-- mcp-name: io.github.eugo-inc/pairbench -->

## Documentation

The full documentation is at [https://eugo.io/docs/pairbench/latest/](https://eugo.io/docs/pairbench/latest/). Its pages are written in Markdown in the
[docs folder](https://github.com/eugo-inc/pairbench/tree/main/docs) of this repository, and the site is
built from them. The address [https://eugo.io/docs/pairbench/](https://eugo.io/docs/pairbench/) always leads to the
latest version.

| Page | What it holds |
|---|---|
| [Install](https://eugo.io/docs/pairbench/latest/install/) | pip on Linux or macOS with Python 3.11 or newer, and the optional extras |
| [Quick start](https://eugo.io/docs/pairbench/latest/quickstart/) | a first comparison step by step: a workload, the plan, the run and the verdict |
| [Concepts](https://eugo.io/docs/pairbench/latest/concepts/) | the terms used on every page: side, baseline, twin, round, case, noise floor, verdict |
| [Method](https://eugo.io/docs/pairbench/latest/method/) | the chain behind every verdict: paired rounds, the noise floor, the sign test, the correction and the rule |
| [Guides](https://eugo.io/docs/pairbench/latest/guides/) | one guide per driver: what it reads and its default primary cases |
| [Reference](https://eugo.io/docs/pairbench/latest/reference/) | every command, flag, config key, exit code, text code, results field and public Python name |
| [FAQ](https://eugo.io/docs/pairbench/latest/faq/) | short answers about launches, UNRESOLVED and NO VERDICT, busy machines and more |
| [Changelog](https://eugo.io/docs/pairbench/latest/changelog/) | what each release added and changed |

## How it relates to other tools

Most of these pieces exist in other tools. pairbench combines paired alternating rounds, a
measured same-against-same noise floor, an exact sign test and a correction for testing
several cases, with container images as first-class sides and built-in readers for several
benchmark tools. If you know a tool that does the same, tell us.

The [comparison page](https://eugo.io/docs/pairbench/latest/comparison/) describes other
tools by what their own documentation says, with a link and the version read.

## Limits

- Baselines, not every pair: each subject is compared with each baseline (one, or several with
  `--baseline a,b`), never every side with every other.
- One machine: sides alternate on one host; there is no launcher for cluster schedulers yet.
- Energy is GPU energy only; CPU and wall-socket power are not measured.
- An endpoint that is already running cannot be a side.
- Linux and macOS; no Windows.
- No history of results over time, and no re-running of a published results file on
  another machine.
- A verdict holds for the machine, the load and the rounds it was measured on.
- A serving experiment runs few rounds by default; the note below says how often that catches
  a real difference.

<details>
<summary>How often 8 rounds catch a real difference in a serving experiment</summary>

A serving round is long, so the default round count is small: `--rounds auto` gives 8
rounds for a serving experiment, and 8 rounds miss many small real differences. With a board
of 4 primary metrics and the new side truly slower by twice the noise, 8 rounds give SLOWER
for only about a third of the metrics (33 to 39 percent on the
[error-rate page](https://eugo.io/docs/pairbench/latest/method/error-rates/)); 16 rounds,
with `--rounds 16`, give it for about 85 percent (83 to 88 percent). A difference of four
times the noise is caught at 8 rounds 92 to 98 percent of the time. A miss at 8 rounds reads
UNRESOLVED or TIE, not a wrong verdict. Verdicts in the wrong direction across the 162
settings of that page with a real difference: none in the simulated experiments. With no real
difference, the largest share of experiments with any verdict is 1.3 percent, under the rule's
alpha of 5 percent.

</details>

## Cite, license, contributing, security

- Cite it with [CITATION.cff](https://github.com/eugo-inc/pairbench/blob/main/CITATION.cff).
- Licensed under the Apache License 2.0:
  [LICENSE](https://github.com/eugo-inc/pairbench/blob/main/LICENSE) and
  [NOTICE](https://github.com/eugo-inc/pairbench/blob/main/NOTICE).
- [CONTRIBUTING.md](https://github.com/eugo-inc/pairbench/blob/main/CONTRIBUTING.md) says what
  the repository may hold and how to add a driver or a showcase.
- [SECURITY.md](https://github.com/eugo-inc/pairbench/blob/main/SECURITY.md) says how to report
  a vulnerability privately.

### Status and roadmap

- **Status: beta.** The package is marked `Development Status :: 4 - Beta`, and its releases
  are numbered 0.x. A release can still change the command line or the Python names; the
  [changelog](https://eugo.io/docs/pairbench/latest/changelog/) lists every change and marks the breaking ones, and a change to
  the meaning of a results document comes with a new schema version.
- **Roadmap.** No roadmap is published. The [changelog](https://eugo.io/docs/pairbench/latest/changelog/) says what each release
  added, [Limits](#limits) lists what pairbench does not do today, and a request for a feature
  goes to [GitHub Issues](https://github.com/eugo-inc/pairbench/issues).
## Questions, help and links

- **Ask a question or talk about pairbench:** start a discussion in [GitHub Discussions](https://github.com/eugo-inc/pairbench/discussions). A problem or a feature request goes to [GitHub Issues](https://github.com/eugo-inc/pairbench/issues).
- **Help:** the [documentation](https://eugo.io/docs/pairbench/latest/) and its [FAQ](https://eugo.io/docs/pairbench/latest/faq/) answer the common questions, and `pairbench doctor` says what your machine supports.
- **Security:** report a vulnerability privately, as [SECURITY.md](https://github.com/eugo-inc/pairbench/blob/main/SECURITY.md) says.
- **Website:** the documentation site, [https://eugo.io/docs/pairbench/latest/](https://eugo.io/docs/pairbench/latest/), with a [quick start](https://eugo.io/docs/pairbench/latest/quickstart/) and the [showcases](https://eugo.io/docs/pairbench/latest/showcases/), comparisons you can run with one command each. There is no hosted playground or live demo: pairbench measures your own machine, and the [demo recording](https://github.com/eugo-inc/pairbench/blob/main/docs/readme/demo.gif) shows a session.
- **Package:** [pairbench on PyPI](https://pypi.org/project/pairbench/).

<br>

<p align="center"><sub>pairbench is made by <a href="https://eugo.io">Eugo</a></sub></p>
