"""opendv.yaml loading, validation, discovery and target selection.

Two file kinds, both named opendv.yaml:

  project   lists the targets and holds defaults (has a `targets:` key)
  target    one verification target: a toplevel, its file list and its tests
            (has a `toplevel:` key)

A target keeps its verification code under dv/: dv/tests holds the cocotb test modules
(named in `dv.tests`, globs like `test_*` allowed) and dv/env the environment they import; both go on the simulator's
Python path, followed by `dv.pythonpath` (reuse from other targets).

An entry of `dv.tests` is a module name or glob (`test_*`), or a test function with its own
settings (`- test_x: {seeds: 20, plusargs: [...], timeout: 30m, waves: false, skip: true}`).
A function may be listed several times, each entry with its own `name`; it then runs only as
those entries (see TestEntry).

A target needs only a toplevel and a file list. Until it has tests (no `dv`, or
`dv.tests` globs that match no file yet) it can be linted but not run.

All paths inside a file are relative to that file. A directory with only a
target file works as a one-target project.
"""

import difflib
import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

FILENAME = "opendv.yaml"
VERSION = 1
BUILTIN_SEEDS = 8
BUILTIN_TIMEOUT_S = 3600.0  # a run's wall-clock limit unless `timeout:` says otherwise

PROJECT_KEYS = {"version", "project", "targets", "defaults", "results_dir"}
DEFAULT_KEYS = {"seeds", "code_cov", "waves", "sim", "timeout"}
SIM_KEYS = {"tool", "build_args", "plusargs"}
TARGET_KEYS = {"version", "name", "toplevel", "rtl", "dv", "coverage", "seeds", "waves", "sim", "timeout"}
TEST_KEYS = {"name", "seeds", "plusargs", "timeout", "waves", "skip"}
RTL_KEYS = {"filelist", "parameters"}
DV_KEYS = {"dir", "tests", "pythonpath", "suites"}
COVERAGE_KEYS = {"functional"}


class ConfigError(Exception):
    """A problem with a config file or with how the command line names targets."""


@dataclass
class Defaults:
    seeds: int | list[int] = BUILTIN_SEEDS
    code_cov: bool = False
    waves: bool = False
    build_args: list[str] = field(default_factory=list)
    plusargs: list[str] = field(default_factory=list)
    timeout_s: float | None = None  # None = unset; 0 = no limit


@dataclass
class TestEntry:
    """One way to run a test function: its settings, under its own name. A function not listed
    with settings runs as a plain entry: name = func, nothing set (the target's settings apply)."""
    func: str
    name: str
    seeds: int | list[int] | None = None
    plusargs: list[str] = field(default_factory=list)
    timeout_s: float | None = None  # None = unset; 0 = no limit
    waves: bool | None = None
    skip: bool = False


@dataclass
class Target:
    name: str
    dir: Path
    toplevel: str
    filelist: Path
    parameters: dict
    modules: list[str]
    dv_dir: Path
    pythonpath: list[Path]
    functional_cov: str | None
    seeds: int | list[int] | None
    waves: bool | None  # None = the project default
    build_args: list[str]
    plusargs: list[str] = field(default_factory=list)
    entries: list[TestEntry] = field(default_factory=list)  # tests listed with settings, in file order
    timeout_s: float | None = None
    suites: dict[str, list[str]] = field(default_factory=dict)  # name -> test names or globs (dv.suites)

    @property
    def sys_path(self) -> list[Path]:
        """What the simulator's Python needs on its path to import the tests."""
        env = self.dv_dir / "env"
        return [self.dv_dir / "tests", *([env] if env.is_dir() else []), *self.pythonpath]


@dataclass
class Project:
    name: str
    root: Path
    targets: dict[str, Target]  # in display order
    defaults: Defaults
    results_dir: Path

    @property
    def sim_dir(self) -> Path:
        """Where `opendv run` (single test, for debugging) puts its builds and results, next to results_dir."""
        return self.root / "sim"

    def seeds_for(self, t: Target, e: TestEntry | None = None) -> int | list[int]:
        """A test's own seeds, else the target's, else the project's."""
        if e is not None and e.seeds is not None:
            return e.seeds
        return t.seeds if t.seeds is not None else self.defaults.seeds

    def waves_for(self, t: Target, e: TestEntry | None = None) -> bool:
        if e is not None and e.waves is not None:
            return e.waves
        return t.waves if t.waves is not None else self.defaults.waves

    def build_waves(self, t: Target) -> bool:
        """Whether the target's build needs waveform support: some test of it may dump."""
        return self.waves_for(t) or any(e.waves for e in t.entries)

    def build_args_for(self, t: Target) -> list[str]:
        return [*self.defaults.build_args, *t.build_args]

    def plusargs_for(self, t: Target, e: TestEntry | None = None) -> list[str]:
        """Run-time simulator arguments: the project's, then the target's, then the test's."""
        return [*self.defaults.plusargs, *t.plusargs, *(e.plusargs if e else [])]

    def timeout_for(self, t: Target, e: TestEntry | None = None) -> float | None:
        """A run's wall-clock limit in seconds, or None for no limit."""
        for v in (e.timeout_s if e else None, t.timeout_s, self.defaults.timeout_s, BUILTIN_TIMEOUT_S):
            if v is not None:
                return v or None
        return None


