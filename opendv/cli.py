"""The `opendv` command line: run, regress, lint, targets, report, help.

Parsing and dispatch only; the work is in run.py and regress.py (the two flows), lint.py, config.py
(opendv.yaml, target selection) and report/ (the dashboard).
"""

import argparse
import shlex
import sys
from pathlib import Path

from . import config


def _seeds_option(ap: argparse.ArgumentParser):
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--seeds", type=int, metavar="N", help="N random seeds per test (default: config, else 8)")
    g.add_argument("--seed-list", type=int, nargs="+", metavar="SEED", help="run exactly these seeds")


def cmd_run(args) -> int:
    from .run import TAG, run

    if not TAG.match(args.tag):
        raise config.ConfigError(f"--tag '{args.tag}': use letters, digits, '.', '_' or '-'")
    if args.seed is not None and args.seed < 1:
        raise config.ConfigError(f"--seed: {config.ZERO_SEED}")
    project, current = config.find(Path.cwd())
    sel = config.resolve(project, current, [args.test])
    if len(sel) != 1 or len(sel[0].tests) != 1 or any(c in sel[0].tests[0] for c in "*?["):
        raise config.ConfigError("`opendv run` runs one test: name it TARGET:TEST (or TEST from inside a target "
                                 "directory). For targets, several tests or several seeds use `opendv regress`.")
    if not sel[0].target.modules:
        raise config.ConfigError(no_tests(sel[0].target))
    return run(project, sel[0].target, sel[0].tests[0], seed=args.seed, tag=args.tag, waves=args.waves, rebuild=args.rebuild)


def cmd_regress(args) -> int:
    from .regress import Options, regress

    project, current = config.find(Path.cwd())
    sel = config.resolve(project, current, args.selectors, args.all)
    if args.seed_list:
        if min(args.seed_list) < 1:
            raise config.ConfigError(f"--seed-list: {config.ZERO_SEED}")
        seeds = args.seed_list
    elif args.seeds is not None:
        if args.seeds < 1:
            raise config.ConfigError("--seeds must be at least 1")
        seeds = args.seeds
    else:
        seeds = None
    opts = Options(
        seeds=seeds, master_seed=args.master_seed, code_cov=args.code_cov, waves=args.waves,
        cov_from_failed=args.cov_from_failed, skip_build=args.skip_build, rebuild=args.rebuild, out=args.out, all_=args.all,
        suite=args.suite,
        argv="opendv " + shlex.join(sys.argv[1:]))
    if args.jobs:
        opts.jobs = args.jobs
    return regress(project, sel, opts)


def no_tests(t: config.Target) -> str:
    return (f"target '{t.name}' has no tests yet (no dv.tests, or no test file yet); "
            f"`opendv lint {t.name}` checks its RTL")


def cmd_lint(args) -> int:
    from .lint import lint

    project, current = config.find(Path.cwd())
    return lint(project, config.resolve(project, current, args.selectors, args.all), all_=args.all)


def cmd_targets(args) -> int:
    project, current = config.find(Path.cwd())
    print(f"project {project.name}  ({project.root})")
    rows = [("target", "toplevel", "rtl", "test files", "seeds")]
    for t in project.targets.values():
        n = len(config.filelist_sources(t.filelist))
        rows.append((("* " if current and t.name == current.name else "  ") + t.name, t.toplevel,
                     f"{n} file{'s' if n != 1 else ''}" if n else "(none yet)",
                     ", ".join(t.modules) or "(none yet)", str(project.seeds_for(t))))
    rows[0] = ("  " + rows[0][0], *rows[0][1:])
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        print("  " + "  ".join(c.ljust(w) for c, w in zip(r[:4], widths)) + "  " + r[4])
    return 0


def cmd_tests(args) -> int:
    from .tests_cmd import tests

    project, current = config.find(Path.cwd())
    return tests(project, config.resolve(project, current, args.selectors, args.all), suite=args.suite, all_=args.all)


def cmd_report(args) -> int:
    from .report import build_site

    project, _ = config.find(Path.cwd())
    print(build_site(project.results_dir, rebuild_all=args.rebuild_all))
    return 0


INTRO = """opendv: plug-and-play design verification. Verilator + cocotb, a parallel multi-seed
regression runner, merged functional and code coverage, and a static HTML dashboard.

Run it from anywhere inside a project: a directory tree of opendv.yaml files, one per
target. A bare TEST name means a test of the target you are standing in."""

