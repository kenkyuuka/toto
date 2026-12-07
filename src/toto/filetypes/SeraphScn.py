"""Seraph engine ``.scn`` scripts (Assemblage and its labels; LUSTS), as unpacked from ``ScnPac.Dat``.

A script is bytecode with absolute jumps. Text is in blocks (opcode 0x43) with instructions of
their own: CP932 strings, split up wherever the text speed changes, line breaks, click waits and
page breaks. Speaker names are pictures, so they are neither extracted nor known.

Other scripts hold offsets into this one, so nothing in it may move. A block or menu whose text
changes is replaced by a jump to a new copy at the end of the script, which jumps back.

The engine draws text two bytes at a time and can't show half-width characters. They are written
as full-width ones, in cells of half the usual width.
"""

import logging
import re
import struct
from io import BytesIO
from typing import NamedTuple

from ..util import TextLine
from .mes_bytecode import ScriptError, join_lines, pack_intermediate, unpack_intermediate
from .TranslatableFile import TranslatableFile

logger = logging.getLogger(__name__)

__all__ = ['MAX_SCRIPT_SIZE', 'ScriptError', 'SeraphScn', 'parse_script']

INTERMEDIATE_MAGIC = b'TOTOSRP1'

MAX_SCRIPT_SIZE = 0x64000  # the engine's script buffer

OP_JUMP = 0x0A
OP_NOP = 0x16
OP_TEXT = 0x43
OP_CELL_SIZE = 0x45
OP_MENU = 0x52
OP_END = 0xFF

TEXT_STRING = 0x00
TEXT_CELL_WIDTH = 0x05
TEXT_SPEED = 0x08
TEXT_BREAK = 0x14
TEXT_END = 0xFF
RUN_OPS = frozenset({TEXT_STRING, TEXT_SPEED, TEXT_BREAK})

# Operands: e expression, b/w/d u8/u16/u32, a offset in this script, A offset in the shared library
# script, F file reference, s string. ? is a byte that ends the instruction if it is FF. Opcodes
# with irregular operands are in _Parser.instruction.
OPERANDS = {
    **dict.fromkeys(
        bytes.fromhex(
            '0c 10 16 19 24 27 2a 2f 3b 42 4a 4d 50 51 53 54 55 57 58 59 5a 67 70 7d 7e 85 8e 90 91 95 97 9c 9d 9e 9f'
            'a4 a6 a8 b0 b1 b2 b6 b7 ba bc be c0 c3 cc d2 d4 ff'
        ),
        '',
    ),
    **dict.fromkeys(bytes.fromhex('14 15 18 25 26 29 2c 30 40 41 4e 5b 66 78 88 9b c1'), 'b'),
    **dict.fromkeys(bytes.fromhex('0a 0b 2b'), 'a'),
    **dict.fromkeys(bytes.fromhex('01 03 04 06 12'), 'ea'),
    **dict.fromkeys(bytes.fromhex('a5 ad'), 's'),
    **dict.fromkeys(bytes.fromhex('32 63 79 86 bf d1 d3'), 'F'),
    **dict.fromkeys(
        bytes.fromhex('05 17 36 37 38 3a 3c 46 47 4f 7a 7c 80 8f 99 9a a0 a2 a7 a9 ab b3 b4 b5 bd c7 ce'), 'e'
    ),
    **dict.fromkeys(bytes.fromhex('22 23 31 39 3f 45 8c 92 93 ac b9 c5 c8 c9'), 'ee'),
    **dict.fromkeys(bytes.fromhex('44 4c 68 69 74 a1 bb'), 'eee'),
    **dict.fromkeys(bytes.fromhex('56 5f 62 8b'), 'eeeee'),
    **dict.fromkeys(bytes.fromhex('3d 7b 81 87 96'), 'eeeeee'),
    **dict.fromkeys(bytes.fromhex('61 75 76 77 cd d6'), '?e'),
    **dict.fromkeys(bytes.fromhex('49 5e 72 d5'), 'e?eeee'),
    **dict.fromkeys(bytes.fromhex('48 4b'), 'ee?eeee'),
    **dict.fromkeys(bytes.fromhex('82 83'), 'eee?eeee'),
    **dict.fromkeys(bytes.fromhex('5c 5d'), 'Feeee?ee'),
    **dict.fromkeys(bytes.fromhex('6b 6f'), 'eeeeebbb'),
    **dict.fromkeys(bytes.fromhex('6d 73'), 'Fe'),
    **dict.fromkeys(bytes.fromhex('ca cb'), 'es'),
    **dict.fromkeys(bytes.fromhex('1f 20'), 'bw'),
    0x0F: 'A',
    0x11: 'd',
    0x13: 'ae',
    0x1E: 'bwe',
    0x21: 'd?e',
    0x28: 'e?e?eeee',
    0x2E: 'eeeeee?ee',
    0x33: 'wwe',
    0x34: 'Fww',
    0x60: 'e?ee',
    0x64: 'eeeee?ee',
    0x65: 'eeb?eeee',
    0x6A: 'eeeeeebbb',
    0x6C: 'e?bbb',
    0x6E: 'eebbb',
    0x71: 'e?e',
    0x7F: '?eeee',
    0x84: 'be',
    0x8A: 'F?ee',
    0x8D: 'ee?e',
    0x94: 'eeeeeeee',
    0x98: 'eeeeeee',
    0xA3: 'e?d',
    0xC4: 'eeeeeebbbbbb',
    0xC6: 'eeeeebbbbbbs',
    0xD0: 'se',
}

