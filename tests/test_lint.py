import pytest

from opendv import cli, config, lint, regress, run


def make_project(root, tests="dv: {tests: [test_blk]}\n"):
    (root / "opendv.yaml").write_text(
        "version: 1\nproject: demo\ntargets: [blk, new]\ndefaults: {sim: {build_args: [-DA]}}\n")
    for name, dv in (("blk", tests), ("new", "")):
        d = root / name
        (d / "rtl").mkdir(parents=True)
        (d / "dv" / "tests").mkdir(parents=True)
        (d / "rtl" / f"{name}.f").write_text(f"{name}.sv\n")
        (d / "opendv.yaml").write_text(
            f"toplevel: {name}_top\nrtl: {{filelist: rtl/{name}.f, parameters: {{W: 16}}}}\n"
            f"sim: {{build_args: [-DB]}}\n{dv}")
    return root


def test_lint_command_matches_the_build(tmp_path):
    p = config.load_project(make_project(tmp_path))
    t = p.targets["blk"]
    assert lint.lint_cmd(p, t) == ["verilator", "--lint-only", "-Wall", "--top-module", "blk_top", "-GW=16",
                                   "-F", str(t.filelist), "-DA", "-DB"]


@pytest.mark.parametrize("out, code, want", [
    ("", 0, (0, 0)),
    ("%Warning-WIDTH: a.sv:3:9: ...\n%Warning-UNUSED: a.sv:4:9: ...\n%Error: Exiting due to 2 warning(s)\n", 1, (2, 0)),
    ("%Error: a.sv:1:1: syntax error\n%Error: Exiting due to 1 error(s)\n", 1, (0, 1)),
    ("something else broke\n", 1, (0, 1)),
])
def test_lint_counts_warnings_and_errors(tmp_path, monkeypatch, out, code, want):
    p = config.load_project(make_project(tmp_path))

    class Done:
        stdout, stderr, returncode = "", out, code
    monkeypatch.setattr(lint.subprocess, "run", lambda *a, **kw: Done)
    assert lint.lint_target(p, p.targets["blk"])[:2] == want


def test_lint_exit_code_and_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(make_project(tmp_path))
    counts = {"blk": (0, 0, ""), "new": (1, 0, "%Warning-WIDTH: x")}
    monkeypatch.setattr(lint, "lint_target", lambda p, t: counts[t.name])
    assert cli.main(["lint", "--all"]) == 1
    out = capsys.readouterr().out
    assert "blk: clean" in out and "new: 1 warning(s)" in out
    counts["new"] = (0, 0, "")
    assert cli.main(["lint", "--all"]) == 0


def test_lint_takes_targets_not_tests(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(make_project(tmp_path))
    assert cli.main(["lint", "blk:test_x"]) == 2
    assert "name targets, not tests" in capsys.readouterr().err


def test_targets_lists_a_target_without_tests(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(make_project(tmp_path))
    assert cli.main(["targets"]) == 0
    assert "(none yet)" in capsys.readouterr().out


def test_run_on_a_target_without_tests_points_to_lint(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(make_project(tmp_path))
    monkeypatch.setattr(run, "run", lambda *a, **kw: pytest.fail("should not run"))
    assert cli.main(["run", "new:test_x"]) == 2
    assert "opendv lint new" in capsys.readouterr().err


def test_regress_skips_targets_without_tests(tmp_path, capsys):
    p = config.load_project(make_project(tmp_path))
    with pytest.raises(config.ConfigError, match="none of the selected"):
        regress.regress(p, config.resolve(p, None, ["new"]), regress.Options())
    with pytest.raises(config.ConfigError, match="no tests yet"):
        regress.regress(p, config.resolve(p, None, ["new:test_x"]), regress.Options())
    assert "skipping 1 target(s) with no tests yet: new" in capsys.readouterr().out
