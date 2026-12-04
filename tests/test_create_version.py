import importlib.util
import os
import pathlib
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
