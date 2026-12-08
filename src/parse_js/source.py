"""Source text and coordinate systems used by the lexer and AST."""

import re
from array import array
from bisect import bisect_right
from dataclasses import dataclass

LINE_TERMINATORS = "\r\n\u2028\u2029"
_LINE_END = re.compile(r"\r\n|[\r\n\u2028\u2029]")


@dataclass(frozen=True, slots=True)
class Position:
    """A one-based line and zero-based code-point, UTF-8 and UTF-16 coordinates."""

    line: int
    column: int
    offset: int
    byte_column: int
    byte_offset: int
    utf16_column: int
    utf16_offset: int


@dataclass(frozen=True, slots=True)
class Span:
    """A half-open source range."""

    start: Position
    end: Position


class Source:
    """Index an original Python string without normalizing its line endings."""

    __slots__ = ("_bytes", "_lines", "_utf16", "filename", "text")

    def __init__(self, text: str, filename: str = "<string>") -> None:
        if not isinstance(text, str):
            raise TypeError("JavaScript input must be a string")
        self.text = text
        self.filename = filename
        self._lines = [0, *(match.end() for match in _LINE_END.finditer(text))]
        self._bytes: array[int] | None = None
        self._utf16: array[int] | None = None
        if not text.isascii():
            self._bytes = array("Q", [0])
            self._utf16 = array("Q", [0])
            byte_offset = utf16_offset = 0
            for char in text:
                code = ord(char)
                byte_offset += 1 + (code > 0x7F) + (code > 0x7FF) + (code > 0xFFFF)
                utf16_offset += 1 + (code > 0xFFFF)
                self._bytes.append(byte_offset)
                self._utf16.append(utf16_offset)

    def position(self, offset: int) -> Position:
        if not 0 <= offset <= len(self.text):
            raise ValueError("offset is outside the source")
        line = bisect_right(self._lines, offset)
        start = self._lines[line - 1]
        byte = offset if self._bytes is None else self._bytes[offset]
        byte_start = start if self._bytes is None else self._bytes[start]
        utf16 = offset if self._utf16 is None else self._utf16[offset]
        utf16_start = start if self._utf16 is None else self._utf16[start]
        return Position(
            line, offset - start, offset, byte - byte_start, byte, utf16 - utf16_start, utf16
        )

    def span(self, start: int, end: int) -> Span:
        return Span(self.position(start), self.position(end))
