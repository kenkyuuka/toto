"""Tests for Seraph engine ``.scn`` scripts.

Scripts are assembled from synthetic instructions (Alice in Wonderland text). ``run`` follows the
jumps of a script the way the engine does, so tests compare what the player would see rather than
where the handler put it.
"""

import struct
from io import BytesIO
from itertools import pairwise

import pytest

from toto.filetypes.SeraphScn import MAX_SCRIPT_SIZE, ScriptError, SeraphScn, parse_script
from toto.util import TextLine

NORMAL = b"\x08\x0b"
WAIT = b"\x15"
PAGE = b"\x17"
BREAK = b"\x14"
NARROW = b"\x05\x0a"
WIDE = b"\x05\x14"
END = b"\xff"  # ends the program


def u32(n):
    return struct.pack("<I", n)


def const(n):
    return b"\x05" + u32(n) + b"\xff"


def s(text):
    """A text-block string instruction."""
    return b"\x00" + text.encode("cp932") + b"\0"


def slow(text, speed=0x1E):
    """A string drawn at another speed, as the compiler does for punctuation."""
    return bytes([8, speed]) + s(text) + NORMAL


def block(*ops):
    return b"\x43" + NORMAL + b"".join(ops) + NORMAL + b"\xff"


def voice(n):
    return b"\x18" + u32(n) + NORMAL


def speaker(n):
    """reg[0x10] = n, then the library call that shows the name."""
    return b"\x00\x00\x10\xff\x00" + const(n) + b"\x0f" + u32(0x23BB)


def menu(start, *options, cond=b"\xfe"):
    """A menu at offset *start* that continues right after itself."""
    head = b"\x52" + const(3) + const(0) * 4
    strings = b"".join(o.encode("cp932") + b"\0" for o in options)
    last = start + len(head) + 4 + len(cond) + 1 + 4 + len(strings)
    return head + u32(last + 1) + cond + bytes([len(options)]) + u32(last) + strings + b"\xff"


def zen(text):
    """*text* as it must appear in a script: every half-width character replaced."""
    table = {" ": "　", "'": "’", '"': "”"}
    return "".join(table.get(c) or (chr(ord(c) + 0xFEE0) if c.isascii() else c) for c in text)


def extract(data, **kwargs):
    return SeraphScn.extract_lines(BytesIO(data), **kwargs)


def insert(data, translations, width=SeraphScn.default_width, **kwargs):
    """Extract *data* and insert *translations* (source text -> translation)."""
    intermediate, lines, metadata = extract(data, **kwargs)
    trans = {t.key: TextLine(t.key, translations.get(t.text, t.text), t.eol) for t in lines}
    return SeraphScn.insert_lines(intermediate, trans, width=width, **metadata).read()


def run(data):
    """What the player sees: pages of ``[(text, cell width), ...]`` lines, and menus.

    Follows jumps from offset 0 to the end of the program. Text is checked the way the engine
    reads it: two bytes at a time up to the terminator.
    """
    script = {ins.offset: ins for ins in parse_script(data).instructions}
    out = []
    pos = 0
    cell = 20
    for _ in range(1000):
        ins = script[pos]
        raw = data[ins.offset : ins.end]
        if ins.op == 0xFF:
            return out
        if ins.op == 0x0A:
            pos = struct.unpack_from("<I", raw, 1)[0]
            continue
        if ins.op == 0x45:
            cell = raw[2]
        elif ins.op == 0x43:
            lines = [[]]
            for op in ins.detail:
                arg = data[op.offset + 1 : op.end]
                if op.op == 0x00:
                    assert len(arg) % 2 == 1 and all(arg[i] >= 0x81 for i in range(0, len(arg) - 1, 2))
                    assert len(arg) <= 256
                    lines[-1].append((arg[:-1].decode("cp932"), cell))
                elif op.op == 0x05:
                    cell = arg[0]
                elif op.op == 0x14:
                    lines.append([])
                elif op.op == 0x18:
                    out.append(("voice", struct.unpack("<I", arg)[0]))
                elif op.op == 0x15:
                    assert cell == 20, "the backlog stops here, so the cell width must be restored"
                    out.append(("page", lines))
                elif op.op == 0x17:
                    lines = [[]]
        elif ins.op == 0x52:
            for group in ins.detail.groups:
                out.append(("menu", [(data[a : b - 1].decode("cp932"), cell) for a, b in group.strings]))
            pos = ins.detail.end_target
            continue
        pos = ins.end
    raise AssertionError("script doesn't end")


def page_text(page):
    return ["".join(text for text, _ in line) for line in page[1]]


