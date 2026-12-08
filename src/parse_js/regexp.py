"""Static validation of regular expression groups, references and quantifiers."""

import re
from dataclasses import dataclass

from .lexer import _combine_surrogates, identifier_part, identifier_start

_MODIFIERS = re.compile(r"([ims]*)(?:-([ims]+))?:")
_GROUP_ESCAPE = re.compile(r"\\u(?:\{([\da-fA-F]+)\}|([\da-fA-F]{4}))", re.ASCII)
_QUANTIFIER = re.compile(r"\{([0-9]+)(?:,([0-9]*))?\}")
_HEX = frozenset("0123456789abcdefABCDEF")
_DECIMAL_ESCAPE = re.compile(r"[1-9][0-9]*")
_ESCAPABLE = frozenset(r"^$\.*+?()[]{}|/")


@dataclass(slots=True)
class _Group:
    branch: int = 0
    assertion: bool = False
    lookahead: bool = False
    id: int = 0


@dataclass(slots=True)
class _ClassRange:
    previous: str | None = None
    start: str | None = None

    def atom(self, value: str) -> None:
        if self.start is None:
            self.previous = value
            return
        if self.start == "" or value == "":
            raise ValueError("Character class escape cannot be a range endpoint")
        if self.start > value:
            raise ValueError("Regular expression character range is reversed")
        self.start = self.previous = None


_CLASS_ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "0": "\0"}


def _group_name(pattern: str, start: int) -> tuple[str, int]:
    end = pattern.find(">", start)
    if end < 0:
        raise ValueError("Unterminated regular expression group name")

    def decode(match: re.Match[str]) -> str:
        digits = match[1] or match[2]
        normalized = digits.lstrip("0") or "0"
        if len(normalized) > 6 or int(normalized, 16) > 0x10FFFF:
            raise ValueError("Invalid Unicode escape in regular expression group name")
        return chr(int(normalized, 16))

    name = _combine_surrogates(_GROUP_ESCAPE.sub(decode, pattern[start:end]))
    if not name or not identifier_start(name[0]) or not all(map(identifier_part, name[1:])):
        raise ValueError("Invalid regular expression group name")
    return name, end + 1


def _greater(left: str, right: str) -> bool:
    left = left.lstrip("0")
    right = right.lstrip("0")
    return (len(left), left) > (len(right), right)


def _greater_hex(digits: str) -> bool:
    digits = digits.lstrip("0")
    return len(digits) > 6 or bool(digits and int(digits, 16) > 0x10FFFF)


