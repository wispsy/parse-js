import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from parse_js import (
    ArrowFunctionExpression,
    BinaryExpression,
    Identifier,
    ParseError,
    Program,
    RegExpLiteral,
    find_all,
    parse,
    parse_expression,
    parse_file,
    parse_module,
    parse_script,
    tokenize,
    walk,
)


class ParserTests(unittest.TestCase):
    def test_precedence_and_associativity(self):
        expression = parse_expression("1 + 2 * 3 ** 4 ** 5")
        self.assertIsInstance(expression, BinaryExpression)
        self.assertEqual(expression.operator, "+")
        self.assertEqual(expression.right.operator, "*")
        self.assertEqual(expression.right.right.right.operator, "**")
        self.assertEqual(parse_expression("a = b = c").right.operator, "=")
        self.assertEqual(parse_expression("x ? y = 1 : z").type, "ConditionalExpression")
        self.assertEqual(parse_expression("(a ?? b) || c").operator, "||")

    def test_destructuring_arrow_and_rest(self):
        arrow = parse_expression("async ({x = 0}, [head, , ...tail], ...rest) => await x")
        self.assertIsInstance(arrow, ArrowFunctionExpression)
        self.assertTrue(arrow.async_)
        self.assertEqual(
            [param.type for param in arrow.params], ["ObjectPattern", "ArrayPattern", "RestElement"]
        )
        self.assertEqual(arrow.body.type, "AwaitExpression")
        self.assertEqual(parse_expression("({ x: obj.x } = input)").left.type, "ObjectPattern")
        self.assertEqual(parse_expression("async(...args,)").type, "CallExpression")

    def test_control_flow_and_asi(self):
        program = parse_script("""
            function run(inputs) {
              outer: for (const item of inputs) {
                try {
                  if (item) continue outer
                  switch (item) { case 0: break; default: throw item }
                } catch ({message}) { log(message) } finally { cleanup() }
              }
              do {} while (false) return
              /next/.test('value')
            }
        """)
        function = program.body[0]
        self.assertEqual(
            [node.type for node in function.body.body],
            ["LabeledStatement", "DoWhileStatement", "ReturnStatement", "ExpressionStatement"],
        )
        self.assertIsNone(function.body.body[2].field("argument"))
        self.assertEqual(len(list(find_all(program, "TryStatement"))), 1)

    def test_class_private_names_and_async_generators(self):
        program = parse_script("""
            class Counter extends Base {
              #current = 0;
              static { this.values = []; }
              constructor() { super(); }
              get current() { return this.#current; }
              set current(value) { this.#current = value; }
              async *items() { yield await this.#current; }
              contains(other) { return #current in other; }
            }
        """)
        self.assertEqual([node.type for node in program.body], ["ClassDeclaration"])
        self.assertEqual(len(list(find_all(program, "MethodDefinition"))), 5)
        self.assertEqual(len(list(find_all(program, "PrivateIdentifier"))), 5)

    def test_modules_and_import_attributes(self):
        program = parse_module("""
            import value, {entry as e} from 'data' with {type: 'json'};
            export * as ns from 'pkg';
            export {e as 'entry', value};
            export default await import('./other', {with: {type: 'json'}});
        """)
        self.assertEqual(program.source_type, "module")
        self.assertEqual(len(list(find_all(program, "ImportAttribute"))), 1)
        self.assertEqual(len(list(find_all(program, "ImportExpression"))), 1)

    def test_regexp_division_and_nested_template_goals(self):
        source = "if (allowed) /[/]/gu.test(x); const y = a / b; tag`a${`b${y}`}c`"
        result = parse(source)
        self.assertFalse(result.diagnostics)
        self.assertEqual(
            [token.text for token in tokenize(source) if token.kind == "regexp"], ["/[/]/gu"]
        )
        literals = [node for node in walk(result.tree) if isinstance(node, RegExpLiteral)]
        self.assertEqual([(item.pattern, item.flags) for item in literals], [("[/]", "gu")])
        self.assertEqual(len(list(find_all(result.tree, "TemplateLiteral"))), 2)
        self.assertIsNone(
            parse_expression(r"tag`\uZ`").to_estree()["quasi"]["quasis"][0]["value"]["cooked"]
        )

    def test_invalid_syntax_and_early_errors(self):
        invalid = (
            "let a = 1 let b = 2",
            "const x;",
            "return 1;",
            "throw\nnew Error()",
            "while (1) function f() {}",
            "break;",
            "label: { continue label; }",
            "let a; let a;",
            "{ let a; var a; }",
            "'use strict'; with (obj) {}",
            "'use strict'; 010;",
            "function f(a = 1) { 'use strict'; }",
            "function f(a, a) { 'use strict'; }",
            "async function f(a = await b) {}",
            "const f = (a, a) => 0;",
            "const f = (...xs,) => 0;",
            "const [a, ...b,] = xs;",
            "const { ...rest, } = obj;",
            "({x = 1});",
            "({__proto__: a, __proto__: b});",
            "a?.b = x;",
            "a ?? b || c;",
            "-a ** b;",
            "x\n=> x;",
            "class C { x() { this.#bad; } }",
            "class C { #x; #x; }",
            "class C { constructor() {} constructor() {} }",
            "const a = /abc/gg;",
            "const a = /abc\n;",
            r"const a = `\xZZ`;",
            "import {x} from 'x';",
            "new.target;",
        )
        for source in invalid:
            with self.subTest(source=source), self.assertRaises(ParseError):
                parse_script(source)
        for source in (
            "export {missing};",
            "export default 0; export default 1;",
            "import 'x' with {type: 'x', type: 'y'};",
            "const await = 1;",
        ):
            with self.subTest(source=source), self.assertRaises(ParseError):
                parse_module(source)

    def test_diagnostics_recovery_and_filename(self):
        result = parse(
            "const missing = ;\nconst ok = 1;\n@\nlet good = 2;",
            filename="example.js",
            recover=True,
        )
        self.assertIsInstance(result.tree, Program)
        self.assertEqual(
            [node.type for node in result.tree.body],
            ["Error", "VariableDeclaration", "Error", "VariableDeclaration"],
        )
        self.assertEqual([item.span.start.line for item in result.diagnostics], [1, 3])
        with self.assertRaises(ParseError) as error:
            parse_script("let a = ;", filename="example.js")
        self.assertEqual((error.exception.filename, error.exception.lineno), ("example.js", 1))
        limit = parse("(" * 1_000)
        self.assertEqual(limit.diagnostics[0].phase, "limit")

    def test_serialization_coordinates_and_trivia(self):
        source = "#!bin/js\r\n/*😀*/ const π = 0x10n;\u2028π?.a"
        result = parse(source)
        tree = result.tree.to_estree()
        self.assertEqual(tree["body"][0]["loc"]["start"], {"line": 2, "column": 7})
        self.assertEqual(tree["body"][0]["declarations"][0]["init"]["bigint"], "0x10")
        self.assertEqual(tree["body"][1]["expression"]["type"], "ChainExpression")
        json.dumps(tree, allow_nan=False)
        self.assertEqual(
            "".join(token.text for token in tokenize(source, include_trivia=True)), source
        )
        self.assertEqual([token.kind for token in result.comments], ["hashbang", "comment"])
        with TemporaryDirectory() as temp:
            path = Path(temp) / "source.js"
            path.write_bytes(source.encode())
            self.assertEqual(parse_file(path).source, source)

    def test_transform_is_immutable(self):
        program = parse_script("const original = 1; original + 2")
        changed = program.transform(
            lambda node: replace(node, name="new_name") if isinstance(node, Identifier) else node
        )
        self.assertEqual(
            [node.name for node in find_all(program, "Identifier")], ["original", "original"]
        )
        self.assertEqual(
            [node.name for node in find_all(changed, "Identifier")], ["new_name", "new_name"]
        )
        self.assertIs(program.transform(lambda node: node), program)

    def test_syntax_fixtures(self):
        path = Path(__file__).parent / "fixtures" / "syntax.json"
        cases = json.loads(path.read_text(encoding="utf-8"))
        for case in cases:
            with self.subTest(case=case["name"]):
                result = parse(case["source"], mode=case["mode"])
                self.assertEqual(not result.diagnostics, case["valid"], result.diagnostics)

    def test_unicode_17_identifier_properties(self):
        for source in ("let \\u{088F}x = 1;", "let x\\u{1ACF} = 1;", "let x・ = 1;"):
            with self.subTest(source=source):
                self.assertFalse(parse(source).diagnostics)
