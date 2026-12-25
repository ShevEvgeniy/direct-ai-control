import json
import shutil
import subprocess
import sys
from pathlib import Path
import pytest

from packages.portability.__main__ import EXAMPLES, example, rows, run, unique
from packages.portability.replay import CRM, TRACKING, Projection, reconcile, validate
from scripts.liberty_inventory import inspect, inventory


@pytest.mark.parametrize("crm", CRM)
@pytest.mark.parametrize("tracker", TRACKING)
def test_matrix(crm, tracker):
    profile = example(crm, tracker)
    assert run(profile, EXAMPLES) == {
        "mode": "offline", "ready_to_send": False, "crm_rows": 4, "tracking_rows": 4,
        "repeats": 1, "matched": 1, "ambiguous": 1, "unknown_status": 1,
        "unmatched": 2, "unlinked_tracking": 1, "matched_with_positive_status": 1}


def inputs():
    p = example("bitrix24", "roistat")
    return (p, list(rows(EXAMPLES / "bitrix24.csv", p["crm"])),
            list(rows(EXAMPLES / "roistat.csv", p["tracking"])))


def check(p, leads, visits):
    return reconcile(p, Projection(p["crm"], leads), Projection(p["tracking"], visits))


@pytest.mark.parametrize("col", ["project", "account"])
@pytest.mark.parametrize("side", [1, 2])
def test_cross_scope(col, side):
    data = inputs()
    data[side][0][col] = "elsewhere"
    with pytest.raises(ValueError):
        check(*data)


def test_conflict():
    p, leads, visits = inputs()
    leads[-1]["stage"] = "changed"
    with pytest.raises(ValueError, match="conflict"):
        check(p, leads, visits)


def test_two_leads_one_touch():
    p, leads, visits = inputs()
    leads[1]["event_ref"] = "A"
    assert check(p, leads, visits)["ambiguous"] == 2
    assert check(p, leads, visits)["matched"] == 0


@pytest.mark.parametrize("field", ["visit_ref", "origin_ref"])
def test_missing_evidence(field):
    p, leads, visits = inputs()
    visits[0][field] = ""
    assert check(p, leads, visits)["matched"] == 0


def test_unknown_cannot_qualify():
    p, leads, visits = inputs()
    leads[0]["stage"] = "new"
    result = check(p, leads[:1], visits)
    assert result["matched"] == 1 and not result["matched_with_positive_status"]


def test_strict_strings():
    p, leads, visits = inputs()
    leads[0]["event_ref"] = "001"
    visits[0]["origin_ref"] = "1"
    assert not check(p, leads[:1], visits)["matched"]


def test_extra_field(tmp_path):
    p = example("amocrm", "roistat")
    f = tmp_path / "amocrm.csv"
    f.write_text("project,account,deal_ref,origin_ref,step,extra\n")
    with pytest.raises(ValueError):
        run(p, tmp_path)


def test_duplicate_keys():
    with pytest.raises(ValueError):
        json.loads('{"a":"b","a":"c"}', object_pairs_hook=unique)


@pytest.mark.parametrize("key", ["token", "upload", "endpoint"])
def test_unexpected_config(key):
    p, _, _ = inputs()
    p["tracking"][key] = True
    with pytest.raises(ValueError):
        validate(p)


def test_private_export(tmp_path):
    def call(*args):
        return subprocess.run([sys.executable, "-B", "-m", "packages.portability", *args],
                              capture_output=True, text=True)
    template = call("template", "--crm", "amocrm", "--tracking", "calltouch")
    assert template.returncode == 0
    (tmp_path / "profile.json").write_text(template.stdout, encoding="utf-8")
    for f in ["amocrm.csv", "calltouch.csv"]:
        shutil.copyfile(EXAMPLES / f, tmp_path / f)
    assert json.loads(call("check", str(tmp_path)).stdout)["matched"] == 1
    (tmp_path / ".git").mkdir()
    assert call("check", str(tmp_path)).returncode == 2


def test_inventory_is_read_only(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args]).decode().strip()
    git("init", "-q")
    f = tmp_path / "sample.txt"
    f.write_text("one")
    git("add", "sample.txt")
    git("-c", "user.name=Tester", "-c", "user.email=demo@example.invalid",
        "commit", "-q", "-m", "demo")
    sha = git("rev-parse", "HEAD")
    f.write_text("two")
    (tmp_path / "private.txt").write_text("ignored content")
    result = inventory(tmp_path, {"a": {"sha": sha, "files": 1},
                                  "b": {"sha": "0"*40, "files": 1}})
    assert result["pins"] == {"a": "tree_present", "b": "tree_unavailable"}
    assert result["worktrees"] == [{"head": sha, "tracked_changes": 1, "untracked": 1}]
    assert "private" not in json.dumps(result)
    assert git("rev-parse", "HEAD") == sha
    assert inspect(tmp_path) == {k: v for k, v in result.items() if k != "pins"}
