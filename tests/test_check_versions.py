import importlib.util
import pathlib

import pytest
import responses

# check-versions.py is hyphenated -> not importable by name; load it by path.
_SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "check-versions.py"
_spec = importlib.util.spec_from_file_location("check_versions", _SRC)
cv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cv)

PULLS = "https://api.github.com/repos/{repo}/pulls"
RAW = "https://raw.githubusercontent.com/osism/python-osism/{ref}/requirements.openstack-image-manager.txt"

BASE_YML = """---
manager_version: latest

# renovate: datasource=github-tags depName=osism/generics
generics_version: 'v0.20261005.0'

osism_projects:
  # renovate: datasource=pypi depName=osism
  osism: '0.20261007.0'
  # renovate: datasource=github-releases depName=k3s-io/k3s
  k3s: 'v1.36.4+k3s1'

docker_images:
  # renovate: datasource=docker depName=registry.osism.tech/osism/osism
  osism: '0.20261007.0'
  # yamllint disable-line rule:line-length
  # renovate: datasource=docker depName=registry.osism.tech/osism/tempest
  tempest: 'latest'

ansible_collections:
  # renovate: datasource=galaxy-collection depName=osism.commons
  osism.commons: '0.20261005.0'
"""

MAPPING = {
    "components": {"osism": "osism/python-osism"},
    "derived": {
        "openstack-image-manager": {
            "repository": "osism/openstack-image-manager",
            "source": "osism",
            "file": "requirements.openstack-image-manager.txt",
        },
        "openstack-project-manager": {
            "repository": "osism/openstack-project-manager",
            "source": "osism",
            "branch": "main",
        },
    },
}


@pytest.fixture(autouse=True)
def _clear_caches():
    for cached in (cv.newest_version, cv.open_pull_requests, cv.requirement_pin):
        cached.cache_clear()
    cv.github_headers.cached = {}


def _newest(versions):
    def lookup(datasource, dependency):
        version = versions.get((datasource, dependency))
        return (version, None) if version else (None, "lookup failed")

    return lookup


def _pulls(repo, pulls):
    responses.add(
        responses.GET,
        PULLS.format(repo=repo),
        json=[
            {"number": number, "title": title, "user": {"login": login}}
            for number, title, login in pulls
        ],
        status=200,
    )


def _image_manager_pin(ref, version):
    responses.add(
        responses.GET,
        RAW.format(ref=ref),
        body=f"openstack-image-manager=={version}\n",
        status=200,
    )


def test_parse_pins_names_section_pins_and_skips_disabled_annotations(tmp_path):
    path = tmp_path / "openstack-2024.1.yml"
    path.write_text(
        "---\n"
        "# # renovate: datasource=pypi depName=ansible\n"
        "ansible_version: '10.7.0'\n"
        "\n"
        "docker_images:\n"
        "  # renovate: datasource=docker depName=registry.osism.tech/osism/osism\n"
        "  osism: '0.20261007.0'\n"
        "  # renovate: datasource=docker depName=redis\n"
        "\n"
        "  redis: '7.4.10-alpine'\n"
        "# renovate: datasource=github-tags depName=osism/defaults\n"
        "defaults_version: 'v0.20261005.0'\n"
    )
    assert cv.parse_pins(path) == [
        cv.Pin(
            "docker_images.osism",
            "docker",
            "registry.osism.tech/osism/osism",
            "0.20261007.0",
        ),
        cv.Pin("defaults_version", "github-tags", "osism/defaults", "v0.20261005.0"),
    ]


@responses.activate
def test_newest_docker_fetches_an_anonymous_token_and_ignores_other_tags():
    tags = "https://registry.osism.tech/v2/osism/osism/tags/list"
    responses.add(
        responses.GET,
        tags,
        status=401,
        headers={
            "WWW-Authenticate": 'Bearer realm="https://registry.osism.tech/service/token",'
            'service="harbor-registry",scope="repository:osism/osism:pull"'
        },
    )
    responses.add(
        responses.GET,
        "https://registry.osism.tech/service/token",
        json={"token": "secret"},
        status=200,
    )
    responses.add(
        responses.GET,
        tags,
        json={"tags": ["latest", "0.20261001.1", "0.20260930.0", "0.20261001.0"]},
        status=200,
    )
    assert cv.newest_docker("registry.osism.tech/osism/osism") == "0.20261001.1"
    assert responses.calls[1].request.params == {
        "service": "harbor-registry",
        "scope": "repository:osism/osism:pull",
    }
    assert responses.calls[2].request.headers["Authorization"] == "Bearer secret"