def pages(data):
    return [page_text(item) for item in run(data) if item[0] == "page"]


NARRATION = "アリスは川辺で、退屈していた。"
QUOTE = "「たいへんだ、遅刻してしまう！」"


def narration_block():
    return block(
        b"\x09\x00" + NORMAL, s("アリスは川"), BREAK, s("辺で"), slow("、"), s("退屈していた"), slow("。", 0x32), WAIT
    )


def quote_block():
    return block(
        voice(0x567), s("「たいへんだ"), slow("、"), BREAK, s("　遅刻してしまう"), slow("！", 0x28), s("」"), WAIT
    )


def sample():
    return speaker(0) + narration_block() + speaker(2) + quote_block() + END


# --------------------------------------------------------------------------- #
# Parsing


@pytest.mark.unit
def test_parse_covers_script():
    data = sample()
    instructions = parse_script(data).instructions
    assert [i.op for i in instructions] == [0x00, 0x0F, 0x43, 0x00, 0x0F, 0x43, 0xFF]
    assert instructions[0].offset == 0
    assert all(a.end == b.offset for a, b in pairwise(instructions))
    assert instructions[-1].end == len(data)


@pytest.mark.unit
def test_parse_conditional_expression():
    """The conditional operator: 10 has no operand, and 19 jumps inside the expression."""
    expr = b"\x05" + u32(1) + b"\x10\x19" + u32(22) + b"\x05" + u32(7) + b"\x19" + u32(27) + b"\x05" + u32(8) + b"\xff"
    data = b"\x00\x00\x23\xff\x00" + expr + END
    assert [i.op for i in parse_script(data).instructions] == [0x00, 0xFF]


@pytest.mark.unit
@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"\xfe" + END, id="unknown-opcode"),
        pytest.param(b"\x0a\x00\x00", id="truncated-operand"),
        pytest.param(b"\x43\x00\x82\xa0", id="unterminated-string"),
        pytest.param(b"\x43" + s("あ"), id="unterminated-text-block"),
        pytest.param(b"\x43\x80\xff" + END, id="unknown-text-op"),
        pytest.param(b"\x0a" + u32(2) + END, id="jump-into-instruction"),
        pytest.param(b"\x05\xff" + END, id="empty-expression"),
        pytest.param(b"\x05\x1a\xff" + END, id="unknown-expression-op"),
    ],
)
def test_parse_rejects_invalid(data):
    with pytest.raises(ScriptError):
        parse_script(data)


# --------------------------------------------------------------------------- #
# Extraction


@pytest.mark.unit
def test_extract_joins_fragments_and_lines():
    """Strings split up for punctuation delays are joined, and so are hard-wrapped lines, without
    the indent of a quote's second line."""
    _, lines, _ = extract(sample())
    assert [t.text for t in lines] == [NARRATION, QUOTE]
    assert len({t.key for t in lines}) == 2


@pytest.mark.unit
def test_extract_no_unwrap():
    _, lines, _ = extract(sample(), unwrap=False)
    assert [t.text for t in lines] == ["アリスは川\n辺で、退屈していた。", "「たいへんだ、\n　遅刻してしまう！」"]


@pytest.mark.unit
def test_extract_one_line_per_page():
    data = block(s("一枚目。"), WAIT, PAGE, NORMAL, s("二枚目。"), WAIT) + END
    _, lines, _ = extract(data)
    assert [t.text for t in lines] == ["一枚目。", "二枚目。"]


@pytest.mark.unit
def test_extract_menu_options():
    first = speaker(1) + block(s("どうする？"), WAIT)
    data = first + menu(len(first), "ウサギを追う", "お茶会に行く") + END
    _, lines, _ = extract(data)
    assert [t.text for t in lines] == ["どうする？", "ウサギを追う", "お茶会に行く"]


@pytest.mark.unit
def test_extract_ignore_patterns():
    import re

    intermediate, lines, _ = extract(sample(), ignore_patterns=[re.compile("アリス")])
    assert [t.text for t in lines] == [QUOTE]
    trans = {lines[0].key: lines[0]._replace(text="Oh dear!")}
    out = SeraphScn.insert_lines(intermediate, trans, width=40).read()
    assert pages(out) == [["アリスは川", "辺で、退屈していた。"], [zen("Oh dear!")]]


@pytest.mark.unit
def test_data_table_is_passed_through(caplog):
    """Some members of the archive are tables, not code."""
    table = bytes.fromhex("06ca031400000000000000 06cb030000000000000000")
    intermediate, lines, metadata = extract(table)
    assert lines == []
    assert SeraphScn.insert_lines(intermediate, {}, width=40, **metadata).read() == table
    assert not caplog.records


