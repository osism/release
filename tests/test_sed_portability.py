import pathlib
import re

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"

# The single-quoted script of a sed call on one line
SED = re.compile(r"\bsed\b[^|;]*?'([^']*)'")

# A command letter directly followed by the "}" that closes its block.
# GNU sed accepts it; BSD sed (macOS) fails with "extra characters at the
# end of d command" and prints nothing. It needs "d;}" instead.
UNTERMINATED = re.compile(r"(?<![\\$])[dDpPnNqxhHgGl]\}")


def test_sed_blocks_are_terminated():
    found = [
        f"{path.name}:{number}: {match.group(1)}"
        for path in sorted(SCRIPTS.glob("*.sh"))
        for number, line in enumerate(path.read_text().splitlines(), 1)
        for match in SED.finditer(line)
        if UNTERMINATED.search(match.group(1))
    ]
    assert not found, "sed block without ';' before '}':\n" + "\n".join(found)