@responses.activate
def test_pull_request_note_matches_whole_names_of_renovate_pull_requests():
    _pulls(
        "osism/release",
        [
            (1, "Update dependency osism.commons to v0.20261007.0", "renovate[bot]"),
            (
                2,
                "Update registry.osism.tech/osism/osism-ansible Docker tag to v0.20261008.0",
                "renovate[bot]",
            ),
            (3, "Bump osism in the docs", "someone"),
            (4, "Update osism to v0.20261007.0", "renovate[bot]"),
        ],
    )
    assert cv.pull_request_note("osism/release", ("osism",)) == (
        "open PR osism/release#4"
    )
    assert cv.pull_request_note("osism/release", ("osism.commons",)) == (
        "open PR osism/release#1"
    )
    assert cv.pull_request_note("osism/release", ("osism/generics", "generics")) == (
        "no open Renovate PR in osism/release"
    )


SERIES_YML = """---
# renovate: datasource=github-tags depName=osism/generics
generics_version: 'v0.20261005.0'
"""


@responses.activate
def test_check_latest_reports_osism_pins_of_base_and_the_symlinked_series(
    tmp_path, monkeypatch
):
    (tmp_path / "base.yml").write_text(BASE_YML)
    (tmp_path / "ceph-quincy.yml").write_text(SERIES_YML)
    (tmp_path / "ceph-reef.yml").write_text(SERIES_YML)
    (tmp_path / "ceph.yml").symlink_to("ceph-reef.yml")
    (tmp_path / "ceph_ansible.yml").symlink_to("ceph-reef.yml")
    monkeypatch.setattr(
        cv,
        "newest_version",
        _newest(
            {
                ("github-tags", "osism/generics"): "v0.20261007.0",
                ("pypi", "osism"): "0.20261008.0",
                ("docker", "registry.osism.tech/osism/osism"): "0.20261007.0",
                ("galaxy-collection", "osism.commons"): "0.20261001.0",
            }
        ),
    )
    _pulls("osism/release", [(7, "Update osism to v0.20261008.0", "renovate[bot]")])

    rows = cv.check_latest(str(tmp_path))

    # ceph-quincy.yml is no default series, ceph_ansible.yml points to the
    # file already checked via ceph.yml
    base = str(tmp_path / "base.yml")
    assert rows == [
        cv.Row(
            "outdated",
            base,
            "generics_version",
            "osism/generics",
            "v0.20261005.0",
            "v0.20261007.0",
            "no open Renovate PR in osism/release",
        ),
        cv.Row(
            "outdated",
            base,
            "osism_projects.osism",
            "osism",
            "0.20261007.0",
            "0.20261008.0",
            "open PR osism/release#7",
        ),
        cv.Row(
            "ok",
            base,
            "docker_images.osism",
            "registry.osism.tech/osism/osism",
            "0.20261007.0",
            "0.20261007.0",
            "",
        ),
        cv.Row(
            "error",
            base,
            "ansible_collections.osism.commons",
            "osism.commons",
            "0.20261005.0",
            "0.20261001.0",
            "pinned version is not published",
        ),
        cv.Row(
            "outdated",
            f"{tmp_path / 'ceph.yml'} (ceph-reef.yml)",
            "generics_version",
            "osism/generics",
            "v0.20261005.0",
            "v0.20261007.0",
            "no open Renovate PR in osism/release",
        ),
    ]


def _check_tagging(tmp_path, monkeypatch, newest, tagging):
    (tmp_path / "base.yml").write_text(
        "docker_images:\n"
        "  # renovate: datasource=docker depName=registry.osism.tech/osism/osism-ansible\n"
        "  osism-ansible: '0.20261001.0'\n"
    )
    monkeypatch.setattr(
        cv,
        "newest_version",
        _newest({("docker", "registry.osism.tech/osism/osism-ansible"): newest}),
    )
    _pulls("osism/release", [])
    return cv.check_latest(str(tmp_path), tagging=tagging)


