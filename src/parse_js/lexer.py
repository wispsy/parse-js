"""Scan ECMAScript tokens with lexical goals supplied by the parser."""

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Literal
from unicodedata import category

from ._unicode17 import ID_CONTINUE, ID_START
from .diagnostics import Diagnostic, ParseError
from .source import LINE_TERMINATORS, Source, Span

type TokenKind = Literal[
    "identifier",
    "private_identifier",
    "keyword",
    "number",
    "bigint",
    "string",
    "regexp",
    "template_head",
    "template_middle",
    "template_tail",
    "template",
    "punctuator",
    "whitespace",
    "comment",
    "hashbang",
    "eof",
]
type Goal = Literal["division", "regexp", "template_tail"]

KEYWORDS = frozenset(
    """
break case catch class const continue debugger default delete do else enum export extends
false finally for function if import in instanceof new null return super switch this throw
true try typeof var void while with
""".split()
)
STRICT_RESERVED = frozenset(
    "implements interface let package private protected public static yield".split()
)
PUNCTUATORS = re.compile(
    r">>>=|===|!==|>>>|\*\*=|&&=|\|\|=|\?\?=|<<=|>>=|\.\.\.|"
    r"=>|==|!=|<=|>=|\+\+|--|&&|\|\||\?\?|\?\.(?![0-9])|\*\*|<<|>>|"
    r"[+\-*/%&|^]=|[{}()\[\].;,<>+\-*/%&|^!~?:=]"
)
_DECIMAL = r"[0-9](?:_?[0-9])*"
_NUMBER = re.compile(
    rf"0[xX][0-9a-fA-F](?:_?[0-9a-fA-F])*n?|0[bB][01](?:_?[01])*n?|"
    rf"0[oO][0-7](?:_?[0-7])*n?|(?:0|[1-9](?:_?[0-9])*)n|"
    rf"(?:{_DECIMAL}(?:\.(?:{_DECIMAL})?)?|\.{_DECIMAL})(?:[eE][+-]?{_DECIMAL})?"
)
_HEX = frozenset("0123456789abcdefABCDEF")
_SPACE = frozenset(" \t\v\f\u00a0\ufeff" + LINE_TERMINATORS)
_ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def identifier_start(char: str) -> bool:
    if char.isascii():
        return char.isalpha() or char in {"$", "_"}
    return bool(bisect_right(ID_START, ord(char)) % 2)


def identifier_part(char: str) -> bool:
    if char.isascii():
        return char.isalnum() or char in {"$", "_"}
    return bool(bisect_right(ID_CONTINUE, ord(char)) % 2)


@dataclass(frozen=True, slots=True)
class Token:
    kind: TokenKind
    text: str
    span: Span
    value: str | None = None
    line_break_before: bool = False
    legacy: bool = False

    @property
    def start(self) -> int:
        return self.span.start.offset

    @property
    def end(self) -> int:
        return self.span.end.offset


