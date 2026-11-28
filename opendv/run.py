"""`opendv run`: one test, one seed, for debugging. Everything lands in one folder, with no regression history."""

import re
import shutil
from contextlib import ExitStack
import sys
from pathlib import Path

from . import buildcache, config
from .results import fill_result, parse_results
from .seeds import new_master_seed
from .simulator import list_target, simulate


TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def sim_run_dir(project: config.Project, target: config.Target, test: str, tag: str) -> Path:
    return project.sim_dir / target.name / test / f"build_{tag}"


def repro_cmd(target: str, test: str, seed: int, tag: str = "1", waves: bool = True) -> str:
    """The `opendv run` command that repeats one test with one seed."""
    return f"opendv run {target}:{test} --seed {seed}" + ("" if tag == "1" else f" --tag {tag}") + ("" if waves else " --no-waves")


def run(project: config.Project, target: config.Target, test: str, *, seed: int | None = None,
            tag: str = "1", waves: bool = True, rebuild: bool = False) -> int:
    """`opendv run`: run one test with one seed; its results go in
    <project>/sim/<target>/<test>/build_<tag>/. The same tag overwrites that folder; a new tag keeps
    the old results next to it. The compiled model comes from the build cache (buildcache.py), so
    the target compiles only when its sources or settings changed, or with rebuild.
    Returns 0 on pass, 1 on a failing test, 2 on any other problem."""
    entry = config.entry_for(target, test)  # a dv.tests entry's settings, by its name
    with ExitStack() as held:  # the build stays locked until the run is over
        return _run(project, target, test, entry, seed=seed, tag=tag, waves=waves, rebuild=rebuild, held=held)


def _run(project, target, test, entry: config.TestEntry, *, seed, tag, waves, rebuild, held: ExitStack) -> int:
    seed = seed or new_master_seed()
    d = sim_run_dir(project, target, test, tag)
    if (d / "Vtop.mk").exists():  # a run folder from before the build cache: its own compiled model
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)
    for stale in ("results.xml", "sim.log", "dump.fst", "coverage.yml"):
        (d / stale).unlink(missing_ok=True)
    print(f"{target.name}:{test}   seed {seed}   tag {tag}   waves {'on' if waves else 'off'}\n  dir: {d}", flush=True)
    if entry.name != entry.func or entry.plusargs or entry.timeout_s is not None:
        lim = project.timeout_for(target, entry)
        print(f"  dv.tests entry: function {entry.func}, plusargs {' '.join(entry.plusargs) or '(none)'}, "
              f"timeout {config.fmt_duration(lim) if lim else 'none'}", flush=True)

    build, err = buildcache.get(project, target, code_cov=False, waves=waves, rebuild=rebuild)
    if err:
        print(f"\nBUILD ERROR in {target.name}:\n{err}", file=sys.stderr)
        return 2
    held.enter_context(build)
    print(f"  {'reused the build (sources unchanged)' if build.reused else f'built in {build.secs:.1f}s'}"
          f": {build.dir}", flush=True)

    spec = {"target": target.name, "toplevel": target.toplevel, "modules": target.modules,
            "sys_path": [str(p) for p in target.sys_path], "build_dir": str(build.dir),
            "plusargs": project.plusargs_for(target, entry)}
    err = simulate(spec, d, test_filter=rf"^\w+\.{re.escape(entry.func)}$", seed=seed,
                    env={"OPENDV_SEED": str(seed), "OPENDV_RUN_DIR": str(d)}, waves=waves,
                    timeout_s=project.timeout_for(target, entry))
    found = parse_results(d)
    if len(found) != 1:
        if found:
            print(f"\n{target.name}: test name '{test}' is defined in more than one module", file=sys.stderr)
        else:  # no such test, or the simulator died before reporting; list what exists to tell which
            listed = list_target({**spec, "list_dir": str(d / "_list")})
            shutil.rmtree(d / "_list", ignore_errors=True)
            names = [f.rsplit(".", 1)[1] for f in listed["names"]]
            if names and entry.func not in names:
                print(f"\nno test '{entry.func}' in {target.name} (tests: {', '.join(names)})", file=sys.stderr)
                shutil.rmtree(d, ignore_errors=True)  # nothing worth keeping: a mistyped name
                try:
                    d.parent.rmdir()
                except OSError:
                    pass
            else:
                print(f"\nthe simulator produced no result for {test}:\n{err}\nlog: {d / 'sim.log'}", file=sys.stderr)
        return 2

    r = {"run_dir": str(d), "test": test, "func": entry.func, "runner_error": err}
    fill_result(r)
    status = r["status"].upper()
    print(f"\n{status}  {test}   seed {seed}   sim time {r['sim_ns']:.0f} ns")
    if r["status"] != "pass":
        where = f"  (detected @ {r['detected_ns']:.0f} ns)" if "detected_ns" in r else ""
        print(f"  {r['message']}{where}")
    print(f"  log:   {d / 'sim.log'}")
    if (d / "dump.fst").exists():
        print(f"  waves: {d / 'dump.fst'}")
    print(f"  rerun: {repro_cmd(target.name, test, seed, tag, waves)}")
    return {"pass": 0, "fail": 1}.get(r["status"], 2)