COMMANDS = {
    "run": "build and run ONE test with one seed, for debugging (waves on)",
    "regress": "a regression: many tests and seeds, merged coverage, the dashboard",
    "lint": "Verilator's static checks on targets' RTL (no tests needed)",
    "targets": "list the project's targets, their toplevels and test files",
    "tests": "list the tests run and regress take, with each one's settings",
    "report": "regenerate the dashboard",
    "help": "show help for a command",
}


def _table(title: str, rows) -> str:
    """Two columns of (left, right) under a title, the right column aligned after the widest left."""
    width = max(len(left) for left, _ in rows)
    return title + ":\n" + "\n".join(f"  {left.ljust(width)}  {right}" for left, right in rows)


MAIN_EXAMPLES = _table("examples", [
    ("opendv targets", "list the project's targets"),
    ("opendv run fabric:test_irq_routing", "debug one test: random seed, waves on"),
    ("opendv regress --all --seeds 4", "the whole project, 4 random seeds per test"),
    ("opendv lint --all", "lint every target's RTL"),
    ("opendv tests fp16_mul", "the tests of a target, with their seeds, timeout and plusargs"),
    ("opendv report", "rebuild the dashboard (regress/index.html)"),
    ("opendv help run", "help for one command (same as: opendv run --help)"),
])

RUN_HELP = """Run ONE test with ONE seed, with waves on (--no-waves to skip the dump; the `waves`
setting in opendv.yaml is for regress and doesn't apply here). The run's results are in
<project>/sim/<target>/<test>/build_<tag>/: sim.log, results.xml, dump.fst and coverage.yml.
Nothing is added to the regression history or the dashboard.

The compiled model is cached in <project>/sim/_build/ and shared with `regress`: the target is
compiled again only when a file the compile read (file lists, sources, includes) or a setting
(build args, parameters, waves, the Verilator version) changed. --rebuild forces a compile."""

RUN_EXAMPLES = _table("examples", [
    ("opendv run fabric:test_irq_routing", "random seed, printed at the end"),
    ("opendv run test_irq_routing", "the same, from inside the fabric directory"),
    ("opendv run fabric:test_irq_routing --seed 17", "replay a seed (a failure report prints the command)"),
    ("opendv run fabric:test_irq_routing --tag 2", "keep build_1's results, run again in build_2"),
])

REGRESS_HELP = """Build the selected targets, run every selected test once per seed in parallel, merge the
coverage and write the dashboard (<project>/regress/<timestamp>/). Name targets, TARGET:TEST
(globs ok) or --all; inside a target directory with no selector, runs that target. A target
whose sources and settings haven't changed reuses its cached build (shared with `run`)."""

REGRESS_EXAMPLES = _table("examples", [
    ("opendv regress --all --seeds 4", "the whole project, 4 random seeds per test"),
    ("opendv regress router regfile", "two targets, the seeds from the config"),
    ("opendv regress 'fabric:test_irq*' --seeds 20", "some tests, 20 seeds each"),
    ("opendv regress --all --master-seed 123", "replay a regression exactly"),
    ("opendv regress top --seed-list 17 99", "fixed seeds"),
    ("opendv regress --all --suite sanity --seed-list 1", "each target's dv.suites sanity set, one fixed seed (CI)"),
    ("opendv regress --all --code-cov --waves", "with code coverage and waveforms"),
])


LINT_HELP = """Run verilator --lint-only -Wall on each target's file list and toplevel, with its
parameters and sim.build_args. Works before a target has tests; writes nothing. Exits 1 if any
target has a warning or an error. Waive an accepted warning in the RTL
(/* verilator lint_off RULE */ with a comment saying why) or in a .vlt file in the file list."""

LINT_EXAMPLES = _table("examples", [
    ("opendv lint --all", "every target"),
    ("opendv lint router regfile", "two targets"),
    ("opendv lint", "the target you are standing in"),
])