@pytest.mark.unit
def test_undecodable_script_with_text_warns(caplog):
    """A script from a game with other opcodes must not be skipped silently."""
    data = b"\xfe\xfe" + sample()
    intermediate, lines, _ = extract(data)
    assert lines == []
    assert "unknown opcode" in caplog.text
    assert SeraphScn.insert_lines(intermediate, {}).read() == data


# --------------------------------------------------------------------------- #
# Insertion


@pytest.mark.unit
@pytest.mark.parametrize("unwrap", [True, False])
def test_identity_roundtrip(unwrap):
    first = sample()[:-1]
    data = first + menu(len(first), "ウサギを追う", "お茶会に行く") + END
    assert insert(data, {}, unwrap=unwrap) == data


@pytest.mark.unit
def test_surrounding_spaces_are_not_a_change():
    data = sample()
    assert insert(data, {NARRATION: " " + NARRATION + " "}) == data


@pytest.mark.unit
def test_empty_translation_keeps_source(caplog):
    data = sample()
    assert insert(data, {NARRATION: ""}) == data
    assert "empty" in caplog.text


@pytest.mark.unit
def test_nothing_moves():
    """Other scripts hold offsets into this one, so only bytes of the changed block may change."""
    data = sample()
    start = len(speaker(0))
    end = start + len(narration_block())
    out = insert(data, {NARRATION: "Alice was beginning to get very tired of sitting by her sister on the bank. " * 2})
    assert len(out) > len(data)
    assert out[:start] == data[:start]
    assert out[end : len(data)] == data[end:]
    assert out[start:end] != data[start:end]


@pytest.mark.unit
def test_translated_text_is_full_width_in_narrow_cells():
    out = insert(sample(), {NARRATION: 'Alice said "it\'s dull" - 100%~'})
    (_, narration), (_, voice_no), (_, quote) = run(out)
    assert narration == [[("Ａｌｉｃｅ　ｓａｉｄ　”ｉｔ’ｓ　ｄｕｌｌ”　－　１００％～", 10)]]
    assert voice_no == 0x567
    assert ["".join(t for t, _ in line) for line in quote] == ["「たいへんだ、", "　遅刻してしまう！」"]


@pytest.mark.unit
def test_mixed_width_text():
    """Full-width characters keep their cells next to narrow Latin text."""
    out = insert(sample(), {QUOTE: "「Oh dear！」"})
    assert run(out)[2] == ("page", [[("「", 20), (zen("Oh dear"), 10), ("！」", 20)]])


@pytest.mark.unit
def test_japanese_replacement_keeps_cells():
    out = insert(sample(), {NARRATION: "アリスは眠かった。"})
    assert run(out)[0] == ("page", [[("アリスは眠かった。", 20)]])
    assert NARROW not in out


@pytest.mark.unit
def test_wrapping():
    text = "Alice was beginning to get very tired of sitting by her sister on the bank."
    lines, _ = pages(insert(sample(), {NARRATION: text}))
    assert lines == [zen("Alice was beginning to get very tired of"), zen("sitting by her sister on the bank.")]
    lines, _ = pages(insert(sample(), {NARRATION: text}, width=20))
    assert all(len(line) <= 20 for line in lines)
    assert "　".join(lines) == zen(text)


@pytest.mark.unit
def test_wrapping_counts_full_width_as_two():
    lines, _ = pages(insert(sample(), {NARRATION: "あ" * 45 + "。"}))
    assert lines == ["あ" * 20, "あ" * 20, "あ" * 5 + "。"]


@pytest.mark.unit
def test_closing_punctuation_may_hang():
    """As the engine does, and the original scripts rely on."""
    lines, _ = pages(insert(sample(), {NARRATION: "あ" * 20 + "。" + "い" * 3}))
    assert lines == ["あ" * 20 + "。", "いいい"]


@pytest.mark.unit
@pytest.mark.parametrize("opening, indent", [("「", "　"), ('"', "　"), ("“", "　")])
def test_quote_continuation_is_indented(opening, indent):
    """Continuation lines are indented by the width of the opening quote."""
    out = insert(sample(), {QUOTE: opening + "Oh dear! Oh dear! I shall be too late for the Duchess!"})
    page = run(out)[2][1]
    first_cell = page[0][0][1]
    assert len(page) == 2
    assert page[1][0][0].startswith(indent) and page[1][0][1] == first_cell
    for line in page:
        assert sum(len(text) * cell for text, cell in line) <= 400


