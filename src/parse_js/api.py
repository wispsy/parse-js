"""Script, module, expression and token analysis entry points."""

from dataclasses import dataclass
from pathlib import Path

from .diagnostics import Diagnostic, ParseError
from .grammar import Parser
from .lexer import Token
from .nodes import Node, Program, SourceType
from .source import Source


@dataclass(frozen=True, slots=True)
class ParseResult:
    filename: str
    source: str
    tree: Program | None
    tokens: tuple[Token, ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def comments(self) -> tuple[Token, ...]:
        return tuple(token for token in self.tokens if token.kind in {"comment", "hashbang"})


def _parser(source: str, mode: SourceType, filename: str, *, recover: bool) -> Parser:
    if mode not in {"script", "module"}:
        raise ValueError("mode must be 'script' or 'module'")
    return Parser(Source(source, filename), mode, recover=recover)


def _diagnostic(parser: Parser, error: ParseError | RecursionError) -> Diagnostic:
    if isinstance(error, ParseError):
        return error.diagnostic
    return Diagnostic(
        "nesting-limit",
        "JavaScript syntax exceeds the parser nesting limit",
        parser.source.span(parser.end, parser.end),
        "limit",
    )


def parse(
    source: str, *, mode: SourceType = "script", filename: str = "<string>", recover: bool = False
) -> ParseResult:
    """Analyze JavaScript, returning a tree, source tokens and structured diagnostics."""
    parser = _parser(source, mode, filename, recover=recover)
    try:
        tree = parser.program()
    except (ParseError, RecursionError) as error:
        parser.diagnostics.append(_diagnostic(parser, error))
        tree = None
    return ParseResult(filename, source, tree, tuple(parser.tokens), tuple(parser.diagnostics))


def parse_file(
    path: str | Path, *, mode: SourceType = "script", recover: bool = False
) -> ParseResult:
    """Analyze a UTF-8 file while preserving original line endings."""
    file = Path(path)
    return parse(file.read_bytes().decode("utf-8"), mode=mode, filename=str(file), recover=recover)


def _require_tree(result: ParseResult) -> Program:
    if result.diagnostics:
        raise ParseError(result.diagnostics[0], result.filename)
    assert result.tree is not None
    return result.tree


def parse_script(source: str, *, filename: str = "<string>") -> Program:
    """Parse a script and raise ParseError on the first diagnostic."""
    return _require_tree(parse(source, filename=filename))


def parse_module(source: str, *, filename: str = "<string>") -> Program:
    """Parse a module and raise ParseError on the first diagnostic."""
    return _require_tree(parse(source, mode="module", filename=filename))


def parse_expression(
    source: str, *, mode: SourceType = "script", filename: str = "<string>"
) -> Node:
    """Parse one complete expression, without an optional statement semicolon."""
    parser = _parser(source, mode, filename, recover=False)
    try:
        expression = parser.expression()
        parser.expect("")
        parser.check_cover(expression)
    except RecursionError as error:
        raise ParseError(_diagnostic(parser, error), filename) from None
    return expression


def tokenize(
    source: str,
    *,
    mode: SourceType = "script",
    filename: str = "<string>",
    include_trivia: bool = False,
) -> tuple[Token, ...]:
    """Return complete script or module tokens, using grammar for lexical goals."""
    result = parse(source, mode=mode, filename=filename)
    _require_tree(result)
    return tuple(
        token
        for token in result.tokens
        if token.kind != "eof"
        and (include_trivia or token.kind not in {"comment", "hashbang", "whitespace"})
    )