# -- loading -----------------------------------------------------------------

def _read(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: not valid YAML: {e}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    return data


def _keys(d, allowed: set[str], where: str):
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: expected a mapping")
    for k in d:
        if k not in allowed:
            hint = difflib.get_close_matches(str(k), allowed, n=1)
            raise ConfigError(f"{where}: unknown key '{k}'" + (f" (did you mean '{hint[0]}'?)" if hint else "")
                              + f"; allowed: {', '.join(sorted(allowed))}")


def _version(d: dict, path: Path):
    v = d.get("version", VERSION)
    if v != VERSION:
        raise ConfigError(f"{path}: version {v} is not supported (this opendv reads version {VERSION})")


def _seeds(v, where: str):
    if isinstance(v, bool) or not (isinstance(v, int) or (isinstance(v, list) and v
                                                         and all(isinstance(s, int) and not isinstance(s, bool) for s in v))):
        raise ConfigError(f"{where}: seeds must be a count (e.g. 8) or a non-empty list of integers")
    if isinstance(v, int) and v < 1:
        raise ConfigError(f"{where}: seed count must be at least 1")
    if isinstance(v, list) and min(v) < 1:
        raise ConfigError(f"{where}: {ZERO_SEED}")
    return v


# Verilator reads +verilator+seed+0 as "pick a random seed", so a seed below 1 can't be replayed.
ZERO_SEED = "seeds must be at least 1 (Verilator treats seed 0 as 'pick one at random', so the run couldn't be replayed)"


def _bool(v, where: str) -> bool:
    if not isinstance(v, bool):
        raise ConfigError(f"{where}: expected true or false")
    return v


def _str_list(v, where: str) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise ConfigError(f"{where}: expected a list of strings")
    return v


_DURATION = re.compile(r"^(\d+(?:\.\d+)?)\s*(s|m|h)$")


def _duration(v, where: str) -> float:
    """A wall-clock limit: seconds (a number), '90s', '30m', '2h', or 'none' (no limit, stored as 0)."""
    if isinstance(v, str) and v.strip().lower() == "none":
        return 0.0
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
        return float(v)
    m = _DURATION.match(v.strip()) if isinstance(v, str) else None
    if m and float(m.group(1)) > 0:
        return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)]
    raise ConfigError(f"{where}: expected a duration such as 90s, 30m or 2h (or none for no limit)")


def fmt_duration(secs: float) -> str:
    for unit, n in (("h", 3600), ("m", 60)):
        if secs >= n and secs % n == 0:
            return f"{secs / n:g}{unit}"
    return f"{secs:g}s"


_NAME = re.compile(r"^[A-Za-z_][\w-]*$")


