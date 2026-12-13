"""dv.tests entries with their own settings (plusargs, seeds, timeout, waves, skip), and run timeouts."""

import json
import shutil

import pytest

from opendv import cli, config

needs_verilator = pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")


def project(root, tests_yaml, target_extra="", project_extra="", files=("test_blk",)):
    (root / "opendv.yaml").write_text("version: 1\nproject: demo\ntargets: [blk]\n" + project_extra)
    d = root / "blk"
    (d / "rtl").mkdir(parents=True, exist_ok=True)
    (d / "dv" / "tests").mkdir(parents=True, exist_ok=True)
    (d / "rtl" / "blk.f").write_text("blk.sv\n")
    for f in files:
        (d / "dv" / "tests" / f"{f}.py").write_text("")
    (d / "opendv.yaml").write_text(f"version: 1\ntoplevel: blk\nrtl: {{filelist: rtl/blk.f}}\n"
                                   f"dv:\n  tests:\n{tests_yaml}{target_extra}")
    return config.load_project(root)


def test_entries_parse_with_their_settings(tmp_path):
    p = project(tmp_path, "    - test_*\n"
                          "    - test_mode: {name: mode_a, plusargs: [+MODE=a, +LEN=16], seeds: 3}\n"
                          "    - test_mode: {name: mode_b, plusargs: [+MODE=b], seeds: [5, 6], timeout: 30m}\n"
                          "    - test_long: {waves: true, skip: true, timeout: none}\n",
                files=("test_blk", "test_long"))
    t = p.targets["blk"]
    assert t.modules == ["test_blk", "test_long"]  # the glob, then test_long's own module (already there)
    a, b, long_ = t.entries
    assert (a.func, a.name, a.plusargs, a.seeds) == ("test_mode", "mode_a", ["+MODE=a", "+LEN=16"], 3)
    assert (b.name, b.seeds, b.timeout_s) == ("mode_b", [5, 6], 1800.0)
    assert (long_.name, long_.skip, long_.waves, long_.timeout_s) == ("test_long", True, True, 0.0)


def test_an_entry_loads_the_module_of_its_name(tmp_path):
    p = project(tmp_path, "    - test_only: {seeds: 2}\n", files=("test_only",))
    assert p.targets["blk"].modules == ["test_only"]


@pytest.mark.parametrize("tests, msg", [
    ("    - test_a: {plusargs: [+X]}\n    - test_a: {plusargs: [+Y]}\n", "give each entry its own `name:`"),
    ("    - test_a: {name: x}\n    - test_a: {}\n", "give each entry its own `name:`"),
    ("    - test_a: {name: x}\n    - test_b: {name: x}\n", "two entries are named 'x'"),
    ("    - test_a: {name: test_b}\n    - test_b: {}\n", "also a test function's name"),
    ("    - test_a: {plusarg: [+X]}\n", "did you mean 'plusargs'"),
    ("    - test_a: {timeout: soon}\n", "duration"),
    ("    - test_a: {timeout: 0}\n", "duration"),
    ("    - test_a: {seeds: [0, 1]}\n", "seed 0"),
    ("    - test_a: {name: 'a b'}\n", "letters, digits"),
    ("    - 'test_*': {seeds: 2}\n", "no globs"),
    ("    - {test_a: {}, test_b: {}}\n", "an entry is a module name"),
])
def test_bad_entries_are_errors(tmp_path, tests, msg):
    with pytest.raises(config.ConfigError, match=msg):
        project(tmp_path, tests)


@pytest.mark.parametrize("v, secs", [(90, 90.0), ("90s", 90.0), ("30m", 1800.0), ("2h", 7200.0), ("1.5h", 5400.0),
                                     ("none", 0.0)])
def test_durations(v, secs):
    assert config._duration(v, "x") == secs


