import unittest

from parse_js.diagnostics import ParseError
from parse_js.lexer import Lexer
from parse_js.source import Source


class LexerTests(unittest.TestCase):
    def test_coordinates_and_trivia(self):
        scanner = Lexer(Source("#!js\r\n /*😀*/ α\u2028"))
        token, trivia = scanner.scan(0)
        self.assertEqual(
            [item.kind for item in trivia], ["hashbang", "whitespace", "comment", "whitespace"]
        )
        self.assertTrue(token.line_break_before)
        self.assertEqual(token.text, "α")
        start = token.span.start
        self.assertEqual(
            (start.line, start.column, start.byte_column, start.utf16_column), (2, 7, 10, 8)
        )
        self.assertEqual(scanner.scan(token.end)[0].span.start.line, 3)

    def test_escapes_and_numbers(self):
        scanner = Lexer(Source(r"\u03B1 '\x41\u{1F600}' 0b1_01n"))
        name, _ = scanner.scan(0)
        string, _ = scanner.scan(name.end)
        number, _ = scanner.scan(string.end)
        self.assertEqual((name.value, string.value, number.kind), ("α", "A😀", "bigint"))
        for source in (r"\u0030a", "0xq", "1__0", "0b12", "1e+", "'bad\n"):
            with self.subTest(source=source), self.assertRaises(ParseError):
                Lexer(Source(source)).scan(0)

    def test_lexical_goals(self):
        lexer = Lexer(Source("/[/]/gu"))
        self.assertEqual(lexer.scan(0)[0].text, "/")
        self.assertEqual(lexer.scan(0, "regexp")[0].text, "/[/]/gu")
        token, _ = Lexer(Source("}done`")).scan(0, "template_tail")
        self.assertEqual((token.kind, token.value), ("template_tail", "done"))