@responses.activate
def test_check_latest_counts_the_version_being_tagged_as_current(tmp_path, monkeypatch):
    rows = _check_tagging(tmp_path, monkeypatch, "0.20261008.0", "v0.20261008.0")

    assert [(row.status, row.note) for row in rows] == [
        ("ok", "newest is the version being tagged")
    ]


@responses.activate
def test_check_latest_without_tagging_reports_the_pin_as_outdated(
    tmp_path, monkeypatch
):
    rows = _check_tagging(tmp_path, monkeypatch, "0.20261008.0", None)

    assert [row.status for row in rows] == ["outdated"]


@responses.activate
def test_check_latest_still_reports_a_newer_version_than_the_one_tagged(
    tmp_path, monkeypatch
):
    rows = _check_tagging(tmp_path, monkeypatch, "0.20261009.0", "v0.20261008.0")

    assert [row.status for row in rows] == ["outdated"]


@responses.activate
def test_check_latest_tagging_only_covers_the_tagged_images(tmp_path, monkeypatch):
    (tmp_path / "base.yml").write_text(
        "osism_projects:\n"
        "  # renovate: datasource=pypi depName=osism\n"
        "  osism: '0.20261001.0'\n"
        "ansible_collections:\n"
        "  # renovate: datasource=galaxy-collection depName=osism.services\n"
        "  osism.services: '0.20261001.0'\n"
        "docker_images:\n"
        "  # renovate: datasource=docker depName=registry.osism.tech/osism/osism\n"
        "  osism: '0.20261001.0'\n"
        "  # renovate: datasource=docker depName=registry.osism.tech/osism/osism-ansible\n"
        "  osism-ansible: '0.20261001.0'\n"
    )
    monkeypatch.setattr(
        cv,
        "newest_version",
        _newest(
            {
                ("pypi", "osism"): "0.20261008.0",
                ("galaxy-collection", "osism.services"): "0.20261008.0",
                ("docker", "registry.osism.tech/osism/osism"): "0.20261008.0",
                ("docker", "registry.osism.tech/osism/osism-ansible"): "0.20261008.0",
            }
        ),
    )
    _pulls("osism/release", [])

    rows = cv.check_latest(str(tmp_path), tagging="v0.20261008.0")

    assert [(row.dependency, row.status) for row in rows] == [
        ("osism", "outdated"),
        ("osism.services", "outdated"),
        ("registry.osism.tech/osism/osism", "outdated"),
        ("registry.osism.tech/osism/osism-ansible", "ok"),
    ]


def _check_derived(tmp_path, monkeypatch, newest):
    (tmp_path / "base.yml").write_text(BASE_YML)
    monkeypatch.setattr(cv, "newest_version", _newest(newest))
    return cv.check_derived(MAPPING, str(tmp_path / "base.yml"))


@responses.activate
def test_check_derived_accepts_the_newest_pin(tmp_path, monkeypatch):
    _image_manager_pin("v0.20261007.0", "0.20261007.0")
    rows = _check_derived(
        tmp_path,
        monkeypatch,
        {("pypi", "openstack-image-manager"): "0.20261007.0"},
    )
    assert rows == [
        cv.Row(
            "ok",
            "osism/python-osism v0.20261007.0",
            "requirements.openstack-image-manager.txt",
            "openstack-image-manager",
            "0.20261007.0",
            "0.20261007.0",
            "",
        )
    ]


@responses.activate
def test_check_derived_names_the_unmerged_pull_request(tmp_path, monkeypatch):
    _image_manager_pin("v0.20261007.0", "0.20261001.0")
    _image_manager_pin("main", "0.20261001.0")
    _pulls(
        "osism/python-osism",
        [
            (
                9,
                "chore(deps): update dependency openstack-image-manager to v0.20261008.0",
                "renovate[bot]",
            )
        ],
    )
    rows = _check_derived(
        tmp_path,
        monkeypatch,
        {("pypi", "openstack-image-manager"): "0.20261008.0"},
    )
    assert rows[0].status == "outdated"
    assert rows[0].note == "outdated on main, open PR osism/python-osism#9"