TEXT_OPERANDS = {
    **dict.fromkeys(bytes.fromhex('0c 0d 12 13 14 15 16 17 19 ff'), ''),
    **dict.fromkeys(bytes.fromhex('02 03 04 05 06 07 08 09 0a 0b 0e 0f 10 11'), 'b'),
    0x00: 's',
    0x01: 'e',
    0x18: 'd',
}

# Operators 08-18 and the conditional skip 10 take their operands from the stack. 19 is a jump
# within the expression, so its target isn't an instruction.
EXPRESSION_OPERANDS = {
    **dict.fromkeys(range(0x08, 0x19), ''),
    0x00: 'b',
    0x02: 'w',
    0x03: 'wwe',
    0x04: 'wwewe',
    0x05: 'd',
    0x06: 'wwebww',
    0x07: 'd',
    0x19: 'd',
}

ASSIGN_TARGETS = {0x00: 'b', 0x02: 'w', 0x03: 'wwe', 0x04: 'wwewe', 0x06: 'wwebww'}
ASSIGN_VALUES = {**dict.fromkeys(range(8), 'e'), 0x08: '', 0x09: '', 0x0A: 's', 0x0B: 's', 0x0C: 'bw'}

# A string of two-byte characters, as text is stored; data tables have none
_TEXT_RE = re.compile(rb'\0(?:[\x81-\x9f\xe0-\xfc][\x40-\x7e\x80-\xfc]){2,}\0')


class TextOp(NamedTuple):
    offset: int
    op: int
    end: int


class MenuGroup(NamedTuple):
    condition: bytes
    strings: list  # (start, end) of each option, NUL included


class Menu(NamedTuple):
    head_end: int  # end of the five expressions
    end_target: int
    groups: list


class Instruction(NamedTuple):
    offset: int
    op: int
    end: int
    detail: object  # list of TextOp, Menu or None


class Script(NamedTuple):
    data: bytes
    instructions: list


