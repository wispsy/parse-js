# ECMAScript compatibility

The target is [ECMA-262, 17th edition, June 2026](https://262.ecma-international.org/17.0/index.html).
Identifiers use [Unicode 17.0.0](https://www.unicode.org/Public/17.0.0/ucd/DerivedCoreProperties.txt)
properties, shared across supported Python versions.

## Syntax coverage

| Area | Scope |
| --- | --- |
| Lexical grammar | Identifiers and escapes, numeric and BigInt literals, strings, hashbang, comments, trivia, lexical goals, template parts and regular expression literals |
| Expressions | Operator precedence, assignments and destructuring, calls, member access, optional chaining, nullish coalescing, arrays, objects, spread, rest, arrow functions and templates |
| Statements | Declarations, control flow, exceptions, automatic semicolon insertion, strict directives and explicit resource declarations |
| Callable and class forms | Functions, async functions, generators, methods, classes, fields, private names, static blocks, inheritance and `super` |
| Modules | Static and dynamic import, import attributes, export, `import.meta` and top-level await |
| Early errors | Checked for contextual identifiers, bindings, parameters, exports, control flow, assignment targets, private names, strict mode and regex structure |
| Outside the edition or package scope | TypeScript, JSX, decorators, deferred imports and source-phase imports |

## Test262

This measurement uses [TC39 Test262 revision 169bb1606b2fa39589677883e833eb5ebf210cd9](https://github.com/tc39/test262/tree/169bb1606b2fa39589677883e833eb5ebf210cd9).
The harness selects `test/language` and checks syntax acceptance, including
expected parse and early errors, without executing the fixture or loading
its dependencies. Positive cases include runtime or resolution negatives,
which should pass parsing. Script cases are expanded into strict and
non-strict variants where required by
[Test262 metadata](https://github.com/tc39/test262/blob/main/INTERPRETING.md).
Support fixtures are counted separately.

| Scope | Positive passes | Expected rejections | Unexpected rejections | Unexpected acceptances |
| --- | ---: | ---: | ---: | ---: |
| Edition-scoped cases | 35,984 | 7,832 | 0 | 0 |
| All language cases | 36,002 | 8,288 | 419 | 0 |

The edition-scoped run excludes 519 files flagged `decorators`,
`import-defer` or `source-phase-imports`. All 419 unexpected rejections in
the full run carry at least one of those flags. Both runs skip 283 support
fixtures. Test262 records evidence about the exercised syntax and early
errors. This scope leaves production combinations, Annex B edge cases and
regex patterns embedded in some built-in tests unmeasured.

```sh
git clone --filter=blob:none --sparse https://github.com/tc39/test262.git /tmp/test262
git -C /tmp/test262 checkout 169bb1606b2fa39589677883e833eb5ebf210cd9
git -C /tmp/test262 sparse-checkout set test/language
PYTHONPATH=src python scripts/test262.py /tmp/test262 --output /tmp/full-language.json
PYTHONPATH=src python scripts/test262.py /tmp/test262 \
  --exclude-feature decorators \
  --exclude-feature import-defer \
  --exclude-feature source-phase-imports \
  --output /tmp/edition-language.json
```

## Differential syntax and benchmark

`PYTHONPATH=src python scripts/differential.py` checks 40 fixtures against
Node.js. Node 24.19.0 agreed on 39. The recorded difference is its rejection
of an `arguments` label in a class field's arrow body. The edition's
[`ContainsArguments` rule](https://262.ecma-international.org/17.0/index.html#sec-static-semantics-containsarguments)
checks identifier references, and Test262 expects that label to parse.

`PYTHONPATH=src python scripts/benchmark.py` generates 300 class declarations.
On macOS arm64 with CPython 3.14.7, a 79,389-byte input took a median
0.225 seconds over five warm runs, about 0.35 MB/s. Python allocations
peaked at 18.7 MB in a separate traced run. The measurement includes
AST nodes, tokens, trivia and source indexing.

A module-mode smoke also parsed all 192 tracked `.mjs` files at
[Echidnae revision c8b258b](https://github.com/wispsy/echidnae/tree/c8b258bb7a64231f22aabc9aadfd7eaab33baa41),
covering 2.39 MB of real source. A seeded sample of 12,000 malformed and
mixed token sequences exercised recovery and serialization.

## Remaining work

Expand the corpus to the regex syntax cases under built-in tests. Verify
Unicode property escapes, Unicode sets and legacy pattern behavior
against the normative RegExp grammar. Add differential AST comparisons
against ESTree implementations and broader real-world corpora. Continue
closing Annex B and context-sensitive grammar gaps. Refine recovery
inside nested expressions and provide finer-grained typed nodes.
Profile token retention and AST allocation before changing the public
coordinate or tree contracts.