@responses.activate
def test_check_derived_asks_for_a_python_osism_release(tmp_path, monkeypatch):
    _image_manager_pin("v0.20261007.0", "0.20261001.0")
    _image_manager_pin("main", "0.20261008.0")
    rows = _check_derived(
        tmp_path,
        monkeypatch,
        {
            ("pypi", "openstack-image-manager"): "0.20261008.0",
            ("github-tags", "osism/python-osism"): "v0.20261007.0",
        },
    )
    assert rows[0].note == "only on main, needs a new osism/python-osism release"


@responses.activate
def test_check_derived_points_to_the_newer_python_osism_release(tmp_path, monkeypatch):
    _image_manager_pin("v0.20261007.0", "0.20261001.0")
    _image_manager_pin("main", "0.20261008.0")
    _image_manager_pin("v0.20261009.0", "0.20261008.0")
    rows = _check_derived(
        tmp_path,
        monkeypatch,
        {
            ("pypi", "openstack-image-manager"): "0.20261008.0",
            ("github-tags", "osism/python-osism"): "v0.20261009.0",
        },
    )
    assert rows[0].note == (
        "in osism/python-osism v0.20261009.0, update osism in latest/base.yml"
    )


CEPH_RELEASES = """
releases:
  squid:
    target_eol: 2026-10-31
    releases:
      - version: 19.2.6
        released: 2026-08-19
  tentacle:
    target_eol: 2027-06-01
    releases:
      - version: 20.2.4
        released: 2026-08-19
  umbrella:
    releases:
      - version: 21.1.0
        released: 2026-09-01
  reef:
    target_eol: 2026-03-20
    actual_eol: 2026-03-20
    releases:
      - version: 18.2.8
        released: 2026-03-20
"""

OPENSTACK_SERIES = """
- name: indri
  release-id: 2027.1
  status: development
  slurp: yes
- name: hibiscus
  release-id: 2026.2
  status: maintained
- name: gazpacho
  release-id: 2026.1
  status: maintained
  slurp: yes
- name: flamingo
  release-id: 2025.2
  status: maintained
- name: epoxy
  release-id: 2025.1
  status: maintained
  slurp: yes
- name: zed
  status: unmaintained
"""


def _series(tmp_path, ceph, openstack, files=()):
    for name in files:
        (tmp_path / name).write_text("---\n")
    (tmp_path / "ceph.yml").symlink_to(ceph)
    (tmp_path / "openstack.yml").symlink_to(openstack)
    responses.add(responses.GET, cv.CEPH_RELEASES_URL, body=CEPH_RELEASES)
    responses.add(responses.GET, cv.OPENSTACK_SERIES_URL, body=OPENSTACK_SERIES)
    return cv.check_symlinks(str(tmp_path))


@responses.activate
def test_check_symlinks_expects_the_newest_active_ceph_and_slurp_release(tmp_path):
    rows = _series(
        tmp_path,
        "ceph-tentacle.yml",
        "openstack-2025.1.yml",
        files=("ceph-tentacle.yml", "openstack-2025.1.yml", "openstack-2026.1.yml"),
    )

    # umbrella has only a release candidate, 2026.2 is no SLURP release and
    # 2027.1 is still in development
    assert rows == [
        cv.Row(
            "ok",
            str(tmp_path / "ceph.yml"),
            "symlink",
            "ceph/ceph",
            "ceph-tentacle.yml",
            "ceph-tentacle.yml",
            "",
        ),
        cv.Row(
            "outdated",
            str(tmp_path / "openstack.yml"),
            "symlink",
            "openstack/releases",
            "openstack-2025.1.yml",
            "openstack-2026.1.yml",
            "newest released SLURP release",
        ),
    ]


@responses.activate
def test_check_symlinks_rejects_newer_and_unknown_series(tmp_path):
    rows = _series(
        tmp_path,
        "ceph-reef.yml",
        "openstack-2026.2.yml",
        files=("ceph-reef.yml", "openstack-2026.1.yml", "openstack-2026.2.yml"),
    )

    assert [(row.status, row.newest, row.note) for row in rows] == [
        (
            "outdated",
            "ceph-tentacle.yml",
            "newest active Ceph release, ceph-tentacle.yml does not exist yet",
        ),
        ("error", "openstack-2026.1.yml", "not the newest released SLURP release"),
    ]