class Lexer:
    """Scan a token and its leading trivia. Offsets allow parser lookahead."""

    def __init__(self, source: Source, *, annex_b: bool = True) -> None:
        self.source = source
        self.text = source.text
        self.end = len(self.text)
        self.annex_b = annex_b

    def error(self, message: str, start: int, end: int, code: str = "invalid-token") -> ParseError:
        return ParseError(
            Diagnostic(code, message, self.source.span(start, end), "lex"), self.source.filename
        )

    def token(
        self,
        kind: TokenKind,
        start: int,
        end: int,
        value: str | None = None,
        *,
        line_break: bool = False,
        legacy: bool = False,
    ) -> Token:
        return Token(
            kind, self.text[start:end], self.source.span(start, end), value, line_break, legacy
        )

    def _line_end(self, start: int) -> int:
        while start < self.end and self.text[start] not in LINE_TERMINATORS:
            start += 1
        return start

    def _trivia(self, offset: int) -> tuple[list[Token], int, bool]:
        text = self.text
        trivia: list[Token] = []
        line_break = False
        while offset < self.end:
            start = offset
            char = text[offset]
            if char in _SPACE or category(char) == "Zs":
                offset += 1
                while offset < self.end and (
                    text[offset] in _SPACE or category(text[offset]) == "Zs"
                ):
                    offset += 1
                kind: TokenKind = "whitespace"
            elif offset == 0 and text.startswith("#!"):
                offset = self._line_end(offset + 2)
                kind = "hashbang"
            elif (
                text.startswith("//", offset)
                or self.annex_b
                and text.startswith("<!--", offset)
                or self.annex_b
                and text.startswith("-->", offset)
                and (line_break or not text[:offset].strip())
            ):
                offset = self._line_end(offset + 2)
                kind = "comment"
            elif text.startswith("/*", offset):
                close = text.find("*/", offset + 2)
                if close < 0:
                    raise self.error("Unterminated block comment", start, self.end)
                offset = close + 2
                kind = "comment"
            else:
                break
            item = self.token(kind, start, offset)
            line_break |= any(char in item.text for char in LINE_TERMINATORS)
            trivia.append(item)
        return trivia, offset, line_break

    def scan(self, offset: int, goal: Goal = "division") -> tuple[Token, list[Token]]:
        trivia, start, line_break = self._trivia(offset)
        if start == self.end:
            return self.token("eof", start, start, line_break=line_break), trivia
        text = self.text
        char = text[start]
        legacy = False
        value = None
        if char == "`" or char == "}" and goal == "template_tail":
            kind, end, value = self._template(start)
        elif char == "/" and goal == "regexp":
            kind, end = "regexp", self._regexp(start)
        elif char in "\"'":
            kind = "string"
            end, value, legacy = self._string(start)
        elif char == "#" or char == "\\" or identifier_start(char):
            end, value = self._identifier(start + (char == "#"))
            if end == start + (char == "#"):
                raise self.error("Expected an identifier", start, min(start + 1, self.end))
            if char == "#":
                kind = "private_identifier"
            elif value in KEYWORDS and "\\" not in text[start:end]:
                kind = "keyword"
            else:
                kind = "identifier"
        elif (
            char in "0123456789"
            or char == "."
            and text[start + 1 : start + 2] in tuple("0123456789")
        ):
            match = _NUMBER.match(text, start)
            assert match is not None
            end = match.end()
            raw = match[0]
            if end < self.end and (
                identifier_start(text[end]) or text[end] == "\\" or text[end] in "0123456789"
            ):
                raise self.error("Invalid numeric literal", start, end + 1)
            legacy = len(raw) > 1 and raw[0] == "0" and raw[1] in "0123456789_"
            if legacy and (
                "_" in raw
                or all(c in "01234567" for c in re.match(r"[0-9]+", raw)[0])
                and not raw.isdecimal()
            ):
                raise self.error("Invalid leading-zero numeric literal", start, end)
            kind = "bigint" if raw.endswith("n") else "number"
        else:
            match = PUNCTUATORS.match(text, start)
            if match is None:
                raise self.error(f"Unexpected character {char!r}", start, start + 1)
            kind, end = "punctuator", match.end()
        return self.token(kind, start, end, value, line_break=line_break, legacy=legacy), trivia

    def _unicode_escape(self, start: int) -> tuple[int, str]:
        text = self.text
        begin = start + 2
        if text[begin : begin + 1] == "{":
            end = begin + 1
            value = 0
            while end < self.end and text[end] in _HEX:
                value = 16 * value + int(text[end], 16)
                end += 1
                if value > 0x10FFFF:
                    break
            if end > begin + 1 and text[end : end + 1] == "}" and value <= 0x10FFFF:
                return end + 1, chr(value)
        else:
            digits = text[begin : begin + 4]
            if len(digits) == 4 and all(c in _HEX for c in digits):
                return begin + 4, chr(int(digits, 16))
        raise self.error("Invalid Unicode escape", start, min(begin + 1, self.end))

    def _identifier(self, start: int) -> tuple[int, str]:
        end = start
        chars: list[str] = []
        while end < self.end:
            char = self.text[end]
            following = end + 1
            if char == "\\":
                if self.text[following : following + 1] != "u":
                    raise self.error("Expected a Unicode identifier escape", end, following)
                following, char = self._unicode_escape(end)
            if not (identifier_start(char) if end == start else identifier_part(char)):
                if self.text[end] == "\\":
                    raise self.error("Invalid escaped identifier character", end, following)
                break
            chars.append(char)
            end = following
        return end, "".join(chars)

    def _escape(self, start: int) -> tuple[int, str, bool]:
        end = start + 2
        char = self.text[start + 1 : end]
        if not char:
            raise self.error("Unterminated escape", start, self.end)
        if char in LINE_TERMINATORS:
            end += char == "\r" and self.text[end : end + 1] == "\n"
            return end, "", False
        if char == "u":
            end, value = self._unicode_escape(start)
            return end, value, False
        if char == "x":
            digits = self.text[end : end + 2]
            if len(digits) != 2 or not all(c in _HEX for c in digits):
                raise self.error("Invalid hexadecimal escape", start, end)
            return end + 2, chr(int(digits, 16)), False
        if char in "01234567":
            maximum = start + (4 if char in "0123" else 3)
            while end < min(maximum, self.end) and self.text[end] in "01234567":
                end += 1
            legacy = char != "0" or end != start + 2 or self.text[end : end + 1] in tuple("89")
            return end, chr(int(self.text[start + 1 : end], 8)), legacy
        return end, _ESCAPES.get(char, char), char in "89"

    def _string(self, start: int) -> tuple[int, str, bool]:
        quote = self.text[start]
        end = start + 1
        chars: list[str] = []
        legacy = False
        while end < self.end:
            char = self.text[end]
            if char == quote:
                return end + 1, _combine_surrogates("".join(chars)), legacy
            if char in "\r\n":
                break
            if char == "\\":
                end, char, old_escape = self._escape(end)
                legacy |= old_escape
            else:
                end += 1
            chars.append(char)
        raise self.error("Unterminated string literal", start, end)

    def _template(self, start: int) -> tuple[TokenKind, int, str | None]:
        chars: list[str] = []
        valid = True
        first = self.text[start] == "`"
        end = start + 1
        while end < self.end:
            char = self.text[end]
            if char == "`" or self.text.startswith("${", end):
                if char == "`":
                    kind: TokenKind = "template" if first else "template_tail"
                    end += 1
                else:
                    kind = "template_head" if first else "template_middle"
                    end += 2
                return kind, end, _combine_surrogates("".join(chars)) if valid else None
            if char == "\\":
                try:
                    end, char, legacy = self._escape(end)
                    valid &= not legacy
                except ParseError:
                    valid = False
                    end += 2
            elif char == "\r":
                end += 1 + (self.text[end + 1 : end + 2] == "\n")
                char = "\n"
            else:
                end += 1
            chars.append(char)
        raise self.error("Unterminated template literal", start, self.end)

    def _regexp(self, start: int) -> int:
        end = start + 1
        in_class = False
        while end < self.end and self.text[end] not in LINE_TERMINATORS:
            char = self.text[end]
            if char == "/" and not in_class:
                flags_start = end + 1
                end = flags_start
                while end < self.end and identifier_part(self.text[end]):
                    end += 1
                flags = self.text[flags_start:end]
                if (
                    set(flags) - set("dgimsuvy")
                    or len(set(flags)) != len(flags)
                    or "u" in flags
                    and "v" in flags
                ):
                    raise self.error("Invalid regular expression flags", flags_start, end)
                return end
            if char == "\\":
                if end + 1 == self.end or self.text[end + 1] in LINE_TERMINATORS:
                    break
                end += 2
            else:
                if char == "[":
                    in_class = True
                elif char == "]":
                    in_class = False
                end += 1
        raise self.error("Unterminated regular expression literal", start, end)


def _combine_surrogates(text: str) -> str:
    if not any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
