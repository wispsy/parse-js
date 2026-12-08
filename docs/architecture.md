# Architecture and API contracts

## Wispsy ecosystem

`parse-py3` establishes the source-analysis result contract. It returns
source, filename, tokens, a tree and structured diagnostics. Its byte
coordinates match Python AST offsets. `parse-js` mirrors that entry point and
adds Python code-point coordinates and UTF-16 coordinates for JavaScript
tools. `parse-html5`, `parse-md`, `parse-mw`, `parse-toml`, `parse-xml1` and
`parse-yaml` favor typed document models and small public entry points such as
`parse`. Markup packages also expose fragment and rendering APIs. The
`parse-docx` and `parse-rtf` checkouts contain scaffolding and establish no
parser contract. Each parser can remain independently versioned and
installable if its source moves to `wispsy/parsers`.

Parsethon models source coordinates and original-to-generated source spans.
Its tokenizer serves translation workflows. Echidnae's JavaScript-targeted
Python frontends parse Python, including `runtime/source-parser.mjs` and
the Python package compiler based on `ast.parse`. The shared ideas are
explicit source spans, bounded work and separate diagnostics. JavaScript
grammar and execution state stay independent. Echidnae can consume a
validated AST before its own lowering and execution stages.

Astree wraps semantic children and parent links for its optional JavaScript
adapter. Peaches can use syntax and diagnostics for verification and
Escape Colors can use tokens and trivia for highlighting. Documentation
tools can associate comments with declaration spans. Static analysis can
use typed expressions, declaration forms and module specifiers. Each tool
can choose its own dependency on this package.

## Implementation layers

| Module | Responsibility |
| --- | --- |
| `source` | Original text, indexed line breaks and half-open source ranges |
| `lexer` | Tokens and trivia, Unicode identifier escapes and lexical goals |
| `grammar` | Recursive descent for statements and a precedence parser for expressions, with contextual grammar and early-error checks |
| `regexp` | Structural validation of regular expression literals |
| `diagnostics` and `api` | Structured results, strict entry points and statement-boundary recovery |
| `nodes` | Typed immutable trees, traversal, query, replacement and ESTree serialization |

The parser requests a regular expression at an operand position and a
template tail after a substitution. The lexer records original token text
and whether preceding trivia contained a line terminator. The grammar
uses this information for automatic semicolon insertion and restricted
productions such as `throw`, `return`, async heads and postfix updates.

## Coordinates and recovery

`Position.line` is one-based. Other position fields are zero-based.
`offset` and `column` count Python code points. Their `byte_` equivalents
count UTF-8 bytes and their `utf16_` equivalents count UTF-16 code units.
Lone surrogates in a caller-provided Python string use the UTF-8
`surrogatepass` convention. File input uses strict UTF-8. CRLF is one line
break, and CR, LF, U+2028 and U+2029 also terminate lines. A span's end
offset is exclusive.

Successful `ParseResult.tokens` include whitespace, comments and EOF.
The `tokenize` convenience function omits EOF and defaults to omitting
trivia. Syntax errors can leave a partial token stream. Recovery
synchronizes by statement boundaries and emits `Error` nodes where it can
resume. Whole-program early errors or extreme nesting can leave
`ParseResult.tree` empty.

## Trees and ESTree

Common nodes such as `Program`, `Identifier`, `Literal`, `Function`,
`VariableDeclaration` and `BinaryExpression` expose typed attributes.
The remaining productions use immutable `SyntaxNode` values with an
ESTree-style type and ordered, typed fields. Native attributes use Python
spellings such as `source_type` and `async_`.

`to_estree()` produces dictionaries with UTF-16 ranges and locations,
ESTree names, and extensions for literal spelling and error nodes.
The representation covers common ESTree consumers. Regex and BigInt
literals use JSON-compatible values with separate `regex` and `bigint`
fields. A number outside JSON's finite range retains its spelling in
`raw` and serializes `value` as null. Template quasis preserve cooked and
raw values, with ECMAScript line-ending normalization. The original
source and tokens retain exact spelling.

The tree contains semantic children. Parentheses and punctuation remain
in the token stream. Transformations replace immutable AST nodes in
postorder and reuse untouched subtrees. They preserve existing source
spans, so a source-preserving editing tool can plan edits against the
original text.
