import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

# create-version.py is hyphenated -> not importable by name; load it by path.
_SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "create-version.py"
_spec = importlib.util.spec_from_file_location("create_version", _SRC)
cv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cv)

FILES = {"latest/base.yml": "manager_version: latest\n"}


@pytest.fixture
def repo(release_repo, monkeypatch):
    release_repo.commit(FILES)
    monkeypatch.chdir(release_repo.checkout)
    return release_repo


def latest(prefix="osism-ansible-v"):
    return cv.get_latest_tag_version(cv.remote_tag_names(), prefix)


def test_highest_version_on_the_same_commit(repo):
    repo.tag("osism-ansible-v0.20261009.0")
    repo.tag("osism-ansible-v0.20261008.0")
    assert latest() == "0.20261009.0"


def test_older_version_on_a_newer_commit(repo):
    repo.tag("osism-ansible-v0.20261009.0")
    repo.commit({"latest/other.yml": "other: 1\n"}, date="2026-10-10T12:00:00+00:00")
    repo.tag("osism-ansible-v0.20261008.0")
    assert latest() == "0.20261009.0"


def test_build_number_is_compared_numerically(repo):
    repo.tag("osism-ansible-v0.20261008.9")
    repo.tag("osism-ansible-v0.20261008.10")
    assert latest() == "0.20261008.10"


def test_newer_version_only_on_origin(repo):
    repo.tag("osism-ansible-v0.20261008.0")
    repo.tag("osism-ansible-v0.20261009.0")
    repo.delete_local_tag("osism-ansible-v0.20261009.0")
    assert latest() == "0.20261009.0"


def test_kolla_is_not_kolla_ansible(repo):
    repo.tag("kolla-ansible-v0.20261010.0")
    repo.tag("kolla-v0.20261008.0")
    assert latest("kolla-v") == "0.20261008.0"
    assert latest("kolla-ansible-v") == "0.20261010.0"


def test_no_tag(repo):
    assert latest() is None


def test_failed_lookup_leaves_no_directory(repo, tmp_path, monkeypatch):
    repo.set_origin(tmp_path / "gone.git")
    monkeypatch.setattr(sys, "argv", ["create-version.py", "11.0.1"])
    with pytest.raises(SystemExit) as exit_:
        cv.main()
    assert exit_.value.code == 1
    assert not (repo.checkout / "11.0.1").exists()


# Pull requests of the wrapper: drafts unless --ready is given

GH_PR_STUB = """#!/bin/bash
if [ "$1 $2" = "pr create" ]; then
    printf '%s\\n' "$@" > "$GH_PR_ARGS"
    exit 0
fi
exit 1
"""


@pytest.fixture
def wrapper_repo(release_repo, tmp_path):
    root = pathlib.Path(__file__).resolve().parents[1]
    files = {
        "latest/base.yml": "manager_version: latest\n",
        "latest/openstack.yml": "docker_images:\n  openstackclient: 10.6.0\n",
    }
    for path in ("scripts/create-version.sh", "src/create-version.py"):
        files[path] = ("executable", (root / path).read_text())
    release_repo.commit(files)
    release_repo.push()
    for project in (
        "osism-ansible",
        "osism-kubernetes",
        "inventory-reconciler",
        "kolla-ansible",
        "ceph-ansible",
        "kolla",
    ):
        release_repo.tag(f"{project}-v0.20261202.1")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(GH_PR_STUB)
    (bin_dir / "gh").chmod(0o755)
    release_repo.env = {
        **release_repo.env,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GH_PR_ARGS": str(tmp_path / "gh-pr-args"),
    }
    return release_repo


