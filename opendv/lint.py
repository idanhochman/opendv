"""`opendv lint`: Verilator's static checks on a target's RTL, no tests needed.

Runs `verilator --lint-only -Wall` on the target's file list and toplevel, with its
parameters and sim.build_args, so the checks see the design the build sees. Nothing is
written. Accepted warnings are waived in the RTL (`/* verilator lint_off RULE */`, with a
comment saying why) or in a .vlt file in the file list, not in opendv.yaml.
"""

import re
import subprocess

from . import config

_WARNING = re.compile(r"^%Warning-", re.M)
_ERROR = re.compile(r"^%Error(?!: Exiting due to)", re.M)


def lint_cmd(project: config.Project, target: config.Target) -> list[str]:
    """The Verilator command for one target. Parameters as -G, the way cocotb's runner
    passes them to the build."""
    return ["verilator", "--lint-only", "-Wall", "--top-module", target.toplevel,
            *[f"-G{k}={v}" for k, v in target.parameters.items()],
            "-F", str(target.filelist), *project.build_args_for(target)]


def lint_target(project: config.Project, target: config.Target) -> tuple[int, int, str]:
    """(warnings, errors, Verilator's output) for one target."""
    try:
        p = subprocess.run(lint_cmd(project, target), cwd=project.root, capture_output=True, text=True)
    except FileNotFoundError:
        raise config.ConfigError("verilator not found: run opendv through its container (bin/opendv)") from None
    out = (p.stdout + p.stderr).strip()
    warnings, errors = len(_WARNING.findall(out)), len(_ERROR.findall(out))
    if p.returncode and not (warnings or errors):
        errors = 1  # failed without a message we recognise; the output says why
    return warnings, errors, out


def lint(project: config.Project, selections: list[config.Selection], all_: bool = False) -> int:
    """Lint each selected target. Returns 0 if every one is clean, 1 if any has a
    warning or an error. A target whose file list names no source file has no RTL
    yet: --all skips it with a note; naming it is an error."""
    if any(s.tests for s in selections):
        raise config.ConfigError("`opendv lint` checks whole targets: name targets, not tests")
    files = {s.target.name: config.filelist_sources(s.target.filelist) for s in selections}
    empty = [s.target.name for s in selections if not files[s.target.name]]
    if empty and not all_:
        raise config.ConfigError(f"target(s) with no RTL yet (the file list names no source file): {', '.join(empty)}")
    results = []
    for s in selections:
        t = s.target
        if not files[t.name]:
            continue
        warnings, errors, out = lint_target(project, t)
        if warnings or errors:  # a clean run prints only Verilator's build report
            print(f"--- {t.name} ({t.toplevel})\n{out}\n", flush=True)
        results.append((t.name, len(files[t.name]), warnings, errors))
    for name, n, warnings, errors in results:
        if errors:
            status = f"{errors} error(s)" + (f", {warnings} warning(s)" if warnings else "")
        elif warnings:
            status = f"{warnings} warning(s)"
        else:
            status = "clean"
        print(f"{name}: {status}  ({n} file{'s' if n != 1 else ''})")
    if empty:
        print(f"skipped {len(empty)} target(s) with no RTL yet: {', '.join(empty)}")
    if not results:
        print("nothing to lint: no target has RTL yet")
    return 1 if any(w or e for _, _, w, e in results) else 0
