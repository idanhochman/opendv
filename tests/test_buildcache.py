"""The build cache. The first tests compile a tiny design with Verilator (a few seconds each)."""

import fcntl
import shutil

import pytest

from opendv import buildcache, config

needs_verilator = pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")


def make_project(root, build_args="[]"):
    (root / "opendv.yaml").write_text(f"version: 1\nproject: demo\ntargets: [blk]\n"
                                      f"defaults: {{sim: {{build_args: {build_args}}}}}\n")
    d = root / "blk"
    (d / "rtl" / "inc").mkdir(parents=True)
    (d / "rtl" / "blk.f").write_text("+incdir+inc\nblk.sv\n")
    (d / "rtl" / "inc" / "w.svh").write_text("`define W 8\n")
    (d / "rtl" / "blk.sv").write_text(
        "`include \"w.svh\"\nmodule blk(input logic [`W-1:0] a, output logic [`W-1:0] y);\n"
        "  assign y = a + 1;\nendmodule\n")
    (d / "opendv.yaml").write_text("version: 1\ntoplevel: blk\nrtl: {filelist: rtl/blk.f}\n")
    return root


def get(p, **kw):
    b, err = buildcache.get(p, p.targets["blk"], code_cov=False, waves=False, **kw)
    assert err is None, err
    b.release()
    return b


def test_recorded_inputs_drop_outputs_and_verilator_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(buildcache, "_tool_versions", lambda: {"verilator_root": "/opt/verilator"})
    (tmp_path / "Vtop__ver.d").write_text(
        f"{tmp_path}/Vtop.cpp {tmp_path}/Vtop.h : /opt/verilator/bin/verilator_bin \\\n"
        f"  /p/rtl/blk.f /p/rtl/inc/w.svh /p/rtl/blk.sv {tmp_path}/Vtop.mk\n")
    assert buildcache.recorded_inputs(tmp_path) == ["/p/rtl/blk.f", "/p/rtl/blk.sv", "/p/rtl/inc/w.svh"]


@needs_verilator
def test_reuse_and_rebuild(tmp_path):
    p = config.load_project(make_project(tmp_path))
    rtl = tmp_path / "blk" / "rtl"

    first = get(p)
    assert not first.reused and (first.dir / "blk").exists()  # the simulator binary, named after the toplevel
    assert set(buildcache.recorded_inputs(first.dir)) >= {str(rtl / "blk.f"), str(rtl / "blk.sv"),
                                                            str(rtl / "inc" / "w.svh")}
    again = get(p)
    assert again.reused and again.dir == first.dir

    (rtl / "inc" / "w.svh").write_text("`define W 16\n")  # an include changed: the file list didn't
    edited = get(p)
    assert not edited.reused and edited.dir != first.dir and edited.dir.parent == first.dir.parent

    (rtl / "inc" / "w.svh").write_text("`define W 8\n")  # back to the first contents: that build is still kept
    assert get(p).dir == first.dir and get(p).reused

    before = (first.dir / "blk").stat().st_mtime_ns
    forced = get(p, rebuild=True)
    assert not forced.reused and forced.dir == first.dir
    assert (forced.dir / "blk").stat().st_mtime_ns != before  # the new compile replaced the old one

    # --skip-build: no compile; a stale build is an error
    (rtl / "blk.sv").write_text((rtl / "blk.sv").read_text().replace("a + 1", "a + 2"))
    b, err = buildcache.get(p, p.targets["blk"], code_cov=False, waves=False, build_only_if_missing=False)
    assert b is None and "--skip-build" in err


@needs_verilator
def test_settings_change_is_a_separate_build(tmp_path):
    p = config.load_project(make_project(tmp_path))
    plain = get(p)
    waves, err = buildcache.get(p, p.targets["blk"], code_cov=False, waves=True)
    waves.release()
    assert not waves.reused and waves.dir.parent != plain.dir.parent
    root = tmp_path / "opendv.yaml"
    root.write_text(root.read_text().replace("build_args: []", "build_args: [-DX]"))
    p2 = config.load_project(tmp_path)
    assert get(p2).dir.parent not in (plain.dir.parent, waves.dir.parent)
    assert get(p).reused  # the first settings' build is untouched


@needs_verilator
def test_prune_keeps_the_newest_and_any_build_in_use(tmp_path):
    p = config.load_project(make_project(tmp_path))
    sv = tmp_path / "blk" / "rtl" / "blk.sv"
    held, _ = buildcache.get(p, p.targets["blk"], code_cov=False, waves=False)  # stays locked
    dirs = [held.dir]
    for n in (2, 3, 4):
        sv.write_text(sv.read_text().replace(f"a + {n - 1}", f"a + {n}"))
        dirs.append(get(p).dir)
    left = {d for d in dirs if d.exists()}
    assert left == {held.dir, dirs[2], dirs[3]}  # the newest KEEP=2, and the one in use
    held.release()
    sv.write_text(sv.read_text().replace("a + 4", "a + 5"))
    get(p)
    assert not held.dir.exists()


@needs_verilator
def test_failed_build_is_kept_for_its_log(tmp_path):
    p = config.load_project(make_project(tmp_path))
    (tmp_path / "blk" / "rtl" / "blk.sv").write_text("module blk(; endmodule\n")
    b, err = buildcache.get(p, p.targets["blk"], code_cov=False, waves=False)
    assert b is None and "last_failed" in err
    sdir = next(buildcache.cache_dir(p, p.targets["blk"]).iterdir())
    assert (sdir / "last_failed" / "build.log").exists()
    assert not list(sdir.glob(".tmp-*"))


def test_lock_blocks_prune(tmp_path):
    d = tmp_path / "b"
    d.mkdir()
    sh = buildcache._lock(d, fcntl.LOCK_SH)
    assert buildcache._lock(d, fcntl.LOCK_EX | fcntl.LOCK_NB) is None
    sh.close()
    ex = buildcache._lock(d, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert ex is not None
    ex.close()
