"""Immutable JavaScript AST, with explicit fields for common node types."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, fields, replace
from typing import ClassVar
from typing import Literal as Choice

from .source import Span

type SourceType = Choice["script", "module"]
type Scalar = str | int | float | bool | None
type Field = Node | Scalar | tuple[Node | None, ...]
type Visitor = Callable[[Node], Node]
type JSON = Scalar | list[JSON] | dict[str, JSON]


@dataclass(frozen=True, slots=True)
class Node:
    span: Span
    _type: ClassVar[str | None] = None

    @property
    def type(self) -> str:
        return self._type or type(self).__name__

    def items(self) -> Iterator[tuple[str, Field]]:
        """Yield native AST fields in definition order."""
        for item in fields(self):
            if item.name != "span":
                yield item.name, getattr(self, item.name)

    @property
    def children(self) -> tuple[Node, ...]:
        children = (child for _, value in self.items() for child in _children(value))
        return tuple(sorted(children, key=lambda child: child.span.start.offset))

    def transform(self, visit: Visitor) -> Node:
        """Apply an immutable postorder replacement, preserving unchanged nodes."""
        rewritten: dict[int, Node] = {}
        for node in _postorder(self):
            replacements = {}
            for key, value in node.items():
                if isinstance(value, Node):
                    new_value = rewritten[id(value)]
                    if new_value is not value:
                        replacements[key] = new_value
                elif isinstance(value, tuple):
                    sequence = tuple(
                        rewritten[id(child)] if child is not None else None for child in value
                    )
                    if any(new is not old for new, old in zip(sequence, value)):
                        replacements[key] = sequence
            result = visit(node.with_fields(**replacements) if replacements else node)
            if not isinstance(result, Node):
                raise TypeError("visitor must return a JavaScript AST node")
            rewritten[id(node)] = result
        return rewritten[id(self)]

    def with_fields(self, **changes: Field) -> Node:
        return replace(self, **changes)

    def to_estree(self) -> dict[str, JSON]:
        """Serialize using ESTree names and UTF-16 ranges."""
        return to_estree(self)


@dataclass(frozen=True, slots=True)
class Program(Node):
    body: tuple[Node, ...]
    source_type: SourceType


@dataclass(frozen=True, slots=True)
class Identifier(Node):
    name: str


@dataclass(frozen=True, slots=True)
class PrivateIdentifier(Identifier):
    """A class-private name without its leading hash."""


@dataclass(frozen=True, slots=True)
class Literal(Node):
    _type: ClassVar[str] = "Literal"
    value: Scalar
    raw: str


@dataclass(frozen=True, slots=True)
class RegExpLiteral(Literal):
    pattern: str
    flags: str


@dataclass(frozen=True, slots=True)
class BigIntLiteral(Literal):
    bigint: str


@dataclass(frozen=True, slots=True)
class ExpressionStatement(Node):
    expression: Node
    directive: str | None = None


@dataclass(frozen=True, slots=True)
class BlockStatement(Node):
    body: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class VariableDeclarator(Node):
    id: Node
    init: Node | None


@dataclass(frozen=True, slots=True)
class VariableDeclaration(Node):
    declarations: tuple[VariableDeclarator, ...]
    kind: str


@dataclass(frozen=True, slots=True)
class BinaryExpression(Node):
    left: Node
    operator: str
    right: Node


@dataclass(frozen=True, slots=True)
class LogicalExpression(BinaryExpression):
    """A short-circuiting logical or nullish operation."""


@dataclass(frozen=True, slots=True)
class AssignmentExpression(BinaryExpression):
    """An assignment with a reference or pattern target."""


@dataclass(frozen=True, slots=True)
class MemberExpression(Node):
    object: Node
    property: Node
    computed: bool
    optional: bool = False


@dataclass(frozen=True, slots=True)
class CallExpression(Node):
    callee: Node
    arguments: tuple[Node, ...]
    optional: bool = False


@dataclass(frozen=True, slots=True)
class Function(Node):
    id: Identifier | None
    params: tuple[Node, ...]
    body: Node
    async_: bool = False
    generator: bool = False
    expression: bool = False


@dataclass(frozen=True, slots=True)
class FunctionDeclaration(Function):
    """A function declared in a statement list."""


@dataclass(frozen=True, slots=True)
class FunctionExpression(Function):
    """A function used as an expression."""


@dataclass(frozen=True, slots=True)
class ArrowFunctionExpression(Function):
    """An arrow with an expression or block body."""


@dataclass(frozen=True, slots=True)
class SyntaxNode(Node):
    """A named syntax production with immutable, ordered fields."""

    kind: str
    values: tuple[tuple[str, Field], ...]

    @property
    def type(self) -> str:
        return self.kind

    def items(self) -> Iterator[tuple[str, Field]]:
        return iter(self.values)

    def field(self, name: str) -> Field:
        """Access a field by its Python name."""
        for key, value in self.values:
            if key == name:
                return value
        raise KeyError(name)

    def with_fields(self, **changes: Field) -> Node:
        unknown = changes.keys() - dict(self.values).keys()
        if unknown:
            raise KeyError(next(iter(unknown)))
        return replace(
            self, values=tuple((key, changes.get(key, value)) for key, value in self.values)
        )


def _children(value: Field) -> Iterator[Node]:
    if isinstance(value, Node):
        yield value
    elif isinstance(value, tuple):
        yield from (child for child in value if child is not None)


def walk(node: Node) -> Iterator[Node]:
    """Visit the root and descendants in preorder."""
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending.extend(reversed(current.children))


def find_all(node: Node, type: str) -> Iterator[Node]:
    """Visit nodes with the given ESTree type."""
    return (current for current in walk(node) if current.type == type)


def _postorder(node: Node) -> Iterator[Node]:
    pending = [(node, False)]
    while pending:
        current, ready = pending.pop()
        if ready:
            yield current
        else:
            pending.append((current, True))
            pending.extend((child, False) for child in reversed(current.children))


_ESTREE_NAMES = {
    "async_": "async",
    "await_": "await",
    "source_type": "sourceType",
    "super_class": "superClass",
    "object_": "object",
}


def to_estree(node: Node) -> dict[str, JSON]:
    """Return a JSON-compatible ESTree-style dictionary, including locations."""
    import math

    results: dict[int, dict[str, JSON]] = {}
    for current in _postorder(node):
        start, end = current.span.start, current.span.end
        values: dict[str, JSON] = {
            "type": current.type,
            "start": start.utf16_offset,
            "end": end.utf16_offset,
            "range": [start.utf16_offset, end.utf16_offset],
            "loc": {
                "start": {"line": start.line, "column": start.utf16_column},
                "end": {"line": end.line, "column": end.utf16_column},
            },
        }
        for key, value in current.items():
            if isinstance(current, RegExpLiteral) and key in {"pattern", "flags"}:
                continue
            if key == "directive" and value is None:
                continue
            if isinstance(value, Node):
                serialized: JSON = results[id(value)]
            elif isinstance(value, tuple):
                serialized = [results[id(child)] if child is not None else None for child in value]
            elif isinstance(value, float) and not math.isfinite(value):
                serialized = None
            else:
                serialized = value
            values[_ESTREE_NAMES.get(key, key)] = serialized
        if isinstance(current, RegExpLiteral):
            values["regex"] = {"pattern": current.pattern, "flags": current.flags}
        if current.type == "TemplateElement":
            values["value"] = {"raw": values.pop("raw"), "cooked": values.pop("cooked")}
        results[id(current)] = values
    return results[id(node)]
