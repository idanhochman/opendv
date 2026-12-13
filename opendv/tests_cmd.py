"""`opendv tests`: the names `run` and `regress` take, with each test's settings.

cocotb finds test functions only inside a simulator, so this builds the target (from the build
cache, usually without compiling) and runs cocotb's listing, as `regress` does."""

import fnmatch
import sys
import tempfile
from pathlib import Path

from . import buildcache, config
from .simulator import list_target


def tests(project: config.Project, selections: list[config.Selection], suite: str | None = None,
          all_: bool = False) -> int:
    rc = 0
    if suite:
        selections, missing = config.by_suite(selections, suite, all_)
        for name in missing:
            print(f"{name}: no '{suite}' suite")
    for s in selections:
        t = s.target
        if not t.modules:
            print(f"{t.name}: no tests yet")
            continue
        if not config.filelist_sources(t.filelist):
            print(f"{t.name}: no RTL yet (tests need a build to be listed)")
            continue
        b, err = buildcache.get(project, t, code_cov=False, waves=project.build_waves(t))
        if err:
            print(f"\nBUILD ERROR in {t.name}:\n{err}", file=sys.stderr)
            rc = 2
            continue
        with b, tempfile.TemporaryDirectory(prefix="opendv-list-") as tmp:
            listed = list_target({"target": t.name, "toplevel": t.toplevel, "modules": t.modules,
                                  "sys_path": [str(p) for p in t.sys_path], "build_dir": str(b.dir),
                                  "plusargs": project.plusargs_for(t), "list_dir": str(Path(tmp) / "list")})
        if listed["error"]:
            print(f"\nCANNOT LIST TESTS of {t.name}:\n{listed['error']}", file=sys.stderr)
            rc = 2
            continue
        units = config.units(t, [f.rsplit(".", 1)[1] for f in listed["names"]])
        if s.suite:  # what the suite runs
            units = [u for u in units if config.selected(u, s.tests)]
        elif s.tests:  # by name or function, skipped tests included
            units = [u for u in units if any(fnmatch.fnmatchcase(u.name, p) or fnmatch.fnmatchcase(u.func, p)
                                             for p in s.tests)]
        print(table(project, t, units))
    return rc


def table(project: config.Project, t: config.Target, units: list[config.TestEntry]) -> str:
    rows = [("test", "function", "seeds", "timeout", "suites", "own plusargs", "")]
    for u in units:
        lim = project.timeout_for(t, u)
        suites = ",".join(n for n, pats in t.suites.items() if config.selected(u, pats))
        rows.append((u.name, "" if u.func == u.name else u.func, str(project.seeds_for(t, u)),
                     config.fmt_duration(lim) if lim else "none", suites, " ".join(u.plusargs),
                     "skip: run it by name" if u.skip else ""))
    if not t.suites:  # no suites: no column for them
        rows = [r[:4] + r[5:] for r in rows]
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    lines = [f"{t.name}  ({len(units)} test{'s' if len(units) != 1 else ''})"]
    lines += ["  " + "  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows]
    return "\n".join(lines)

