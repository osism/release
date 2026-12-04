import pathlib
import subprocess

SCRIPT = (
    pathlib.Path(__file__).resolve().parents[1]
    / "scripts"
    / "generate-release-changelog.sh"
)


def run(tmp_path, *options):
    return subprocess.run(
        ["bash", str(SCRIPT), *options],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


def test_ready_requires_pr(tmp_path):
    (tmp_path / "11.1.0").mkdir()
    (tmp_path / "11.1.0" / "base.yml").write_text("manager_version: 11.1.0\n")
    for options in (("--ready",), ("--commit", "--ready")):
        result = run(tmp_path, *options, "11.1.0")
        assert result.returncode == 1
        assert "--ready requires --pr" in result.stdout
