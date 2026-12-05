"""Roundtrip tests for real Seraph engine scripts.

Expects ``samples/nonfree/<game>/*.scn`` as unpacked from ``ScnPac.Dat`` by tamago.
Skipped automatically when the nonfree samples directory is absent or empty.
"""

from io import BytesIO
from pathlib import Path

import pytest

from toto.filetypes.SeraphScn import ScriptError, SeraphScn, parse_script

NONFREE_DIR = Path(__file__).parent / "samples" / "nonfree"

ENGLISH = (
    "Alice was beginning to get very tired of sitting by her sister on the bank, and of having nothing to do: "
    "once or twice she had peeped into the book her sister was reading."
)

_files = SeraphScn.get_paths(NONFREE_DIR) if NONFREE_DIR.is_dir() else []
_ids = [str(p.relative_to(NONFREE_DIR)) for p in _files]


def _roundtrip(original, edit=None, **kwargs):
    intermediate, lines, metadata = SeraphScn.extract_lines(BytesIO(original), **kwargs)
    trans = {t.key: t._replace(text=edit(i, t.text)) if edit else t for i, t in enumerate(lines)}
    return lines, SeraphScn.insert_lines(intermediate, trans, width=SeraphScn.default_width, **metadata).read()


@pytest.mark.nonfree
@pytest.mark.parametrize("unwrap", [True, False], ids=["unwrap", "no-unwrap"])
@pytest.mark.parametrize("script_file", _files, ids=_ids)
def test_identity_roundtrip(script_file, unwrap):
    """Extract → identity translate → insert produces byte-identical output."""
    original = script_file.read_bytes()
    assert _roundtrip(original, unwrap=unwrap)[1] == original


@pytest.mark.nonfree
@pytest.mark.parametrize("script_file", _files, ids=_ids)
def test_translated_script_is_consistent(script_file):
    """With all text in English, the script still decodes, no other instruction has changed or moved,
    and every changed one jumps to a copy that comes back to the instruction after it."""
    original = script_file.read_bytes()
    lines, output = _roundtrip(original, edit=lambda i, _: ENGLISH[: 20 + (i * 7) % 120])
    try:
        before = parse_script(original)
    except ScriptError:
        assert output == original
        return

    after = {ins.offset: ins for ins in parse_script(output).instructions}
    moved = 0
    for ins in before.instructions:
        raw = output[ins.offset : ins.end]
        if raw == original[ins.offset : ins.end]:
            continue
        moved += 1
        assert ins.op in (0x43, 0x52)
        assert raw[0] == 0x0A
        target = int.from_bytes(raw[1:5], "little")
        assert target >= len(original)
        copy = after[target]
        if copy.op == 0x45:
            copy = after[copy.end]
        assert copy.op == ins.op
        follow = copy.detail.end_target if ins.op == 0x52 else copy.end
        while follow >= len(original):
            if after[follow].op == 0x0A:
                follow = int.from_bytes(output[follow + 1 : follow + 5], "little")
            else:
                assert after[follow].op == 0x45
                follow = after[follow].end
        assert follow == (ins.detail.end_target if ins.op == 0x52 else ins.end)
    assert bool(moved) == bool(lines)
