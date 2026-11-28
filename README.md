# opendv

A plug-and-play open-source design-verification stack: **Verilator** + **cocotb**
with multi-seed regression, merged functional and code coverage, and a static
HTML dashboard. The toolchain ships as a Docker image so versions always match.

**Status: pre-alpha.** Verilator 5.052, cocotb 2.1.0, cocotb-coverage 2.0 (pinned in `docker/`).

## Try it

```bash
export PATH="$PWD/bin:$PATH"                           # the `opendv` wrapper runs the container

cd examples/regbus
opendv targets                                         # router, regfile, fabric, top
opendv regress --all --seeds 4                         # the whole hierarchy, random seeds
opendv run fabric:test_irq_routing                     # or one test, to debug it
opendv help                                           # commands and examples; `opendv help run` for one command (works anywhere)
open regress/index.html                                # the dashboard (any browser)
```

The first run downloads the toolchain image (`ghcr.io/idanhochman/opendv`) automatically.
To use a locally built image instead, e.g. after changing `docker/`:
`docker build -t opendv:dev -f docker/Dockerfile .` then `export OPENDV_IMAGE=opendv:dev`.

## Using it

A project is a tree of targets. Each target is one toplevel with its file list and
cocotb tests, described by an `opendv.yaml` next to it; a project-level `opendv.yaml`
lists the targets. See `examples/regbus/` (router and register file blocks, a fabric
subsystem that instantiates them, and a chip top).

Two commands run things. **`opendv run`** is for debugging: one test, one seed, waves on.
**`opendv regress`** is the regression: targets, many tests, many seeds, merged coverage and the dashboard.
**`opendv lint`** checks the RTL without simulating it.

```bash
# debug one test
opendv run fabric:test_irq_routing            # random seed (printed); waves on
cd fabric && opendv run test_irq_routing      # a test of the target you are standing in
opendv run fabric:test_irq_routing --seed 17  # replay a seed
opendv run fabric:test_irq_routing --tag 2    # keep the previous results, run again next to them
opendv run fabric:test_irq_routing --rebuild  # compile even if the cached build is up to date
opendv run fabric:test_irq_routing --no-waves

# regress
opendv regress router regfile                 # some targets
opendv regress fabric:test_irq*               # tests by glob, over several seeds
opendv regress --all --code-cov               # + Verilator line/toggle/branch coverage
opendv regress --all --waves                  # + FST waveforms (off by default; `waves: true` in opendv.yaml, project defaults or a target)
opendv regress --all --master-seed 123        # replay a regression exactly
opendv regress top --seed-list 17 99          # fixed seeds

# lint
opendv lint --all                             # verilator --lint-only -Wall on every target
opendv lint router                            # one target (or none, from inside it)
```

- **`opendv run` keeps a test's results in one folder:**
  `<project>/sim/<target>/<test>/build_<tag>/` holds `sim.log`, `results.xml`, `dump.fst` and
  `coverage.yml`. The default tag is `1`, so running again overwrites it; pass `--tag <tag>` for
  fresh results next to it. Nothing is added to the regression history or the dashboard.
- **A target compiles only when something it depends on changed.** Compiled models are cached in
  `<project>/sim/_build/<target>/`, shared by `run` and `regress`. A build is reused while its
  settings (build args, parameters, waves, code coverage, the Verilator and cocotb versions) are
  the same and every file Verilator read for it (file lists, sources, `` `include `` files) has the
  same contents. A waves build and a no-waves build are separate entries. The two newest builds
  per settings are kept, never one that a run is using; one compile at a time runs per target and
  settings, and a second caller waits for it. `--rebuild` compiles anyway; `regress --skip-build`
  never compiles and fails if a build is missing or out of date.
- **Every regression test runs in its own simulator process**, once per seed, so each starts from
  power-on and has its own log, waveform and coverage. Seeds are random by default and drawn per
  test; the master seed and every seed are recorded, and each failure in the dashboard has a
  one-test repro command (`opendv run`).
  `regress` prints a line as each run finishes (`[12/96] PASS  router:test_x  seed 123  4.1s`);
  a failure prints its message, log and repro command at once, and again in the final summary.
- **The seed reaches the RTL too.** Every simulation gets `+verilator+seed+<seed>`, the same
  seed cocotb's Python `random` gets, so the design's own randomness (`$urandom`, random
  initial values) replays with the test.
- **Simulator options** go under `sim:` in a target's `opendv.yaml` or the project's `defaults`:
  `build_args` for the Verilator compile, `plusargs` for every simulation run. Project values
  come first, then the target's. For example, random power-up values that follow the seed:

  ```yaml
  sim:
    build_args: [--x-initial, unique]
    plusargs: [+verilator+rand+reset+2]
  ```
- **`opendv lint` needs no tests.** It runs `verilator --lint-only -Wall` on each target's file
  list and toplevel, with its `parameters` and `sim.build_args`, prints Verilator's warnings and a
  line per target (`clean`, or the counts, and how many files it read), and exits 1 if any target
  has a warning or an error.
  Waive an accepted warning in the RTL, with a comment saying why
  (`/* verilator lint_off WIDTHTRUNC */` ... `/* verilator lint_on WIDTHTRUNC */`), or in a `.vlt`
  file in the file list.
- **A target can start without RTL or tests.** It needs only `toplevel` and `rtl.filelist`.
  - A file list that names no source file yet means **no RTL yet**: `opendv lint --all` skips the
    target with a note, and naming it (`opendv lint <target>`) is an error.
  - No `dv` key, or a `dv.tests` glob that matches no file yet, means **no tests yet**:
    `opendv lint` checks it, `opendv regress` skips it with a note, and `opendv run` says so.
  - `opendv targets` shows both. With `--all`, a project where nothing has RTL or tests yet is a
    note and exit 0, so CI can run `opendv lint --all` and `opendv regress --all` from day one.
- **Run from anywhere in the project.** The wrapper mounts the project root and keeps your
  working directory.
- **Tests write `coverage.yml`** (cocotb-coverage) into the run directory when a target sets
  `coverage.functional`, at the end of their simulation; regression results go to
  `<project>/regress/<timestamp>/<target>/<test>/seed_<n>/`.

## Layout

`opendv/` is the Python package (`config`, the two flows `run` and `regress`, `lint`, the `simulator`, `results` and
`coverage` they use, the `report/` dashboard and the `codecov/` code-coverage pages), `docker/` the toolchain image,
`bin/opendv` the wrapper, `examples/` runnable projects, `tests/` unit tests (`pytest`).

## License

Apache-2.0. See `LICENSE` and `THIRD_PARTY_NOTICES.md`.