class _Parser:
    def __init__(self, data):
        self.data = data
        self.pos = 0
        self.targets = []

    def uint(self, size):
        raw = self.data[self.pos : self.pos + size]
        if len(raw) != size:
            raise ScriptError(f'truncated operand at {self.pos:#x}')
        self.pos += size
        return int.from_bytes(raw, 'little')

    def string(self):
        nul = self.data.find(b'\0', self.pos)
        if nul < 0:
            raise ScriptError(f'unterminated string at {self.pos:#x}')
        self.pos = nul + 1

    def expression(self):
        start = self.pos
        while (op := self.uint(1)) != 0xFF:
            if op == 0x01:
                self.flag()
            elif op in EXPRESSION_OPERANDS:
                self.operands(EXPRESSION_OPERANDS[op])
            else:
                raise ScriptError(f'unknown expression operator {op:#04x} at {self.pos - 1:#x}')
        if self.pos == start + 1:
            raise ScriptError(f'empty expression at {start:#x}')

    def flag(self):
        self.operands('e' if self.uint(1) else 'wb')

    def operands(self, kinds):
        for kind in kinds:
            if kind == 'e':
                self.expression()
            elif kind == 'b':
                self.uint(1)
            elif kind == 'w':
                self.uint(2)
            elif kind in 'dA':
                self.uint(4)
            elif kind == 'a':
                self.targets.append(self.uint(4))
            elif kind == 'F':
                if self.uint(1) != 0xFE:
                    self.uint(2)
            elif kind == 's':
                self.string()
            elif kind == '?' and self.uint(1) == 0xFF:
                return

    def assignment(self):
        target = self.uint(1)
        if target == 0x01:
            self.flag()
        elif target in ASSIGN_TARGETS:
            self.operands(ASSIGN_TARGETS[target])
        else:
            raise ScriptError(f'unknown assignment target {target:#04x} at {self.pos - 1:#x}')
        if self.uint(1) != 0xFF:
            raise ScriptError(f'malformed assignment at {self.pos - 1:#x}')
        operator = self.uint(1)
        if operator not in ASSIGN_VALUES:
            raise ScriptError(f'unknown assignment operator {operator:#04x} at {self.pos - 1:#x}')
        self.operands(ASSIGN_VALUES[operator])

    def text_block(self):
        ops = []
        while True:
            start = self.pos
            op = self.uint(1)
            if op not in TEXT_OPERANDS:
                raise ScriptError(f'unknown text instruction {op:#04x} at {start:#x}')
            self.operands(TEXT_OPERANDS[op])
            ops.append(TextOp(start, op, self.pos))
            if op == TEXT_END:
                return ops

    def menu(self):
        self.operands('eeeee')
        head_end = self.pos
        end_target = self.uint(4)
        self.targets.append(end_target)
        groups = []
        while True:
            start = self.pos
            first = self.uint(1)
            if first == 0xFF:
                return Menu(head_end, end_target, groups)
            if first != 0xFE:
                while self.uint(1) != 0xFF:
                    pass
            condition = self.data[start : self.pos]
            count = self.uint(1)
            following = self.uint(4)
            strings = []
            for _ in range(count):
                string_start = self.pos
                self.string()
                strings.append((string_start, self.pos))
            if following != self.pos:
                raise ScriptError(f'menu options at {start:#x} end at {self.pos:#x}, not {following:#x}')
            groups.append(MenuGroup(condition, strings))

    def instruction(self):
        start = self.pos
        op = self.uint(1)
        detail = None
        if op == 0x00:
            self.assignment()
        elif op == OP_TEXT:
            detail = self.text_block()
        elif op == OP_MENU:
            detail = self.menu()
        elif op in (0x0D, 0x0E):  # jump or call through a table
            self.expression()
            self.operands('a' * self.uint(2))
        elif op == 0x1A:
            self.operands('eb' if self.uint(1) == 0xFF else 'wbb')
        elif op in (0x1B, 0x1C):
            while self.uint(1) != 0xFF:
                self.string()
                if self.uint(1) == 0:
                    self.uint(2)
        elif op == 0x1D:
            while self.uint(1) != 0xFF:
                self.uint(3)
        elif op in (0x2D, 0x89):
            self.operands('eee' if self.uint(1) == 0xFF else 'F')
        elif op in (0x35, 0x3E):
            self.expression()
            if self.uint(1) == 0:
                self.expression()
        elif op in (0xAE, 0xAF):  # go to another script; mode 2 gives an offset in it
            self.operands('F')
            if self.uint(1) == 2:
                self.uint(4)
        elif op in OPERANDS:
            self.operands(OPERANDS[op])
        else:
            raise ScriptError(f'unknown opcode {op:#04x} at {start:#x}')
        return Instruction(start, op, self.pos, detail)


def parse_script(data):
    """Decode and validate a script. Raises ScriptError if *data* isn't one."""
    data = bytes(data)
    parser = _Parser(data)
    instructions = []
    while parser.pos < len(data):
        instructions.append(parser.instruction())
    starts = {ins.offset for ins in instructions}
    for target in parser.targets:
        if target not in starts:
            raise ScriptError(f'jump target {target:#x} is not an instruction')
    return Script(data, instructions)


