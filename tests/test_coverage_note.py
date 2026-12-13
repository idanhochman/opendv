"""The merged-coverage line says why runs are missing from it."""

from opendv.regress import coverage_note


def runs(*statuses):
    return [{"status": s} for s in statuses]


def test_all_merged():
    assert coverage_note(runs("pass", "pass"), 2, False) == ""


def test_failed_runs_left_out():
    assert coverage_note(runs("pass", "fail", "error"), 1, False) == \
        "  (2 failed/errored left out; --cov-from-failed to include)"


def test_passing_runs_without_a_file_are_not_called_failed():
    # three passing runs, one of which wrote coverage: the other two simply didn't sample
    assert coverage_note(runs("pass", "pass", "pass"), 1, False) == "  (2 wrote no coverage file)"


def test_both():
    assert coverage_note(runs("pass", "pass", "fail"), 1, False) == \
        "  (1 failed/errored left out; --cov-from-failed to include; 1 wrote no coverage file)"


def test_with_cov_from_failed_only_missing_files_count():
    assert coverage_note(runs("pass", "fail", "fail"), 2, True) == "  (1 wrote no coverage file)"
