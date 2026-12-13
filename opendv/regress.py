"""`opendv regress`: build targets, run every selected test once per seed, merge coverage, write the dashboard."""

import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from . import buildcache, config
from .coverage import group_summary, load_cov, merge_code_coverage, merge_coverage, write_merged_yaml
from .report import build_site
from .results import fill_result
from .run import repro_cmd
from .seeds import draw_seeds, new_master_seed
from .simulator import list_target, simulate


@dataclass
class Options:
    seeds: int | list[int] | None = None  # CLI override: a count (random) or an explicit list
    master_seed: int | None = None
    jobs: int = os.cpu_count() or 4
    code_cov: bool = False
    waves: bool | None = None  # CLI override of the config; None = use the config
    cov_from_failed: bool = False
    skip_build: bool = False  # never compile: use the cached builds, or fail
    rebuild: bool = False  # compile even if a cached build is up to date
    out: Path | None = None
    argv: str = ""
    all_: bool = False  # --all: nothing to run is a note, not an error
    suite: str | None = None  # --suite: each target runs its dv.suites entry of this name


def use_waves(project: config.Project, target: config.Target, opts: Options, e: config.TestEntry | None = None) -> bool:
    """Does this run dump waves: --waves/--no-waves, else the test's, target's or project's setting."""
    return opts.waves if opts.waves is not None else project.waves_for(target, e)


def build_waves(project: config.Project, target: config.Target, opts: Options) -> bool:
    """Does the target's build need waveform support: if any of its runs may dump."""
    return opts.waves if opts.waves is not None else project.build_waves(target)


def run_test(spec: dict) -> dict:
    """Worker: one test, one seed, one simulator process. Never raises -- a
    crashed run is a result too (status='error'), not a reason to abort."""
    run_dir = Path(spec["run_dir"])
    t0 = time.monotonic()
    err = simulate(spec, run_dir, test_filter="^" + re.escape(spec["fullname"]) + "$", seed=spec["seed"],
                    env={"OPENDV_SEED": str(spec["seed"]), "OPENDV_RUN_DIR": str(run_dir)}, waves=spec["waves"],
                    timeout_s=spec.get("timeout_s"))
    return {"target": spec["target"], "test": spec["test"], "func": spec["func"], "fullname": spec["fullname"],
            "seed": spec["seed"],
            "run_dir": str(run_dir), "wall_s": time.monotonic() - t0, "runner_error": err, "t0": t0, "t1": time.monotonic()}


def progress_line(i: int, n: int, r: dict) -> str:
    """One finished run, printed as it finishes: `[12/96] PASS  blk:test_x  seed 123  4.1s`.
    A failure or error also gets its message, log and repro line at once."""
    fill_result(r)  # collect_target reads it again later; that is harmless
    w = len(str(n))
    line = (f"[{i:>{w}}/{n}] {r['status'].upper():<5} {r['target']}:{r['test']}  seed {r['seed']}  "
            f"{r['wall_s']:.1f}s")
    if r["status"] in ("fail", "error"):
        at = f" (detected @ {r['detected_ns']:.0f} ns)" if "detected_ns" in r else ""
        line += (f"\n        {r['message']}{at}\n        log:   {Path(r['run_dir']) / 'sim.log'}"
                 f"\n        repro: {repro_cmd(r['target'], r['test'], r['seed'])}")
    return line


def coverage_note(runs: list[dict], merged: int, cov_from_failed: bool) -> str:
    """Why some runs are missing from the merged coverage: failed runs left out on purpose,
    and runs that wrote no coverage file (a test that doesn't sample, or a skipped test)."""
    failed = 0 if cov_from_failed else sum(r["status"] not in ("pass", "skip") for r in runs)
    no_file = len(runs) - merged - failed
    parts = ([f"{failed} failed/errored left out; --cov-from-failed to include"] if failed else []) \
        + ([f"{no_file} wrote no coverage file"] if no_file else [])
    return f"  ({'; '.join(parts)})" if parts else ""