def find_runs(ops):
    """Yield ``(first, last)`` indices of the strings that begin and end each run of text in a block.

    Between its strings a run has only speed changes and line breaks.
    """
    first = last = None
    for i, op in enumerate(ops):
        if op.op == TEXT_STRING:
            first = i if first is None else first
            last = i
        elif op.op not in RUN_OPS and first is not None:
            yield first, last
            first = None


def run_lines(data, ops):
    """The lines of text in a run's *ops*."""
    lines = [b'']
    for op in ops:
        if op.op == TEXT_STRING:
            lines[-1] += data[op.offset + 1 : op.end - 1]
        elif op.op == TEXT_BREAK:
            lines.append(b'')
    return [line.decode('cp932') for line in lines]


def source_texts(script, unwrap):
    """Yield ``(instruction index, position, text)`` for every translatable string, in script order.

    *position* is the ``(first, last)`` run of a text block, or the ``(group, option)`` of a menu.
    """
    data = script.data
    for index, ins in enumerate(script.instructions):
        if ins.op == OP_TEXT:
            for first, last in find_runs(ins.detail):
                try:
                    lines = run_lines(data, ins.detail[first : last + 1])
                except UnicodeDecodeError:
                    logger.warning('Text at %#x is not valid CP932; leaving it untouched', ins.detail[first].offset)
                    continue
                if unwrap:
                    # The second and later lines of a quote are indented
                    text = join_lines([lines[0]] + [line.removeprefix(IDEOGRAPHIC_SPACE) for line in lines[1:]], True)
                else:
                    text = '\n'.join(lines)
                yield index, (first, last), text
        elif ins.op == OP_MENU:
            for g, group in enumerate(ins.detail.groups):
                for n, (start, end) in enumerate(group.strings):
                    try:
                        yield index, (g, n), data[start : end - 1].decode('cp932')
                    except UnicodeDecodeError:
                        logger.warning('Menu option at %#x is not valid CP932; leaving it untouched', start)


# --------------------------------------------------------------------------- #
# Layout. A column is half a full-width character.

IDEOGRAPHIC_SPACE = '\u3000'
ASCII_SPACE = ' \t'
OPENING = '「『（“‘"\'('
HANGING = '、。」'  # the engine lets these run past the end of a line
CLOSING = HANGING + '，．』）】〉》！？ー…・”’'

# Written with the widths of the Latin text they go with
CURLY_QUOTES = '‘’“”'

_ATOM_RE = re.compile(
    rf'(?P<space>[ \t{IDEOGRAPHIC_SPACE}]+)'
    rf'|[「『（【〈《]*(?:[!-~{CURLY_QUOTES}]+|[^ \t{IDEOGRAPHIC_SPACE}])[{CLOSING}]*'
)


def is_narrow(ch):
    return ch.isascii() or ch in CURLY_QUOTES


def columns(text):
    return sum(1 if is_narrow(ch) else 2 for ch in text)


def _split_wide_atom(atom, width):
    """Split an *atom* that doesn't fit on a line of its own."""
    part = ''
    for ch in atom:
        if part and ch not in HANGING and columns(part + ch) > width:
            yield part
            part = ''
        part += ch
    yield part


def wrap_columns(text, width, indent=''):
    """Break *text* into lines of at most *width* columns, *indent* leading all but the first.

    Lines break at spaces and next to full-width characters, but not before closing punctuation
    or after an opening bracket.
    """
    lines = []
    line = ''
    space = ''
    for m in _ATOM_RE.finditer(text):
        if m.lastgroup == 'space':
            space = m.group()
            continue
        for part in _split_wide_atom(m.group(), width - columns(indent)):
            if line.strip() and columns((line + space + part).rstrip(HANGING)) > width:
                lines.append(line)
                line = indent
                space = ''
            line += space + part
            space = ''
    lines.append(line)
    return lines


