"""Structured lexical, syntactic and parser-limit diagnostics."""

from dataclasses import dataclass
from typing import Literal

from .source import Span


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    message: str
    span: Span
    phase: Literal["lex", "parse", "limit"] = "parse"


class ParseError(SyntaxError):
    """Raised by a strict entry point when no complete tree is available."""

    def __init__(self, diagnostic: Diagnostic, filename: str) -> None:
        self.diagnostic = diagnostic
        start = diagnostic.span.start
        end = diagnostic.span.end
        super().__init__(
            diagnostic.message,
            (
                filename,
                start.line,
                start.column + 1,
                None,
                end.line,
                end.column + 1,
            ),
        )
