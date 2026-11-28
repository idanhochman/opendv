import pytest

from opendv import cli, config, lint, regress


def make_project(root):
    (root / "opendv.yaml").write_text("version: 1\nproject: demo\ntargets: [blk, empty]\n")
    for name, flist in (("blk", "// the block\nblk.sv\n-F sub/more.f\n+incdir+inc\n"),
                        ("empty", "// empty: RTL to come\n")):
        d = root / name
        (d / "rtl" / "sub").mkdir(parents=True)
        (d / "dv" / "tests").mkdir(parents=True)
        (d / "rtl" / f"{name}.f").write_text(flist)
        (d / "opendv.yaml").write_text(f"toplevel: {name}\nrtl: {{filelist: rtl/{name}.f}}\n")
    (root / "blk/rtl/sub/more.f").write_text("# nested\n-y libdir\nsub.sv  // trailing comment\n")
    return root


def test_filelist_sources_follows_nested_lists_and_skips_options(tmp_path):
    root = make_project(tmp_path)
    got = config.filelist_sources(root / "blk/rtl/blk.f")
    assert got == [(root / "blk/rtl/blk.sv").resolve(), (root / "blk/rtl/sub/sub.sv").resolve()]
    assert config.filelist_sources(root / "empty/rtl/empty.f") == []


def test_lint_all_skips_targets_without_rtl(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(make_project(tmp_path))
    linted = []
    monkeypatch.setattr(lint, "lint_target", lambda p, t: linted.append(t.name) or (0, 0, ""))
    assert cli.main(["lint", "--all"]) == 0
    out = capsys.readouterr().out
    assert linted == ["blk"]
    assert "blk: clean  (2 files)" in out
    assert "skipped 1 target(s) with no RTL yet: empty" in out


def test_lint_all_with_no_rtl_anywhere_is_not_a_failure(tmp_path, monkeypatch, capsys):
    root = make_project(tmp_path)
    (root / "blk/rtl/blk.f").write_text("")
    monkeypatch.chdir(root)
    assert cli.main(["lint", "--all"]) == 0
    assert "nothing to lint" in capsys.readouterr().out


@pytest.mark.parametrize("argv, where", [(["lint", "empty"], "."), (["lint"], "empty")])
def test_naming_a_target_without_rtl_is_an_error(tmp_path, monkeypatch, capsys, argv, where):
    monkeypatch.chdir(make_project(tmp_path) / where)
    assert cli.main(argv) == 2
    assert "no RTL yet" in capsys.readouterr().err


def test_regress_all_with_nothing_to_run_exits_0(tmp_path, capsys):
    p = config.load_project(make_project(tmp_path))
    sel = config.resolve(p, None, [], all_=True)
    assert regress.regress(p, sel, regress.Options(all_=True)) == 0
    assert "nothing to run" in capsys.readouterr().out
    with pytest.raises(config.ConfigError, match="none of the selected"):
        regress.regress(p, config.resolve(p, None, ["blk"]), regress.Options())


def test_targets_has_headers_and_shows_rtl(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(make_project(tmp_path))
    assert cli.main(["targets"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].split() == ["target", "toplevel", "rtl", "test", "files", "seeds"]
    assert "2 files" in lines[2] and "(none yet)" in lines[3]