def _tests(items, tests_dir: Path, where: str) -> tuple[list[str], list[TestEntry]]:
    """dv.tests: module names or globs (`test_*`, expanded to the matching files of dv/tests,
    sorted), and test functions with settings. A function entry also loads the module of the
    same name if there is one (one test function per module, named like it, is the usual layout);
    otherwise its module must come in through another entry."""
    if not isinstance(items, list):
        raise ConfigError(f"{where}: expected a list")
    modules: list[str] = []
    entries: list[TestEntry] = []
    for item in items:
        if isinstance(item, str):
            names = sorted(f.stem for f in tests_dir.glob(item + ".py")) if any(c in item for c in "*?[") else [item]
            modules += [n for n in names if n not in modules]  # a glob matching nothing yet is fine: no tests
            continue
        if not (isinstance(item, dict) and len(item) == 1):
            raise ConfigError(f"{where}: an entry is a module name or glob, or `- test_name: {{settings}}`")
        (func, opts), = item.items()
        w = f"{where}: {func}"
        if not isinstance(func, str) or not _NAME.match(func):
            raise ConfigError(f"{where}: '{func}': a test with settings is one test function's name (no globs)")
        opts = opts or {}
        _keys(opts, TEST_KEYS, w)
        name = opts.get("name", func)
        if not isinstance(name, str) or not _NAME.match(name):
            raise ConfigError(f"{w}: name '{name}': use letters, digits, '_' or '-'")
        entries.append(TestEntry(
            func=func, name=name,
            seeds=_seeds(opts["seeds"], f"{w}: seeds") if "seeds" in opts else None,
            plusargs=_str_list(opts.get("plusargs", []), f"{w}: plusargs"),
            timeout_s=_duration(opts["timeout"], f"{w}: timeout") if "timeout" in opts else None,
            waves=_bool(opts["waves"], f"{w}: waves") if "waves" in opts else None,
            skip=_bool(opts.get("skip", False), f"{w}: skip"),
        ))
        if (tests_dir / f"{func}.py").is_file() and func not in modules:
            modules.append(func)
    by_func: dict[str, list[TestEntry]] = {}
    for e in entries:
        by_func.setdefault(e.func, []).append(e)
    for func, es in by_func.items():
        if len(es) > 1 and any(e.name == func for e in es):
            raise ConfigError(f"{where}: {func} is listed {len(es)} times; give each entry its own `name:`")
    seen: dict[str, TestEntry] = {}
    for e in entries:
        if e.name in seen:
            raise ConfigError(f"{where}: two entries are named '{e.name}'")
        if e.name in by_func and e.name != e.func:
            raise ConfigError(f"{where}: the name '{e.name}' of a {e.func} entry is also a test function's name")
        seen[e.name] = e
    return modules, entries


def _suites(d, where: str) -> dict[str, list[str]]:
    """dv.suites: named lists of tests (entry names, function names or globs), such as the short
    `sanity` set CI runs with `opendv regress --all --suite sanity`."""
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: expected a mapping of suite names to lists of tests")
    out = {}
    for name, tests in d.items():
        if not isinstance(name, str) or not _NAME.match(name):
            raise ConfigError(f"{where}: suite name '{name}': use letters, digits, '_' or '-'")
        tests = _str_list(tests, f"{where}: {name}")
        if not tests:
            raise ConfigError(f"{where}: {name}: list at least one test")
        out[name] = tests
    return out


def units(t: "Target", funcs: list[str]) -> list[TestEntry]:
    """What a regression of `t` can run, given its test functions (short names, in cocotb's order):
    each function's entries, or a plain entry for a function listed without settings."""
    missing = sorted({e.func for e in t.entries} - set(funcs))
    if missing:
        raise ConfigError(f"target '{t.name}': dv.tests lists {', '.join(missing)}, but no test function has that "
                          f"name (tests: {', '.join(funcs) or 'none'})")
    out: list[TestEntry] = []
    for f in funcs:
        mine = [e for e in t.entries if e.func == f]
        out += mine or [TestEntry(func=f, name=f)]
    clash = sorted({u.name for u in out if [v.name for v in out].count(u.name) > 1})
    if clash:
        raise ConfigError(f"target '{t.name}': test name(s) {', '.join(clash)} used twice "
                          "(an entry's `name:` and a test function)")
    return out


def entry_for(t: "Target", name: str) -> TestEntry:
    """The entry `opendv run target:<name>` runs: an entry by its name, else the function itself."""
    for e in t.entries:
        if e.name == name:
            return e
    named = [e.name for e in t.entries if e.func == name]
    if named:
        raise ConfigError(f"{t.name}:{name} runs as {', '.join(named)} (its entries in dv.tests); run one of them")
    return TestEntry(func=name, name=name)


def selected(u: TestEntry, patterns: list[str]) -> bool:
    """Is `u` in a regression of these `target:test` patterns (none = the whole target)? A pattern
    matches the entry's name or its function's. A `skip: true` entry runs only when named exactly."""
    if u.skip:
        return any(p in (u.name, u.func) for p in patterns)
    return not patterns or any(fnmatch.fnmatchcase(u.name, p) or fnmatch.fnmatchcase(u.func, p) for p in patterns)