def collect_target(project: config.Project, target: config.Target, runs: list[dict], out: Path,
                   tests: list[str], seeds: dict[str, list[int]], seed_mode: str, filt: list[str],
                   master: int, opts: Options) -> dict:
    """Parse one target's finished runs, merge coverage, print and write its summary."""
    order = {t: i for i, t in enumerate(tests)}
    runs = sorted(runs, key=lambda r: (order[r["test"]], r["seed"]))
    wall = max(r["t1"] for r in runs) - min(r["t0"] for r in runs)
    cov_by_run: dict[tuple[int, int], dict] = {}
    for r in runs:
        r.pop("t0"), r.pop("t1")
        fill_result(r)
        cov = load_cov(Path(r["run_dir"]) / target.functional_cov) if target.functional_cov else {}
        # A failed test's coverage isn't trustworthy: the run stopped where the failure hit.
        if cov and (r["status"] in ("pass", "skip") or opts.cov_from_failed):
            cov_by_run[(order[r["test"]], r["seed"])] = cov
    merged = merge_coverage(cov_by_run)
    write_merged_yaml(out / "merged_coverage.yml", merged["bins"])
    ok_dirs = [Path(r["run_dir"]) for r in runs if r["status"] in ("pass", "skip") or opts.cov_from_failed]
    code_cov = merge_code_coverage(out, ok_dirs, f"{target.name} code coverage") if opts.code_cov else None

    n_seeds = max(len(v) for v in seeds.values())
    print(f"\n=== {target.name} ({target.toplevel})  {len(tests)} test(s) x {n_seeds} seed(s)")
    print(f"{'test':<40} {'passed':>7} {'sim ns':>9} {'wall s':>7}  new bins")
    seen: set = set()
    for name in tests:
        mine_runs = [r for r in runs if r["test"] == name]
        new = 0
        for r in mine_runs:
            mine = {k for k, v in merged["first_seed"].items() if v == (order[name], r["seed"])}
            new += len(mine - seen)
            seen |= mine
        print(f"{name:<40} {f'{sum(r['status'] == 'pass' for r in mine_runs)}/{len(mine_runs)}':>7} "
              f"{sum(r['sim_ns'] for r in mine_runs):>9.0f} {sum(r['wall_s'] for r in mine_runs):>7.1f}  +{new}")
    bad = [r for r in runs if r["status"] in ("fail", "error")]
    if bad:
        print("FAILURES")
    for r in bad:
        rd = Path(r["run_dir"])
        waves = f"   waves: {rd / 'dump.fst'}" if (rd / "dump.fst").exists() else ""
        print(f"  {r['test']} seed {r['seed']}: {r['status']}{waves}\n      log: {rd / 'sim.log'}")
        print(f"      detected @ {r.get('detected_ns', r['sim_ns']):>7.0f} ns  {r['message']}")
        print(f"      repro: {repro_cmd(target.name, r['test'], r['seed'])}")

    holes = sorted(k for k, h in merged["bins"].items() if h == 0)
    if target.functional_cov:
        print(f"MERGED FUNCTIONAL COVERAGE over {len(cov_by_run)} of {len(runs)} run(s)"
              + coverage_note(runs, len(cov_by_run), opts.cov_from_failed))
        for grp, (hit, size) in group_summary(merged["bins"]).items():
            print(f"  {grp:<20} {hit:>3}/{size:<3} {100 * hit / size:5.1f}%")
        for name, b in holes:
            print(f"  hole: {name} {b}")
    if code_cov:
        print(f"CODE COVERAGE ({code_cov['runs']} run(s) merged)")
        for t, v in code_cov["by_type"].items():
            print(f"  {t:<8} {v['hit']:>4}/{v['size']:<4} {100 * v['hit'] / v['size']:5.1f}%")

    summary = {
        "target": target.name, "toplevel": target.toplevel, "master_seed": master, "seed_mode": seed_mode,
        "tests": tests, "seeds": seeds,
        "seeds_override": opts.seeds,  # None: each test's seeds came from opendv.yaml
        "wall_s": wall, "testcase": ", ".join(filt) if filt else None, "suite": opts.suite,
        "functional_configured": bool(target.functional_cov),
        "waves": use_waves(project, target, opts),
        "runs": runs,
        "coverage": {
            "groups": {g: {"hit": h, "size": s} for g, (h, s) in group_summary(merged["bins"]).items()},
            "holes": [f"{n} {b}" for n, b in holes],
            "first_seed": {f"{n} {b}": {"test": tests[i], "seed": sd} for (n, b), (i, sd) in merged["first_seed"].items()},
        },
        "code_coverage": code_cov,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def regress(project: config.Project, selections: list[config.Selection], opts: Options) -> int:
    """`opendv regress`: run the selected targets as one regression. Returns the exit code."""
    with ExitStack() as held:  # the builds stay locked until the regression is over
        return _regress(project, selections, opts, held)


def _regress(project: config.Project, selections: list[config.Selection], opts: Options, held: ExitStack) -> int:
    if opts.suite:
        selections, missing = config.by_suite(selections, opts.suite, opts.all_)
        if missing:
            print(f"skipping {len(missing)} target(s) with no '{opts.suite}' suite: {', '.join(missing)}")
        if not selections:
            print(f"nothing to run: no target has a '{opts.suite}' suite yet")
            return 0
    for s in selections:
        if s.tests and not s.target.modules:
            raise config.ConfigError(f"target '{s.target.name}' has no tests yet (no dv.tests, or no test file yet)")
    untested = [s.target.name for s in selections if not s.target.modules]
    selections = [s for s in selections if s.target.modules]
    if untested:
        print(f"skipping {len(untested)} target(s) with no tests yet: {', '.join(untested)} (`opendv lint` checks them)")
    if not selections:
        if opts.all_:
            print("nothing to run: no target has tests yet")
            return 0
        raise config.ConfigError("none of the selected targets has tests yet")
    master = opts.master_seed or new_master_seed()
    code_cov = opts.code_cov or project.defaults.code_cov
    reg = opts.out.resolve() if opts.out else project.results_dir / time.strftime("%Y%m%d-%H%M%S")
    n = 1
    while reg.exists() and not opts.out:  # two regressions started in the same second
        n += 1
        reg = project.results_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{n}"
    reg.mkdir(parents=True, exist_ok=True)
    targets = [s.target for s in selections]

    print(f"regression {reg.name}   master seed {master}   (replay: --master-seed {master})", flush=True)
    t_start = time.monotonic()
    print(f"building {len(targets)} target(s): {', '.join(t.name for t in targets)}", flush=True)
    with ThreadPoolExecutor(max_workers=max(1, min(len(targets), opts.jobs))) as pool:
        got = list(pool.map(lambda t: buildcache.get(project, t, code_cov=code_cov, waves=build_waves(project, t, opts),
                                                     rebuild=opts.rebuild, build_only_if_missing=not opts.skip_build),
                            targets))
    builds: dict[str, Path] = {}
    for t, (b, err) in zip(targets, got):
        if b:
            held.enter_context(b)
            builds[t.name] = b.dir
        print(f"  {t.name}: " + ("FAILED" if err else "reused (sources unchanged)" if b.reused
                                 else f"built in {b.secs:.1f}s"), flush=True)
    broken = [(t, err) for t, (_, err) in zip(targets, got) if err]
    for t, err in broken:
        print(f"\nBUILD ERROR in {t.name}:\n{err}", file=sys.stderr)
    if broken:
        return 2

    def base(t: config.Target) -> dict:
        return {"target": t.name, "toplevel": t.toplevel, "modules": t.modules,
                "sys_path": [str(p) for p in t.sys_path], "build_dir": str(builds[t.name]),
                "plusargs": project.plusargs_for(t)}

    # Which tests does each target have? cocotb only knows inside a simulator.
    with ProcessPoolExecutor(max_workers=max(1, min(len(targets), opts.jobs))) as pool:
        listed = {r["target"]: r for r in pool.map(
            list_target, [{**base(t), "list_dir": str(reg / "_list" / t.name)} for t in targets])}
    shutil.rmtree(reg / "_list", ignore_errors=True)
    plan: dict[str, dict] = {}
    active = []
    for s in selections:
        t = s.target
        if listed[t.name]["error"]:
            print(f"\nCANNOT LIST TESTS of {t.name}:\n{listed[t.name]['error']}", file=sys.stderr)
            return 2
        shorts = [f.rsplit(".", 1)[1] for f in listed[t.name]["names"]]
        dup = sorted({n for n in shorts if shorts.count(n) > 1})
        if dup:  # results, seeds and the dashboard are keyed by the short test name
            print(f"\n{t.name}: test name(s) defined in more than one module: {', '.join(dup)}", file=sys.stderr)
            return 2
        full_of = dict(zip(shorts, listed[t.name]["names"]))
        try:
            all_units = config.units(t, shorts)  # a dv.tests entry naming no test function is an error here
        except config.ConfigError:
            shutil.rmtree(reg, ignore_errors=True)
            raise
        chosen = [u for u in all_units if config.selected(u, s.tests)]
        if s.suite:  # a suite is written down once and run unattended: a stale name must not just drop out
            stale = [p_ for p_ in s.tests if not any(config.selected(u, [p_]) for u in all_units)]
            if stale:
                print(f"\n{t.name}: suite '{s.suite}' lists {', '.join(stale)}, which match(es) no test "
                      f"(tests: {', '.join(u.name for u in all_units)})", file=sys.stderr)
                shutil.rmtree(reg, ignore_errors=True)
                return 2
        skipped = [u.name for u in all_units if u.skip and u not in chosen]
        if skipped:
            print(f"  {t.name}: not running {', '.join(skipped)} (skip: true; name it to run it)", flush=True)
        if not chosen:
            if s.tests:
                print(f"\nno test of {t.name} matches {', '.join(s.tests)} (tests: "
                      f"{', '.join(u.name for u in all_units)})", file=sys.stderr)
                return 2
            continue  # every test of the target is skip: true
        specs_ = {u.name: opts.seeds if opts.seeds is not None else project.seeds_for(t, u) for u in chosen}
        modes = {"list" if isinstance(v, list) else "random" for v in specs_.values()}
        plan[t.name] = {
            "tests": [u.name for u in chosen], "units": {u.name: u for u in chosen},
            "full": {u.name: full_of[u.func] for u in chosen},
            "mode": modes.pop() if len(modes) == 1 else "mixed",
            # every test draws its own seeds, a pure function of (master seed, target, test)
            "seeds": {n_: list(v) if isinstance(v, list) else draw_seeds(master, f"{t.name}:{n_}", v)
                      for n_, v in specs_.items()}}
        active.append(s)
    selections = active
    if not selections:
        print("nothing to run: every selected test is skip: true")
        shutil.rmtree(reg, ignore_errors=True)
        return 0

    specs, by_target = [], {}
    for s in selections:
        t = s.target
        for name in plan[t.name]["tests"]:
            u = plan[t.name]["units"][name]
            for seed in plan[t.name]["seeds"][name]:
                specs.append({**base(t), "plusargs": project.plusargs_for(t, u), "test": name, "func": u.func,
                              "fullname": plan[t.name]["full"][name], "seed": seed,
                              "run_dir": str(reg / t.name / name / f"seed_{seed}"),
                              "waves": use_waves(project, t, opts, u), "timeout_s": project.timeout_for(t, u)})
    print(f"running {len(specs)} simulator run(s) on {opts.jobs} worker(s) -> {reg}", flush=True)
    with ProcessPoolExecutor(max_workers=opts.jobs) as pool:
        futures = [pool.submit(run_test, sp) for sp in specs]
        for i, fut in enumerate(as_completed(futures), 1):
            r = fut.result()
            by_target.setdefault(r["target"], []).append(r)
            print(progress_line(i, len(specs), r), flush=True)

    summaries = []
    for s in selections:
        t = s.target
        out = reg / t.name
        out.mkdir(parents=True, exist_ok=True)
        p = plan[t.name]
        summaries.append(collect_target(project, t, by_target[t.name], out, p["tests"], p["seeds"], p["mode"],
                                        [] if s.suite else s.tests, master, opts))

    wall = time.monotonic() - t_start
    (reg / "regression.json").write_text(json.dumps({
        "id": reg.name, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "master_seed": master, "argv": opts.argv,
        "project": project.name, "wall_s": wall, "targets": [s.target.name for s in selections],
    }, indent=2))

    bad = [s["target"] for s in summaries if any(r["status"] in ("fail", "error") for r in s["runs"])]
    print(f"\n{'target':<14} {'status':<6} {'tests passed':>13} {'seeds':>6}")
    for s in summaries:
        rr = s["runs"]
        print(f"{s['target']:<14} {'FAIL' if s['target'] in bad else 'pass':<6} "
              f"{f'{sum(r['status'] == 'pass' for r in rr)}/{len(rr)}':>13} {max(len(v) for v in s['seeds'].values()):>6}")
    site = build_site(reg.parent, only=reg)
    print(f"\n{len(specs)} runs in {wall:.1f}s\ndashboard: {reg / 'index.html'}  (all regressions: {site})")
    return 1 if bad else 0