def test_settings_stack_and_override(tmp_path):
    p = project(tmp_path, "    - test_blk\n    - test_mode: {name: m, plusargs: [+T], seeds: 2, timeout: 10s}\n",
                target_extra="sim: {plusargs: [+G]}\nseeds: 4\ntimeout: 5m\n",
                project_extra="defaults: {sim: {plusargs: [+P]}, seeds: 6}\n")
    t = p.targets["blk"]
    m = t.entries[0]
    plain = config.TestEntry("test_blk", "test_blk")
    assert p.plusargs_for(t, m) == ["+P", "+G", "+T"]  # project, target, test
    assert p.plusargs_for(t, plain) == ["+P", "+G"]
    assert (p.seeds_for(t, m), p.seeds_for(t, plain)) == (2, 4)
    assert (p.timeout_for(t, m), p.timeout_for(t, plain)) == (10.0, 300.0)


def test_timeout_default_and_none(tmp_path):
    p = project(tmp_path, "    - test_blk\n    - test_x: {timeout: none}\n")
    t = p.targets["blk"]
    assert p.timeout_for(t) == config.BUILTIN_TIMEOUT_S
    assert p.timeout_for(t, t.entries[0]) is None  # none = no limit
    p2 = project(tmp_path, "    - test_blk\n", project_extra="defaults: {timeout: none}\n")
    assert p2.timeout_for(p2.targets["blk"]) is None


def test_build_has_waves_if_any_test_dumps(tmp_path):
    p = project(tmp_path, "    - test_blk\n    - test_x: {waves: true}\n")
    t = p.targets["blk"]
    assert not p.waves_for(t) and p.build_waves(t)


def test_units_follow_the_functions_and_replace_them(tmp_path):
    p = project(tmp_path, "    - test_blk\n    - test_mode: {name: a}\n    - test_mode: {name: b}\n"
                          "    - test_long: {skip: true}\n")
    t = p.targets["blk"]
    us = config.units(t, ["test_first", "test_mode", "test_long"])
    assert [(u.name, u.func) for u in us] == [("test_first", "test_first"), ("a", "test_mode"), ("b", "test_mode"),
                                              ("test_long", "test_long")]
    with pytest.raises(config.ConfigError, match="no test function has that name"):
        config.units(t, ["test_first", "test_long"])  # test_mode was renamed in the tests
    p2 = project(tmp_path, "    - test_blk\n    - test_mode: {name: test_first}\n")
    with pytest.raises(config.ConfigError, match="used twice"):
        config.units(p2.targets["blk"], ["test_first", "test_mode"])


def test_selection_by_name_function_and_skip(tmp_path):
    p = project(tmp_path, "    - test_blk\n    - test_mode: {name: a}\n    - test_mode: {name: b}\n"
                          "    - test_long: {skip: true}\n")
    us = {u.name: u for u in config.units(p.targets["blk"], ["test_mode", "test_long", "test_z"])}
    pick = lambda pats: [n for n, u in us.items() if config.selected(u, pats)]  # noqa: E731
    assert pick([]) == ["a", "b", "test_z"]  # the whole target: skip: true left out
    assert pick(["test_mode"]) == ["a", "b"]  # the function: every entry of it
    assert pick(["a"]) == ["a"]
    assert pick(["test_*"]) == ["a", "b", "test_z"]  # a glob doesn't pull in a skipped test
    assert pick(["test_long"]) == ["test_long"]  # naming it does


def test_run_finds_an_entry_by_name(tmp_path):
    p = project(tmp_path, "    - test_blk\n    - test_mode: {name: a}\n    - test_mode: {name: b}\n")
    t = p.targets["blk"]
    assert config.entry_for(t, "b").func == "test_mode"
    assert config.entry_for(t, "test_other") == config.TestEntry("test_other", "test_other")
    with pytest.raises(config.ConfigError, match="runs as a, b"):
        config.entry_for(t, "test_mode")


# -- end to end: a real simulator --------------------------------------------------------

TESTS_PY = '''
import time
import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def test_mode(dut):
    await Timer(1, "ns")
    mode = cocotb.plusargs.get("MODE", "none")
    open(f"mode_{mode}.txt", "w").write(mode)  # the run's own folder is the working directory


@cocotb.test()
async def test_hang(dut):
    time.sleep(120)  # a hung test: only the timeout stops it
'''