def load_target(tdir: Path) -> Target:
    path = tdir / FILENAME
    d = _read(path)
    _keys(d, TARGET_KEYS, str(path))
    _version(d, path)
    if "toplevel" not in d:
        raise ConfigError(f"{path}: missing 'toplevel'")
    rtl = d.get("rtl") or {}
    _keys(rtl, RTL_KEYS, f"{path}: rtl")
    if "filelist" not in rtl:
        raise ConfigError(f"{path}: missing 'rtl.filelist'")
    filelist = (tdir / rtl["filelist"]).resolve()
    if not filelist.is_file():
        raise ConfigError(f"{path}: rtl.filelist '{rtl['filelist']}' not found ({filelist})")
    dv = d.get("dv") or {}
    _keys(dv, DV_KEYS, f"{path}: dv")
    cov = d.get("coverage") or {}
    _keys(cov, COVERAGE_KEYS, f"{path}: coverage")
    sim = d.get("sim") or {}
    _keys(sim, SIM_KEYS, f"{path}: sim")
    dv_dir = (tdir / dv.get("dir", "dv")).resolve()
    modules, entries = _tests(dv.get("tests", []), dv_dir / "tests", f"{path}: dv.tests")
    if modules and not (dv_dir / "tests").is_dir():
        raise ConfigError(f"{path}: no tests directory at {dv_dir / 'tests'} (dv.dir is '{dv.get('dir', 'dv')}')")
    suites = _suites(dv.get("suites") or {}, f"{path}: dv.suites")
    if suites and not modules:
        raise ConfigError(f"{path}: dv.suites needs dv.tests")
    pypath = [(tdir / p).resolve() for p in _str_list(dv.get("pythonpath", []), f"{path}: dv.pythonpath")]
    for p in pypath:
        if not p.is_dir():
            raise ConfigError(f"{path}: dv.pythonpath entry {p} does not exist")
    return Target(
        name=str(d.get("name", tdir.resolve().name)),
        dir=tdir.resolve(),
        toplevel=str(d["toplevel"]),
        filelist=filelist,
        parameters=dict(rtl.get("parameters") or {}),
        modules=modules,
        dv_dir=dv_dir,
        pythonpath=pypath,
        functional_cov=cov.get("functional"),
        seeds=_seeds(d["seeds"], f"{path}: seeds") if "seeds" in d else None,
        waves=_bool(d["waves"], f"{path}: waves") if "waves" in d else None,
        build_args=_str_list(sim.get("build_args", []), f"{path}: sim.build_args"),
        plusargs=_str_list(sim.get("plusargs", []), f"{path}: sim.plusargs"),
        entries=entries,
        timeout_s=_duration(d["timeout"], f"{path}: timeout") if "timeout" in d else None,
        suites=suites,
    )


def _defaults(d: dict, path: Path) -> Defaults:
    _keys(d, DEFAULT_KEYS, f"{path}: defaults")
    sim = d.get("sim") or {}
    _keys(sim, SIM_KEYS, f"{path}: defaults.sim")
    if sim.get("tool", "verilator") != "verilator":
        raise ConfigError(f"{path}: defaults.sim.tool: only 'verilator' is supported")
    return Defaults(
        seeds=_seeds(d["seeds"], f"{path}: defaults.seeds") if "seeds" in d else BUILTIN_SEEDS,
        code_cov=bool(d.get("code_cov", False)),
        waves=_bool(d.get("waves", False), f"{path}: defaults.waves"),
        build_args=_str_list(sim.get("build_args", []), f"{path}: defaults.sim.build_args"),
        plusargs=_str_list(sim.get("plusargs", []), f"{path}: defaults.sim.plusargs"),
        timeout_s=_duration(d["timeout"], f"{path}: defaults.timeout") if "timeout" in d else None,
    )


def load_project(root: Path) -> Project:
    path = root / FILENAME
    d = _read(path)
    _keys(d, PROJECT_KEYS, str(path))
    _version(d, path)
    entries = d.get("targets")
    if not isinstance(entries, list) or not entries:
        raise ConfigError(f"{path}: 'targets' must be a non-empty list of target directories")
    targets: dict[str, Target] = {}
    for e in entries:
        tdir = root / str(e)
        if not (tdir / FILENAME).is_file():
            raise ConfigError(f"{path}: target '{e}' has no {FILENAME} ({tdir})")
        t = load_target(tdir)
        if t.name in targets:
            raise ConfigError(f"{path}: two targets are named '{t.name}' ({targets[t.name].dir} and {t.dir})")
        targets[t.name] = t
    return Project(
        name=str(d.get("project", root.resolve().name)),
        root=root.resolve(),
        targets=targets,
        defaults=_defaults(d.get("defaults") or {}, path),
        results_dir=(root / d.get("results_dir", "regress")).resolve(),
    )


# -- file lists --------------------------------------------------------------

# Verilator options in a file list that take the next word as their argument.
_ARG_OPTS = {"-F", "-f", "-v", "-y", "-o", "--top-module", "--top", "-Mdir", "--Mdir"}