def layout(text, width):
    """The screen lines for a translated message."""
    indent = ''
    if text[0] in OPENING:
        indent = ' ' if is_narrow(text[0]) else IDEOGRAPHIC_SPACE
    lines = []
    for n, piece in enumerate(text.split('\n')):
        indented = n == 0 or piece.startswith((' ', IDEOGRAPHIC_SPACE))
        line = piece if indented else indent + piece
        lines.extend(wrap_columns(line, width, indent) if width else [line])
    return lines


# --------------------------------------------------------------------------- #
# Encoding

CELL = 20  # width and height of a character cell in pixels, as set by the library before each message
NARROW_CELL = CELL // 2
MAX_STRING_CHARS = 100  # the engine copies each string to a 256-byte buffer

_FULL_WIDTH = {i: i + 0xFEE0 for i in range(0x21, 0x7F)}
_FULL_WIDTH[ord(' ')] = ord(IDEOGRAPHIC_SPACE)
_FULL_WIDTH[ord('\t')] = ord(IDEOGRAPHIC_SPACE)
# The full-width forms of these two aren't in JIS X 0208
_FULL_WIDTH[ord('"')] = ord('”')
_FULL_WIDTH[ord("'")] = ord('’')


def encode_text(text):
    """*text* in CP932, with ASCII made full-width. Every character must take two bytes."""
    out = b''
    for ch in text.translate(_FULL_WIDTH):
        try:
            raw = ch.encode('cp932')
        except UnicodeEncodeError:
            raw = b''
        if len(raw) != 2:
            raise ValueError(f'the engine cannot display {ch!r}')
        out += raw
    return out


def encode_lines(lines):
    """Text instructions that draw *lines*, starting and ending with the normal cell width."""
    out = b''
    narrow = False
    for n, line in enumerate(lines):
        if n:
            out += bytes([TEXT_BREAK])
        for m in re.finditer(rf'(?P<narrow>[\x00-\x7f{CURLY_QUOTES}]+)|[^\x00-\x7f{CURLY_QUOTES}]+', line):
            if narrow != (m.lastgroup == 'narrow'):
                narrow = not narrow
                out += bytes([TEXT_CELL_WIDTH, NARROW_CELL if narrow else CELL])
            for i in range(0, len(m.group()), MAX_STRING_CHARS):
                out += bytes([TEXT_STRING]) + encode_text(m.group()[i : i + MAX_STRING_CHARS]) + b'\0'
    if narrow:
        out += bytes([TEXT_CELL_WIDTH, CELL])
    return out


def _jump(target):
    return bytes([OP_JUMP]) + struct.pack('<I', target)


def _cell_size(width):
    return bytes([OP_CELL_SIZE]) + b''.join(b'\x05' + struct.pack('<I', n) + b'\xff' for n in (width, CELL))


def rebuild_block(data, ins, runs):
    """The text block *ins* with ``{(first, last): instructions}`` replaced, and a jump to what follows it."""
    out = data[ins.offset : ins.offset + 1]
    pos = ins.offset + 1
    for (first, last), new in sorted(runs.items()):
        ops = ins.detail[first : last + 1]
        out += data[pos : ops[0].offset] + new
        speeds = [op for op in ops if op.op == TEXT_SPEED]
        if speeds:  # leave the speed as the run did
            out += data[speeds[-1].offset : speeds[-1].end]
        pos = ops[-1].end
    return out + data[pos : ins.end] + _jump(ins.end)


def rebuild_menu(data, ins, options, base):
    """The menu *ins* with ``{(group, option): text}`` replaced, for offset *base*.

    Strings in a menu can't change the cell width, so it is set for the whole menu if any option
    needs it.
    """
    menu = ins.detail
    narrow = any(is_narrow(ch) for text in options.values() for ch in text)
    out = _cell_size(NARROW_CELL) if narrow else b''
    out += data[ins.offset : menu.head_end]
    end_field = len(out)
    out += struct.pack('<I', menu.end_target)
    for g, group in enumerate(menu.groups):
        strings = b''
        for n, (start, end) in enumerate(group.strings):
            strings += encode_text(options[g, n]) + b'\0' if (g, n) in options else data[start:end]
        out += group.condition + bytes([len(group.strings)])
        out += struct.pack('<I', base + len(out) + 4 + len(strings)) + strings
    out += b'\xff'
    if narrow:
        out = out[:end_field] + struct.pack('<I', base + len(out)) + out[end_field + 4 :]
        out += _cell_size(CELL) + _jump(menu.end_target)
    return out