def validate(pattern: str, flags: str) -> None:
    """Validate structural pattern syntax without compiling or running it."""
    unicode = "u" in flags or "v" in flags
    classes = 0
    class_range: _ClassRange | None = None
    groups = [_Group()]
    serial = captures = 0
    names: dict[str, list[dict[int, int]]] = {}
    references: list[str] = []
    numeric_references: list[str] = []
    quantifiable = False
    index = 0
    while index < len(pattern):
        char = pattern[index]
        index += 1
        if char == "\\":
            char = pattern[index]
            index += 1
            atom = _CLASS_ESCAPES.get(char, char)
            if char == "k" and not classes:
                if unicode or names or "(?<" in pattern:
                    if pattern[index : index + 1] != "<":
                        raise ValueError("Expected a named regular expression reference")
                    name, index = _group_name(pattern, index + 1)
                    references.append(name)
            elif char in "123456789" and unicode:
                if classes:
                    raise ValueError("Invalid decimal escape in Unicode character class")
                match = _DECIMAL_ESCAPE.match(pattern, index - 1)
                assert match is not None
                numeric_references.append(match[0])
                index = match.end()
            elif char == "0" and unicode and pattern[index : index + 1] in tuple("0123456789"):
                raise ValueError("Invalid zero escape in Unicode regular expression")
            elif unicode and (
                char not in _ESCAPABLE | set("bBcdDfnprsStuvwWx0P")
                and not (classes and char == "-")
                and not ("v" in flags and classes and char in "q!#%&,:;<=>@`~'-")
            ):
                raise ValueError("Invalid identity escape in Unicode regular expression")
            if char in "pP" and unicode:
                if pattern[index : index + 1] != "{":
                    raise ValueError("Expected Unicode property expression")
                end = pattern.find("}", index + 1)
                if end < 0:
                    raise ValueError("Unterminated Unicode property expression")
                index = end + 1
            if unicode and char == "c":
                if (
                    not pattern[index : index + 1].isascii()
                    or not pattern[index : index + 1].isalpha()
                ):
                    raise ValueError("Invalid regular expression control escape")
                atom = chr(ord(pattern[index]) % 32)
                index += 1
            if unicode and char in "ux":
                if char == "u" and pattern[index : index + 1] == "{":
                    end = pattern.find("}", index + 1)
                    if end < 0:
                        raise ValueError("Unterminated Unicode code point escape")
                    digits = pattern[index + 1 : end]
                    if not digits or set(digits) - _HEX or _greater_hex(digits):
                        raise ValueError("Invalid regular expression Unicode code point")
                    atom = chr(int(digits.lstrip("0") or "0", 16))
                    index = end + 1
                else:
                    width = 4 if char == "u" else 2
                    digits = pattern[index : index + width]
                    if len(digits) != width or set(digits) - _HEX:
                        raise ValueError("Invalid regular expression hexadecimal escape")
                    atom = chr(int(digits, 16))
                    index += width
            if class_range is not None:
                class_range.atom("" if char in "dDsSwWpP" else atom)
            quantifiable = bool(classes) or char not in "bB"
            continue
        if char == "[" and (not classes or "v" in flags):
            classes += 1
            if "u" in flags:
                class_range = _ClassRange()
                index += pattern[index : index + 1] == "^"
            continue
        if classes:
            if char == "]":
                classes -= 1
                quantifiable = True
                class_range = None
            elif class_range is not None:
                if (
                    char == "-"
                    and class_range.start is None
                    and class_range.previous is not None
                    and pattern[index : index + 1] != "]"
                ):
                    class_range.start = class_range.previous
                else:
                    class_range.atom(char)
            continue
        if char == "(":
            serial += 1
            group = _Group(id=serial)
            if pattern[index : index + 1] != "?":
                captures += 1
            elif pattern.startswith("?:", index):
                index += 2
            elif pattern.startswith(("?=", "?!", "?<=", "?<!"), index):
                group.assertion = True
                group.lookahead = not pattern.startswith("?<", index)
                index += 2 if group.lookahead else 3
            elif pattern.startswith("?<", index):
                name, index = _group_name(pattern, index + 2)
                path = {item.id: item.branch for item in groups}
                variants = names.setdefault(name, [])
                if any(
                    all(other.get(group_id, branch) == branch for group_id, branch in path.items())
                    for other in variants
                ):
                    raise ValueError("Duplicate regular expression capture group name")
                variants.append(path)
                captures += 1
            else:
                match = _MODIFIERS.match(pattern, index + 1)
                if match is None:
                    raise ValueError("Invalid regular expression group prefix")
                modifiers = match[1] + (match[2] or "")
                if not modifiers or len(modifiers) != len(set(modifiers)):
                    raise ValueError("Invalid regular expression modifiers")
                index = match.end()
            groups.append(group)
            quantifiable = False
        elif char == ")":
            if len(groups) == 1:
                raise ValueError("Unexpected closing parenthesis in regular expression")
            group = groups.pop()
            quantifiable = not group.assertion or group.lookahead and not unicode
        elif char == "|":
            groups[-1].branch += 1
            quantifiable = False
        elif char in "^$":
            quantifiable = False
        elif char in "*+?{":
            if char == "{":
                match = _QUANTIFIER.match(pattern, index - 1)
                if match is None:
                    if unicode:
                        raise ValueError("Invalid regular expression quantifier")
                    quantifiable = True
                    continue
                if match[2] and _greater(match[1], match[2]):
                    raise ValueError("Regular expression quantifier range is reversed")
                index = match.end()
            if not quantifiable:
                raise ValueError("Regular expression quantifier has no target")
            index += pattern[index : index + 1] == "?"
            quantifiable = False
        elif unicode and char in "]}":
            raise ValueError("Unexpected closing delimiter in Unicode regular expression")
        else:
            quantifiable = True
    if len(groups) != 1:
        raise ValueError("Unterminated regular expression group")
    if (names or unicode) and any(name not in names for name in references):
        raise ValueError("Undeclared regular expression group name")
    if any(_greater(reference, str(captures)) for reference in numeric_references):
        raise ValueError("Undeclared regular expression capture")
