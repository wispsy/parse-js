<table>
  <tr>
    <td valign="middle">
      <img src="https://raw.githubusercontent.com/wispsy/parse-js/main/docs/assets/parse-js-avatar.png" width="75" alt="parse-js mark" />
    </td>
    <td valign="middle">
      <h1>parse-js</h1>
      <a href="https://github.com/wispsy/parse-js/actions/workflows/ci.yml"><img src="https://img.shields.io/badge/CI%20%F0%9F%8D%91-private-blue" alt="CI 🍑 | private" /></a>
      <a href="https://pypi.org/project/parse-js/"><img src="https://img.shields.io/pypi/v/parse-js" alt="pypi | version" /></a>
      <a href="#quickstart"><img src="https://img.shields.io/badge/python-3.12%2B-blue" alt="python | 3.12+" /></a>
    </td>
  </tr>
</table>


A pure-Python JavaScript parser with a typed, immutable syntax tree, structured
diagnostics and source-aware tokens. It runs on Python 3.12 or later and has no
runtime dependencies.

The language target is [ECMA-262, 17th edition (ECMAScript 2026)](https://262.ecma-international.org/17.0/index.html).
See [compatibility and benchmarks](https://github.com/wispsy/parse-js/blob/main/docs/compatibility.md) for measured scope
and known gaps.

## Quickstart

Install with `python -m pip install parse-js`. In a compatible
[Evok](https://github.com/wispsy/evok) project, run `ev add parse-js` followed by
`ev install`.

```python
from parse_js import find_all, parse, parse_expression, tokenize, to_estree

result = parse("export const café = config?.name ?? 'guest';", mode="module")
if result.tree is not None:
    print([node.name for node in find_all(result.tree, "Identifier")])
    print(to_estree(result.tree)["sourceType"])

for diagnostic in result.diagnostics:
    print(diagnostic.span.start.line, diagnostic.message)

expression = parse_expression("items.map(x => x + 1)")
tokens = tokenize("if (ready) /hello/.test(name);", include_trivia=True)
```

- `parse` and `parse_file` return a `ParseResult`. Use `recover=True` to
  retain statements where statement-level recovery can resume.
- `parse_script`, `parse_module` and `parse_expression` return trees and raise
  `ParseError` on a diagnostic.
- `tokenize` returns tokens for a complete script or module. Including trivia
  preserves original whitespace, newlines, hashbangs and comments.
- `walk`, `find_all`, `Node.transform` and `to_estree` support analysis and
  interoperability. Transformations retain source spans on existing nodes.

See [architecture and API contracts](https://github.com/wispsy/parse-js/blob/main/docs/architecture.md) and
[release qualification](https://github.com/wispsy/parse-js/blob/main/docs/releasing.md).

## Development

```sh
PYTHONPATH=src python -m unittest discover -s tests
python -m pip install --require-hashes --only-binary=:all: -r .ci/bootstrap.txt
python -m pip install --no-build-isolation --no-deps .
peaches lint src --target-version 3.12
peaches test tests --backend unittest
```