@needs_verilator
def test_entries_and_timeout_end_to_end(tmp_path, monkeypatch, capsys):
    project(tmp_path, "    - test_blk\n"
                      "    - test_mode: {name: mode_a, plusargs: [+MODE=a], seeds: 1}\n"
                      "    - test_mode: {name: mode_b, plusargs: [+MODE=b], seeds: [5, 6]}\n"
                      "    - test_hang: {timeout: 3s, seeds: 1}\n")
    (tmp_path / "blk" / "rtl" / "blk.sv").write_text("module blk(input logic clk, output logic [7:0] y);\n"
                                                    "  assign y = 8'd5;\nendmodule\n")
    (tmp_path / "blk" / "dv" / "tests" / "test_blk.py").write_text(TESTS_PY)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)  # else cocotb's runner checks results itself, for pytest

    assert cli.main(["regress", "--all", "--out", str(tmp_path / "reg")]) == 1  # test_hang times out
    out = capsys.readouterr().out
    s = json.loads((tmp_path / "reg" / "blk" / "summary.json").read_text())
    assert s["tests"] == ["mode_a", "mode_b", "test_hang"]
    assert s["seeds"]["mode_b"] == [5, 6] and len(s["seeds"]["mode_a"]) == 1
    runs = {(r["test"], r["seed"]): r for r in s["runs"]}
    for (name, seed), r in runs.items():
        if name.startswith("mode_"):
            assert r["status"] == "pass"
            assert (tmp_path / "reg" / "blk" / name / f"seed_{seed}" / f"mode_{name[-1]}.txt").exists()
    hang = next(r for (n, _), r in runs.items() if n == "test_hang")
    assert hang["status"] == "error" and hang["message"].startswith("timed out after 3s")
    assert hang["wall_s"] < 60
    assert "repro: opendv run blk:mode_b --seed 5" not in out  # passes print no repro
    assert "repro: opendv run blk:test_hang --seed" in out
    page = (tmp_path / "reg" / "blk" / "index.html").read_text()
    assert f"opendv regress blk --master-seed {s['master_seed']}<" in page  # no --seeds: each test's own come back

    # the function name selects all of its entries
    assert cli.main(["regress", "blk:test_mode", "--out", str(tmp_path / "reg2")]) == 0
    assert json.loads((tmp_path / "reg2" / "blk" / "summary.json").read_text())["tests"] == ["mode_a", "mode_b"]

    # a repro runs the entry with its settings
    assert cli.main(["run", "blk:mode_b", "--seed", "5", "--no-waves"]) == 0
    assert (tmp_path / "sim" / "blk" / "mode_b" / "build_1" / "mode_b.txt").exists()
    capsys.readouterr()
    assert cli.main(["run", "blk:test_mode", "--seed", "5"]) == 2
    assert "runs as mode_a, mode_b" in capsys.readouterr().err

    # `opendv tests`: the names run and regress take
    assert cli.main(["tests", "blk"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "blk  (3 tests)"
    assert lines[1].split() == ["test", "function", "seeds", "timeout", "own", "plusargs"]
    assert lines[2].split() == ["mode_a", "test_mode", "1", "1h", "+MODE=a"]
    assert lines[3].split() == ["mode_b", "test_mode", "[5,", "6]", "1h", "+MODE=b"]
    assert lines[4].split() == ["test_hang", "1", "3s"]


def test_tests_table_marks_skipped_tests(tmp_path):
    from opendv import tests_cmd

    p = project(tmp_path, "    - test_blk\n    - test_long: {skip: true, timeout: none}\n")
    t = p.targets["blk"]
    out = tests_cmd.table(p, t, config.units(t, ["test_blk", "test_long"])).splitlines()
    assert out[2].split() == ["test_blk", "8", "1h"]
    assert out[3].split() == ["test_long", "8", "none", "skip:", "run", "it", "by", "name"]


# -- dv.suites: named test sets, such as the short `sanity` set CI runs -------------------

def test_suites_parse(tmp_path):
    p = project(tmp_path, "    - test_blk\n  suites:\n    sanity: [test_blk, 'mode_*']\n    nightly: [test_*]\n")
    assert p.targets["blk"].suites == {"sanity": ["test_blk", "mode_*"], "nightly": ["test_*"]}


@pytest.mark.parametrize("suites, msg", [
    ("  suites: [sanity]\n", "mapping of suite names"),
    ("  suites:\n    sanity: []\n", "at least one test"),
    ("  suites:\n    sanity: test_blk\n", "list of strings"),
    ("  suites:\n    'a b': [test_blk]\n", "letters, digits"),
])
def test_bad_suites_are_errors(tmp_path, suites, msg):
    with pytest.raises(config.ConfigError, match=msg):
        project(tmp_path, "    - test_blk\n" + suites)


def test_by_suite_keeps_targets_with_it(tmp_path):
    p = project(tmp_path, "    - test_blk\n  suites:\n    sanity: [test_blk]\n")
    t = p.targets["blk"]
    other = config.Target(**{**t.__dict__, "name": "other", "suites": {}})
    sel = [config.Selection(t, []), config.Selection(other, [])]
    got, missing = config.by_suite(sel, "sanity", all_=True)
    assert [(s.target.name, s.tests, s.suite) for s in got] == [("blk", ["test_blk"], "sanity")]
    assert missing == ["other"]
    with pytest.raises(config.ConfigError, match="no suite 'sanity' in other"):
        config.by_suite(sel, "sanity", all_=False)  # a target named on the command line must have it
    with pytest.raises(config.ConfigError, match="picks the tests itself"):
        config.by_suite([config.Selection(t, ["test_blk"])], "sanity", all_=False)


def test_tests_table_shows_suites(tmp_path):
    from opendv import tests_cmd

    p = project(tmp_path, "    - test_blk\n    - test_long: {skip: true}\n"
                          "  suites:\n    sanity: [test_blk, test_long]\n    nightly: [test_*]\n")
    t = p.targets["blk"]
    out = tests_cmd.table(p, t, config.units(t, ["test_blk", "test_long"])).splitlines()
    assert out[1].split() == ["test", "function", "seeds", "timeout", "suites", "own", "plusargs"]
    assert out[2].split() == ["test_blk", "8", "1h", "sanity,nightly"]
    assert out[3].split()[:4] == ["test_long", "8", "1h", "sanity"]  # a glob doesn't pull in a skipped test


@needs_verilator
def test_suite_end_to_end(tmp_path, monkeypatch, capsys):
    project(tmp_path, "    - test_blk\n"
                      "    - test_mode: {name: mode_a, plusargs: [+MODE=a], seeds: 4}\n"
                      "    - test_mode: {name: mode_b, plusargs: [+MODE=b]}\n"
                      "    - test_hang: {timeout: 3s, skip: true}\n"
                      "  suites:\n    sanity: [mode_a]\n    stale: [mode_a, test_gone]\n")
    (tmp_path / "blk" / "rtl" / "blk.sv").write_text("module blk(input logic clk, output logic [7:0] y);\n"
                                                    "  assign y = 8'd5;\nendmodule\n")
    (tmp_path / "blk" / "dv" / "tests" / "test_blk.py").write_text(TESTS_PY)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    assert cli.main(["regress", "--all", "--suite", "sanity", "--seed-list", "3", "--out", str(tmp_path / "r")]) == 0
    s = json.loads((tmp_path / "r" / "blk" / "summary.json").read_text())
    assert s["tests"] == ["mode_a"] and s["seeds"]["mode_a"] == [3] and s["suite"] == "sanity"
    assert "opendv regress blk --suite sanity --seed-list 3" in (tmp_path / "r" / "blk" / "index.html").read_text()

    capsys.readouterr()
    assert cli.main(["regress", "blk", "--suite", "stale", "--out", str(tmp_path / "r2")]) == 2
    assert "suite 'stale' lists test_gone, which match(es) no test" in capsys.readouterr().err
    assert not (tmp_path / "r2").exists()

    assert cli.main(["regress", "--all", "--suite", "nightly"]) == 0  # no target has it yet: a note
    assert "nothing to run: no target has a 'nightly' suite yet" in capsys.readouterr().out
    assert cli.main(["regress", "blk", "--suite", "nightly"]) == 2  # named: it must have the suite
    assert "no suite 'nightly' in blk" in capsys.readouterr().err

    assert cli.main(["tests", "--all", "--suite", "sanity"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "blk  (1 test)"