def build_parser() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    """The parser, and the parser of each command (for `opendv help COMMAND`)."""
    raw = argparse.RawDescriptionHelpFormatter
    # The command list is written out from COMMANDS (argparse would print an extra metavar line above it),
    # so the sub-parser action itself is hidden from the generated help.
    ap = argparse.ArgumentParser(prog="opendv", usage="%(prog)s [-h] COMMAND ...", description=INTRO + "\n\n" + _table("commands", list(COMMANDS.items())),
                                 epilog=MAIN_EXAMPLES, formatter_class=raw)
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND", help=argparse.SUPPRESS, prog="opendv")

    u = sub.add_parser("run", description=RUN_HELP, epilog=RUN_EXAMPLES, formatter_class=raw)
    u.add_argument("test", metavar="TEST", help="target:test, or a test of the current target")
    u.add_argument("--seed", type=int, help="the seed to run (default: a random one, printed)")
    u.add_argument("--tag", default="1", help="build_<tag> results folder under sim/<target>/<test>/ (default 1: "
                   "rerunning overwrites it; another tag keeps the old results)")
    u.add_argument("--rebuild", action="store_true", help="compile even if the cached build is up to date")
    u.add_argument("--waves", action=argparse.BooleanOptionalAction, default=True, help="write an FST waveform (default: on, whatever opendv.yaml's `waves` says)")
    u.set_defaults(fn=cmd_run)

    r = sub.add_parser("regress", description=REGRESS_HELP, epilog=REGRESS_EXAMPLES, formatter_class=raw)
    r.add_argument("selectors", nargs="*", metavar="SELECTOR", help="target, target:test (glob ok), or a test of the current target")
    r.add_argument("--all", action="store_true", help="every target in the project")
    _seeds_option(r)
    r.add_argument("--master-seed", type=int, help="replay a regression: the seeds are derived from this")
    r.add_argument("--suite", metavar="NAME", help="run each target's dv.suites entry NAME (e.g. sanity); with --all, "
                   "targets without one are skipped with a note")
    r.add_argument("--jobs", type=int, help="parallel simulator runs (default: CPU count)")
    r.add_argument("--code-cov", action="store_true", help="collect Verilator line+toggle coverage")
    r.add_argument("--waves", action=argparse.BooleanOptionalAction, default=None,
                   help="write FST waveforms (default: the `waves` setting in opendv.yaml, which is off)")
    r.add_argument("--cov-from-failed", action="store_true", help="also merge coverage from runs with failing tests")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--rebuild", action="store_true", help="compile even if the cached builds are up to date")
    g.add_argument("--skip-build", action="store_true",
                   help="never compile: use the cached builds, and fail if one is missing or out of date")
    r.add_argument("--out", type=Path, help="write this regression here instead of <results_dir>/<timestamp>")
    r.set_defaults(fn=cmd_regress)

    li = sub.add_parser("lint", description=LINT_HELP, epilog=LINT_EXAMPLES, formatter_class=raw)
    li.add_argument("selectors", nargs="*", metavar="TARGET", help="targets to lint (default: the current target)")
    li.add_argument("--all", action="store_true", help="every target in the project")
    li.set_defaults(fn=cmd_lint)

    t = sub.add_parser("targets", description="List the project's targets, their toplevels, test files and seeds. A * "
                                              "marks the target you are standing in. `opendv tests` lists the tests.")
    t.set_defaults(fn=cmd_targets)

    te = sub.add_parser("tests", description="List the tests that `run` and `regress` take: each test function, or "
                        "the dv.tests entries it runs as, with its seeds, timeout, own plusargs and skip. Builds the "
                        "target if needed (cocotb finds tests inside a simulator).")
    te.add_argument("selectors", nargs="*", metavar="SELECTOR", help="target or target:test (glob ok); default: the "
                    "current target")
    te.add_argument("--all", action="store_true", help="every target in the project")
    te.add_argument("--suite", metavar="NAME", help="only the tests in each target's dv.suites entry NAME")
    te.set_defaults(fn=cmd_tests)

    p = sub.add_parser("report", description="Regenerate the dashboard over all regressions under results_dir. Only "
                                             "missing pages are rebuilt unless --rebuild-all.")
    p.add_argument("--rebuild-all", action="store_true", help="every regression, not only missing pages")
    p.set_defaults(fn=cmd_report)

    h = sub.add_parser("help", description="Show help for a command (same as COMMAND --help).")
    h.add_argument("topic", nargs="?", choices=list(COMMANDS), metavar="COMMAND", help=", ".join(COMMANDS))

    return ap, dict(sub.choices)


def main(argv=None) -> int:
    ap, commands = build_parser()
    args = ap.parse_args(argv)
    if args.cmd in (None, "help"):
        (commands[args.topic] if getattr(args, "topic", None) else ap).print_help()
        return 0
    try:
        return args.fn(args)
    except config.ConfigError as e:
        print(f"opendv: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