@responses.activate
def test_check_symlinks_reports_a_failed_lookup(tmp_path):
    (tmp_path / "ceph.yml").symlink_to("ceph-tentacle.yml")
    (tmp_path / "openstack.yml").symlink_to("openstack-2026.1.yml")
    responses.add(responses.GET, cv.CEPH_RELEASES_URL, status=404)
    responses.add(
        responses.GET,
        cv.OPENSTACK_SERIES_URL,
        body="- name: zed\n  release-id: 2022.2\n  status: unmaintained\n",
    )

    rows = cv.check_symlinks(str(tmp_path))

    assert [row.status for row in rows] == ["error", "error"]
    assert rows[0].note.startswith("lookup failed: 404")
    assert rows[1].note == "no released SLURP release"


COMPARE = "https://api.github.com/repos/{repo}/compare/{base}...HEAD"


def _compare(repo, base, files, ahead_by=1):
    responses.add(
        responses.GET,
        COMPARE.format(repo=repo, base=base),
        json={
            "ahead_by": ahead_by,
            "commits": [{"sha": "abcdef0123456789"}] * ahead_by,
            "files": [{"filename": f} for f in files],
        },
        status=200,
    )


UNTAGGED_MAPPING = {
    "components": {
        "defaults": "osism/defaults",
        "osism.validations": "osism/ansible-collection-validations",
        "kolla": "osism/container-images-kolla",
    },
    "derived": {
        "openstack-image-manager": {
            "repository": "osism/openstack-image-manager",
            "source": "osism",
            "file": "requirements.openstack-image-manager.txt",
        },
        "openstack-project-manager": {
            "repository": "osism/openstack-project-manager",
            "source": "osism",
            "branch": "main",
        },
    },
}


def test_component_repositories_skip_release_tagged_images_and_branch_installs():
    assert cv.component_repositories(UNTAGGED_MAPPING) == [
        "osism/ansible-collection-validations",
        "osism/defaults",
        "osism/openstack-image-manager",
    ]


@responses.activate
def test_check_untagged_ignores_changes_that_do_not_reach_a_release(monkeypatch):
    monkeypatch.setattr(
        cv,
        "newest_version",
        _newest(
            {
                ("github-tags", "osism/defaults"): "v0.20261019.0",
                (
                    "github-tags",
                    "osism/ansible-collection-validations",
                ): "v0.20261023.0",
                ("github-tags", "osism/openstack-image-manager"): "v0.20261007.0",
            }
        ),
    )
    _compare("osism/defaults", "v0.20261019.0", [], ahead_by=0)
    _compare(
        "osism/ansible-collection-validations",
        "v0.20261023.0",
        [
            "CHANGELOG.md",
            ".github/workflows/publish-collection.yml",
            ".zuul.yaml",
            "molecule/delegated/converge.yml",
            "roles/chrony/tasks/main.yml",
        ],
    )
    _compare(
        "osism/openstack-image-manager",
        "v0.20261007.0",
        ["Pipfile", "Pipfile.lock", "test/unit/test_manage.py", "tox.ini"],
        ahead_by=3,
    )
    rows = {row.dependency: row for row in cv.check_untagged(UNTAGGED_MAPPING)}
    assert rows["osism/defaults"].status == "ok"
    assert rows["osism/openstack-image-manager"].status == "ok"
    untagged = rows["osism/ansible-collection-validations"]
    assert untagged.status == "untagged"
    assert untagged.pinned == "v0.20261023.0"
    assert untagged.newest == "abcdef0"
    assert untagged.note == "changed: roles/chrony/tasks/main.yml"


@responses.activate
def test_check_untagged_counts_a_comparison_without_file_list(monkeypatch):
    mapping = {"components": {"defaults": "osism/defaults"}}
    monkeypatch.setattr(
        cv, "newest_version", _newest({("github-tags", "osism/defaults"): "v0.1.0"})
    )
    _compare("osism/defaults", "v0.1.0", [])
    (row,) = cv.check_untagged(mapping)
    assert row.status == "untagged"
    assert row.note == "changed: (file list not available)"


def test_check_untagged_reports_a_repository_without_tag(monkeypatch):
    mapping = {"components": {"defaults": "osism/defaults"}}
    monkeypatch.setattr(cv, "newest_version", _newest({}))
    (row,) = cv.check_untagged(mapping)
    assert row.status == "error"