def run_wrapper(repo, *options):
    return subprocess.run(
        ["bash", str(repo.checkout / "scripts" / "create-version.sh"), *options],
        cwd=repo.checkout,
        env={**os.environ, **repo.env},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


def wrapper_pr_args(repo):
    return pathlib.Path(repo.env["GH_PR_ARGS"]).read_text().splitlines()


def test_wrapper_opens_a_draft_pr(wrapper_repo):
    result = run_wrapper(wrapper_repo, "11.2.0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "--draft" in wrapper_pr_args(wrapper_repo)


def test_wrapper_ready_opens_the_pr_ready_for_review(wrapper_repo):
    result = run_wrapper(wrapper_repo, "--ready", "11.2.0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "--draft" not in wrapper_pr_args(wrapper_repo)


def test_wrapper_ready_with_no_pr(wrapper_repo):
    result = run_wrapper(wrapper_repo, "--no-pr", "--ready", "11.2.0")
    assert result.returncode == 1
    assert "--ready cannot be combined with --no-pr" in result.stderr
    assert not (wrapper_repo.checkout / "11.2.0").exists()


# --from: promoting a release candidate

CANDIDATE = """---
manager_version: 11.1.0-rc.1
ansible_core_version: 2.20.10
osism_projects:
  docker: 5:27.5.1
docker_images:
  dnsmasq: '2.91'
  openstackclient: 10.6.0
  kolla: 0.20261202.1
ansible_collections:
  community.general: 14.0.1
"""

# latest/ has moved on since the release candidate
LATEST = {
    "latest/base.yml": (
        "manager_version: latest\n"
        "docker_images:\n"
        "  dnsmasq: '2.91'\n"
        "ansible_collections:\n"
        "  community.general: 14.1.0\n"
    ),
    "latest/openstack.yml": "docker_images:\n  openstackclient: 10.7.0\n",
}


@pytest.fixture
def candidates(release_repo, monkeypatch):
    release_repo.commit(
        {
            **LATEST,
            "11.1.0-rc.1/base.yml": CANDIDATE,
            "11.1.0-rc.2/base.yml": CANDIDATE.replace("rc.1", "rc.2"),
        }
    )
    release_repo.push()
    release_repo.tag("kolla-v0.20261204.0")
    monkeypatch.chdir(release_repo.checkout)
    return release_repo


def create_version(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["create-version.py", *args])
    try:
        cv.main()
    except SystemExit as exit_:
        return exit_.code
    return 0


def test_promotes_the_candidate_unchanged(candidates, tmp_path, monkeypatch):
    # No tag lookup: the newer kolla tag on origin must not matter, and
    # neither must origin being unreachable
    candidates.set_origin(tmp_path / "gone.git")
    assert create_version(monkeypatch, "11.1.0", "--from", "11.1.0-rc.1") == 0
    text = (candidates.checkout / "11.1.0" / "base.yml").read_text()
    assert text == CANDIDATE.replace("11.1.0-rc.1", "11.1.0")


def test_older_candidate_is_promoted_with_a_warning(candidates, monkeypatch, capsys):
    assert create_version(monkeypatch, "11.1.0", "--from", "11.1.0-rc.1") == 0
    assert "not the newest release candidate of 11.1.0 (11.1.0-rc.2)" in (
        capsys.readouterr().out
    )


def test_from_must_be_a_candidate_of_the_version(candidates, monkeypatch, capsys):
    assert create_version(monkeypatch, "11.2.0", "--from", "11.1.0-rc.2") == 1
    assert "11.1.0-rc.2 is not a release candidate directory of 11.2.0" in (
        capsys.readouterr().out
    )
    assert not (candidates.checkout / "11.2.0").exists()


def test_candidate_without_base_yml(candidates, monkeypatch, capsys):
    (candidates.checkout / "11.1.0-rc.3").mkdir()
    assert create_version(monkeypatch, "11.1.0", "--from", "11.1.0-rc.3") == 1
    assert "11.1.0-rc.3/base.yml not found" in capsys.readouterr().out
    assert not (candidates.checkout / "11.1.0").exists()


def test_without_from_candidates_freeze_latest_with_a_note(
    candidates, monkeypatch, capsys
):
    (candidates.checkout / "11.1.0-rc.10").mkdir()
    assert create_version(monkeypatch, "11.1.0") == 0
    out = capsys.readouterr().out
    assert "11.1.0-rc.1, 11.1.0-rc.2, 11.1.0-rc.10" in out
    assert "--from 11.1.0-rc.10" in out
    text = (candidates.checkout / "11.1.0" / "base.yml").read_text()
    assert "community.general: 14.1.0" in text
    assert "openstackclient: 10.7.0" in text
    assert "kolla: 0.20261204.0" in text


def test_next_candidate_needs_no_from(candidates, monkeypatch):
    assert create_version(monkeypatch, "11.1.0-rc.3") == 0
    text = (candidates.checkout / "11.1.0-rc.3" / "base.yml").read_text()
    assert "manager_version: 11.1.0-rc.3" in text


def test_wrapper_passes_from(candidates):
    # The wrapper runs in the repository it belongs to, so it is copied
    # into the test checkout together with its helper
    root = pathlib.Path(__file__).resolve().parents[1]
    for path in ("scripts/create-version.sh", "src/create-version.py"):
        (candidates.checkout / path).parent.mkdir(exist_ok=True)
        shutil.copy(root / path, candidates.checkout / path)
    result = subprocess.run(
        [
            "bash",
            str(candidates.checkout / "scripts" / "create-version.sh"),
            "--no-pr",
            "--from",
            "11.1.0-rc.2",
            "11.1.0",
        ],
        cwd=candidates.checkout,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    text = (candidates.checkout / "11.1.0" / "base.yml").read_text()
    assert text == CANDIDATE.replace("rc.1", "rc.2").replace("11.1.0-rc.2", "11.1.0")