@pytest.mark.unit
def test_hard_breaks():
    lines, _ = pages(insert(sample(), {NARRATION: "Down,\\ndown,\\ndown."}))
    assert lines == [zen("Down,"), zen("down,"), zen("down.")]


@pytest.mark.unit
def test_no_width_leaves_wrapping_to_the_engine():
    """Long text is split over several strings, because the engine copies each to a 256-byte buffer."""
    text = "Alice fell down, down, down. " * 12
    lines, _ = pages(insert(sample(), {NARRATION: text}, width=None))
    assert lines == [zen(text.strip())]


@pytest.mark.unit
def test_too_many_lines_warns(caplog):
    insert(sample(), {NARRATION: "Alice fell down, down, down. " * 4})
    assert not caplog.records
    insert(sample(), {NARRATION: "Alice fell down, down, down. " * 10})
    assert "window holds 5" in caplog.text


@pytest.mark.unit
def test_only_changed_page_is_rewritten():
    data = block(s("一枚目"), slow("。", 0x32), WAIT, PAGE, NORMAL, s("二枚目。"), WAIT) + END
    out = insert(data, {"二枚目。": "Page two."})
    assert pages(out) == [["一枚目。"], [zen("Page two.")]]
    assert NORMAL + s("一枚目") + slow("。", 0x32) in out[len(data) :]


@pytest.mark.unit
def test_menu_translation():
    first = block(s("どうする？"), WAIT)
    data = first + menu(len(first), "ウサギを追う", "お茶会に行く") + block(s("次"), WAIT) + END
    out = insert(data, {"ウサギを追う": "Follow the White Rabbit", "お茶会に行く": "Join the tea party"})
    assert run(out) == [
        ("page", [[("どうする？", 20)]]),
        ("menu", [(zen("Follow the White Rabbit"), 10), (zen("Join the tea party"), 10)]),
        ("page", [[("次", 20)]]),
    ]
    assert out[: len(first)] == data[: len(first)]


@pytest.mark.unit
def test_menu_japanese_replacement_keeps_cells():
    data = menu(0, "ウサギを追う", "お茶会に行く") + END
    assert run(insert(data, {"ウサギを追う": "白ウサギを追いかける"})) == [
        ("menu", [("白ウサギを追いかける", 20), ("お茶会に行く", 20)])
    ]


@pytest.mark.unit
def test_menu_with_condition():
    data = menu(0, "ウサギを追う", cond=b"\x01\x02\xff") + END
    out = insert(data, {"ウサギを追う": "Follow the White Rabbit"})
    (ins,) = [i for i in parse_script(out).instructions if i.op == 0x52]
    assert run(out) == [("menu", [(zen("Follow the White Rabbit"), 10)])]
    assert b"\x01\x02\xff\x01" in out[ins.offset : ins.end]


@pytest.mark.unit
def test_wide_menu_option_warns(caplog):
    insert(menu(0, "ウサギを追う") + END, {"ウサギを追う": "Follow the White Rabbit down the rabbit hole"})
    assert "wider than the menu" in caplog.text


@pytest.mark.unit
def test_patched_script_can_be_extracted_again():
    out = insert(sample(), {NARRATION: "Alice was bored."})
    _, lines, _ = extract(out)
    assert sorted(t.text for t in lines) == sorted([QUOTE, zen("Alice was bored.")])


@pytest.mark.unit
def test_unencodable_character_names_the_line():
    with pytest.raises(ValueError, match=r"TRANS:0.*é"):
        insert(sample(), {NARRATION: "Alice at the café"})


@pytest.mark.unit
def test_half_width_katakana_is_rejected():
    """It is one byte in CP932, which would put the engine out of step."""
    with pytest.raises(ValueError, match="TRANS:0"):
        insert(sample(), {NARRATION: "ｱﾘｽ"})


@pytest.mark.unit
def test_script_size_limit():
    filler = b"\x2a" * (MAX_SCRIPT_SIZE - len(sample()))
    data = filler + sample()
    assert insert(data, {}) == data
    with pytest.raises(ValueError, match="too large"):
        insert(data, {NARRATION: "Alice was bored."})


@pytest.mark.unit
def test_rejects_foreign_intermediate():
    with pytest.raises(ValueError, match="Seraph"):
        SeraphScn.insert_lines(BytesIO(b"not an intermediate file"), {})


@pytest.mark.integration
def test_get_paths(tmp_path):
    for name in ("00006.scn", "00002.SCN", "_seraph_manifest.json", "00006.scn.shelf"):
        (tmp_path / name).write_bytes(b"")
    assert [p.name for p in SeraphScn.get_paths(tmp_path)] == ["00002.SCN", "00006.scn"]