class SeraphScn(TranslatableFile):
    # The message window has 5 lines of 20 full-width characters, or 40 in cells of half the width.
    # The engine wraps in the middle of words, so insertion breaks the lines.
    default_wrap = '\n'
    default_width = 40
    lines_per_page = 5
    menu_columns = 40

    @staticmethod
    def get_paths(workpath):
        return sorted(p for p in workpath.rglob('*') if p.suffix.lower() == '.scn' and p.is_file())

    @classmethod
    def extract_lines(cls, input_file, ignore_patterns=(), unwrap=True, **kwargs):
        """Extract messages, one line per page, and menu options.

        With *unwrap* (the default) a message's lines are joined so insertion can rewrap them.
        """
        data = input_file.read()
        textlines = []
        keys = []  # for each of source_texts(), its key or None
        try:
            script = parse_script(data)
        except ScriptError as e:
            # Some members of ScnPac.Dat are data tables. They go through unchanged, because the
            # archive can only be rebuilt with all of its members.
            if _TEXT_RE.search(data):
                logger.warning('Script has text but cannot be decoded, so nothing is extracted from it: %s', e)
        else:
            for _, _, text in source_texts(script, unwrap):
                key = None
                if text.strip() and not cls._should_ignore(text, ignore_patterns):
                    key = f'<<<TRANS:{len(textlines)}>>>'
                    textlines.append(TextLine(key, text, b''))
                keys.append(key)

        header = {'unwrap': unwrap, 'keys': keys}
        return BytesIO(pack_intermediate(INTERMEDIATE_MAGIC, header, data)), textlines, {}

    @classmethod
    def insert_lines(cls, intermediate_file, translation_dict, width=None, **kwargs):
        header, data = unpack_intermediate(INTERMEDIATE_MAGIC, intermediate_file.read(), 'a Seraph')
        if not header['keys']:
            return BytesIO(data)
        script = parse_script(data)

        edits = {}  # instruction index -> {position: new instructions or option text}
        for key, (index, position, source) in zip(header['keys'], source_texts(script, header['unwrap']), strict=True):
            if key is None or key not in translation_dict:
                continue
            new = translation_dict[key].text.replace('\\n', '\n').strip(ASCII_SPACE)
            if new == source.strip(ASCII_SPACE):
                continue
            if not new.strip():
                logger.warning('Translation of %s is empty; keeping the source text', key)
                continue
            try:
                if script.instructions[index].op == OP_MENU:
                    new = cls._menu_option(key, new)
                else:
                    new = cls._message(key, new, width)
            except ValueError as e:
                raise ValueError(f'{key}: {e}: {new!r}') from None
            edits.setdefault(index, {})[position] = new

        out = bytearray(data)
        for index, changes in edits.items():
            ins = script.instructions[index]
            jump = _jump(len(out))
            out[ins.offset : ins.end] = jump + bytes([OP_NOP]) * (ins.end - ins.offset - len(jump))
            if ins.op == OP_MENU:
                out += rebuild_menu(data, ins, changes, len(out))
            else:
                out += rebuild_block(data, ins, changes)
        if edits and len(out) > MAX_SCRIPT_SIZE:
            raise ValueError(f'translated script is too large: {len(out)} bytes; the engine holds {MAX_SCRIPT_SIZE}')
        return BytesIO(bytes(out))

    @classmethod
    def _message(cls, key, text, width):
        lines = layout(text, width)
        if len(lines) > cls.lines_per_page:
            logger.warning('%s needs %d lines, but the window holds %d: %r', key, len(lines), cls.lines_per_page, text)
        return encode_lines(lines)

    @classmethod
    def _menu_option(cls, key, text):
        text = text.replace('\n', ' ')
        encode_text(text)  # raises for characters that can't be displayed
        # Narrow cells apply to all of a menu's text
        width = len(text) if any(is_narrow(ch) for ch in text) else columns(text)
        if width > cls.menu_columns:
            logger.warning('%s is wider than the menu (%d columns): %r', key, cls.menu_columns, text)
        return text