def filelist_sources(path: Path, _seen: set | None = None) -> list[Path]:
    """The source files a Verilator file list names, following -F (relative to
    the nested list) and -f (relative to the working directory, the project
    root here). Options and +incdir+/+define+ are skipped; // and # start a
    comment. An empty result means the target has no RTL yet."""
    _seen = _seen or set()
    path = path.resolve()
    if path in _seen or not path.is_file():
        return []
    _seen.add(path)
    words = []
    for line in path.read_text().splitlines():
        line = line.split("//", 1)[0]
        if line.lstrip().startswith("#"):
            continue
        words += line.split()
    out, i = [], 0
    while i < len(words):
        w = words[i]
        if w in ("-F", "-f") and i + 1 < len(words):
            base = path.parent if w == "-F" else Path.cwd()
            out += filelist_sources(base / words[i + 1], _seen)
            i += 2
        elif w in _ARG_OPTS:
            i += 2
        elif w.startswith(("-", "+")):
            i += 1
        else:
            out.append((path.parent / w).resolve())
            i += 1
    return out


# -- discovery ---------------------------------------------------------------

def _kind(path: Path) -> str:
    d = _read(path)
    return "project" if "targets" in d else ("target" if "toplevel" in d else "unknown")


def find(cwd: Path) -> tuple[Project, Target | None]:
    """The project that contains `cwd` and the target `cwd` is inside (if any).

    A directory holding only a target file is its own one-target project."""
    cwd = cwd.resolve()
    target_dir = project_dir = None
    for d in [cwd, *cwd.parents]:
        f = d / FILENAME
        if not f.is_file():
            continue
        kind = _kind(f)
        if kind == "target" and target_dir is None:
            target_dir = d
        elif kind == "project":
            project_dir = d
            break
    if project_dir is not None:
        project = load_project(project_dir)
        cur = next((t for t in project.targets.values() if target_dir and t.dir == target_dir), None)
        return project, cur
    if target_dir is not None:
        t = load_target(target_dir)
        return Project(t.name, target_dir, {t.name: t}, Defaults(), (target_dir / "regress").resolve()), t
    raise ConfigError(f"no {FILENAME} found in {cwd} or any parent directory")


# -- selection ---------------------------------------------------------------

@dataclass
class Selection:
    target: Target
    tests: list[str]  # empty = every test of the target
    suite: str | None = None  # the tests came from this dv.suites entry


def by_suite(selections: list[Selection], suite: str, all_: bool) -> tuple[list[Selection], list[str]]:
    """`--suite NAME`: each selected target runs the tests its dv.suites lists under NAME. Returns
    the selections and the targets left out because they have no such suite (an error for a target
    named on the command line; a note with --all, so CI can run before every module has one)."""
    if any(s.tests for s in selections):
        raise ConfigError("--suite picks the tests itself: name targets (or --all), not target:test")
    out, missing = [], []
    for s in selections:
        if suite in s.target.suites:
            out.append(Selection(s.target, s.target.suites[suite], suite))
        else:
            missing.append(s.target.name)
    if missing and not all_:
        raise ConfigError(f"no suite '{suite}' in {', '.join(missing)} (dv.suites in their opendv.yaml)")
    return out, missing


def resolve(project: Project, current: Target | None, args: list[str], all_: bool = False) -> list[Selection]:
    """Turn command-line words into (target, tests):

      target:test   exactly that test       target   the whole target
      test          a test of the current target (when run from inside one)
    With no words: the current target, or an error asking for targets / --all."""
    names = ", ".join(project.targets)
    if all_:
        if args:
            raise ConfigError("--all cannot be combined with target or test names")
        return [Selection(t, []) for t in project.targets.values()]
    if not args:
        if current:
            return [Selection(current, [])]
        raise ConfigError(f"say what to run: a target, target:test, or --all. Targets: {names}")
    whole: set[str] = set()
    tests: dict[str, list[str]] = {}
    for a in args:
        if ":" in a:
            tname, test = a.split(":", 1)
            if tname not in project.targets:
                raise ConfigError(_unknown_target(tname, project))
            if test:
                tests.setdefault(tname, []).append(test)
            else:
                whole.add(tname)
        elif a in project.targets:
            whole.add(a)
        elif current:
            tests.setdefault(current.name, []).append(a)
        else:
            raise ConfigError(_unknown_target(a, project) + " (run from inside a target directory to name a bare test)")
    return [Selection(t, [] if t.name in whole else tests[t.name])
            for t in project.targets.values() if t.name in whole or t.name in tests]


def _unknown_target(name: str, project: Project) -> str:
    hint = difflib.get_close_matches(name, project.targets, n=1)
    return (f"unknown target '{name}'" + (f" (did you mean '{hint[0]}'?)" if hint else "")
            + f". Targets: {', '.join(project.targets)}")