def test_apply_allowed_matches_pins_symlinks_and_repositories(capsys):
    rows = [
        cv.Row(
            "outdated",
            "/tmp/x/latest/ceph.yml",
            "symlink",
            "ceph/ceph",
            "a",
            "b",
            "newest",
        ),
        cv.Row(
            "untagged",
            "osism/defaults",
            "untagged changes",
            "osism/defaults",
            "v1",
            "abc",
            "",
        ),
        cv.Row(
            "outdated",
            "latest/base.yml",
            "ansible_collections.osism.commons",
            "osism.commons",
            "1",
            "2",
            "",
        ),
        cv.Row(
            "ok", "latest/base.yml", "generics_version", "osism/generics", "1", "1", ""
        ),
    ]
    result = cv.apply_allowed(
        rows, ["latest/ceph.yml", "osism/defaults", "osism/generics", "osism/unknown"]
    )
    assert [row.status for row in result] == ["allowed", "allowed", "outdated", "ok"]
    assert result[0].note == "newest (allowed)"
    assert result[1].note == "(allowed)"
    err = capsys.readouterr().err
    assert "--allow osism/unknown matches no failing row" in err
    assert "--allow osism/generics matches no failing row" in err


def test_check_release_tag_requires_the_round_tag_without_changes(monkeypatch):
    mapping = {
        "components": {
            "defaults": "osism/defaults",
            "manager_playbooks": "osism/ansible-playbooks-manager",
            "osism": "osism/python-osism",
            "kolla": "osism/container-images-kolla",
        },
        "derived": {
            "openstack-image-manager": {
                "repository": "osism/openstack-image-manager",
                "source": "osism",
                "file": "requirements.openstack-image-manager.txt",
            },
        },
    }
    monkeypatch.setattr(
        cv,
        "newest_version",
        _newest(
            {
                ("github-tags", "osism/defaults"): "v0.20261111.0",
                ("github-tags", "osism/ansible-playbooks-manager"): "v0.20260721.0",
                ("github-tags", "osism/python-osism"): "v0.20261111.1",
            }
        ),
    )
    rows = {
        row.dependency: row for row in cv.check_release_tag(mapping, "0.20261111.0")
    }
    # images built from the release tags and derived components are not checked
    assert set(rows) == {
        "osism/defaults",
        "osism/ansible-playbooks-manager",
        "osism/python-osism",
    }
    assert rows["osism/defaults"].status == "ok"
    assert rows["osism/python-osism"].status == "ok"
    stale = rows["osism/ansible-playbooks-manager"]
    assert stale.status == "untagged"
    assert stale.pinned == "v0.20260721.0"
    assert stale.newest == "v0.20261111.0"


def test_check_release_tag_reports_a_repository_without_tag(monkeypatch):
    monkeypatch.setattr(cv, "newest_version", _newest({}))
    (row,) = cv.check_release_tag(
        {"components": {"defaults": "osism/defaults"}}, "v0.20261111.0"
    )
    assert row.status == "error"


SERIES_STATUS_YML = """---
- name: indri
  release-id: 2027.1
  status: development
  slurp: true
- name: hibiscus
  release-id: 2026.2
  status: maintained
  slurp: false
- name: gazpacho
  release-id: 2026.1
  status: maintained
  slurp: true
"""


@responses.activate
def test_openstack_releases_reads_the_released_series_newest_first():
    responses.add(responses.GET, cv.OPENSTACK_SERIES_URL, body=SERIES_STATUS_YML)

    assert cv.openstack_releases() == [("2026.2", False), ("2026.1", True)]


@responses.activate
def test_openstack_releases_rejects_a_document_that_is_no_list():
    # What raw.githubusercontent.com serves for a symlink: its target
    responses.add(
        responses.GET,
        cv.OPENSTACK_SERIES_URL,
        body="../openstack_releases/data/series_status.yaml",
    )

    with pytest.raises(ValueError, match="no list of series"):
        cv.openstack_releases()


@responses.activate
def test_openstack_releases_rejects_a_list_without_released_series():
    responses.add(
        responses.GET,
        cv.OPENSTACK_SERIES_URL,
        body="---\n- name: indri\n  release-id: 2027.1\n  status: development\n",
    )

    with pytest.raises(ValueError, match="no released series"):
        cv.openstack_releases()
