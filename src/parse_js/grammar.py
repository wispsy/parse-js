"""Grammar state and statement productions."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace

from .diagnostics import Diagnostic, ParseError
from .lexer import KEYWORDS, STRICT_RESERVED, Goal, Lexer, Token
from .nodes import (
    ArrowFunctionExpression,
    AssignmentExpression,
    BigIntLiteral,
    BinaryExpression,
    BlockStatement,
    CallExpression,
    ExpressionStatement,
    Field,
    FunctionDeclaration,
    FunctionExpression,
    Identifier,
    Literal,
    LogicalExpression,
    MemberExpression,
    Node,
    PrivateIdentifier,
    Program,
    RegExpLiteral,
    SourceType,
    SyntaxNode,
    VariableDeclaration,
    VariableDeclarator,
)
from .regexp import validate as validate_regexp
from .source import Source

_ASSIGN = frozenset("= += -= *= /= %= **= <<= >>= >>>= &= ^= |= &&= ||= ??=".split())
_UNARY = frozenset({"!", "~", "+", "-", "typeof", "void", "delete"})
_LOGICAL = frozenset({"||", "&&", "??"})
_PREC = {
    "||": 1,
    "??": 1,
    "&&": 2,
    "|": 3,
    "^": 4,
    "&": 5,
    "==": 6,
    "!=": 6,
    "===": 6,
    "!==": 6,
    "<": 7,
    "<=": 7,
    ">": 7,
    ">=": 7,
    "in": 7,
    "instanceof": 7,
    "<<": 8,
    ">>": 8,
    ">>>": 8,
    "+": 9,
    "-": 9,
    "*": 10,
    "/": 10,
    "%": 10,
    "**": 11,
}


@dataclass(frozen=True, slots=True)
class Context:
    strict: bool
    await_: bool
    generator: bool = False
    function: bool = False
    new_target: bool = False
    super_property: bool = False
    super_call: bool = False
    static_block: bool = False
    class_initializer: bool = False
    loop: int = 0
    switch: int = 0
    labels: tuple[tuple[str, bool], ...] = ()


class Parser:
    def __init__(self, source: Source, mode: SourceType, *, recover: bool) -> None:
        self.source = source
        self.mode = mode
        self.recover = recover
        self.lexer = Lexer(source, annex_b=mode == "script")
        self.context = Context(strict=mode == "module", await_=mode == "module")
        self.offset = 0
        self.end = 0
        self.tokens: list[Token] = []
        self.diagnostics: list[Diagnostic] = []
        self._look: tuple[Token, list[Token]] | None = None
        self.grouped: dict[int, tuple[Node, int]] = {}
        self.trailing_rest: dict[int, Node] = {}
        self.private_names: list[tuple[dict[str, str], list[PrivateIdentifier]]] = []

    @contextmanager
    def scope(self, **changes) -> Iterator[None]:
        previous = self.context
        self.context = replace(previous, **changes)
        try:
            yield
        finally:
            self.context = previous

    def peek(self, distance: int = 0) -> Token:
        if self._look is None:
            self._look = self.lexer.scan(self.offset)
        token = self._look[0]
        for _ in range(distance):
            token, _ = self.lexer.scan(token.end)
        return token

    def at(self, *texts: str) -> bool:
        return self.peek().text in texts

    def take(self, goal: Goal = "division") -> Token:
        if goal == "division":
            self.peek()
            assert self._look is not None
            token, trivia = self._look
        else:
            token, trivia = self.lexer.scan(self.offset, goal)
        self._look = None
        self.tokens.extend(trivia)
        self.tokens.append(token)
        self.offset = self.end = token.end
        if self.context.strict and token.legacy:
            raise self.error("Legacy literal or escape in strict code", token, "strict-literal")
        return token

    def eat(self, text: str) -> Token | None:
        return self.take() if self.at(text) else None

    def expect(self, text: str) -> Token:
        token = self.eat(text)
        if token is None:
            raise self.error(f"Expected {text!r}")
        return token

    def error(
        self, message: str, at: Token | Node | None = None, code: str = "unexpected-token"
    ) -> ParseError:
        span = (at if at is not None else self.peek()).span
        return ParseError(Diagnostic(code, message, span), self.source.filename)

    def node(self, type_: str, start: int, **values: Field) -> SyntaxNode:
        return SyntaxNode(self.source.span(start, self.end), type_, tuple(values.items()))

    def start(self, node: Node) -> int:
        entry = self.grouped.get(id(node))
        return entry[1] if entry is not None else node.span.start.offset

    def semi(self) -> None:
        if self.eat(";") is None and not self.at("}", "") and not self.peek().line_break_before:
            raise self.error("Expected a semicolon or line terminator", code="missing-semicolon")

    def program(self) -> Program:
        body = self.statements("", directives=True, top_level=True)
        self.take()
        program = Program(self.source.span(0, self.end), body, self.mode)
        self.check_scope(body, module=self.mode == "module", function=self.mode == "script")
        if self.mode == "module":
            self.check_exports(program)
        self.check_cover(program)
        return program

    def statements(
        self, closing: str, *, directives: bool = False, top_level: bool = False
    ) -> tuple[Node, ...]:
        body: list[Node] = []
        while True:
            start = self.offset
            try:
                if self.at(closing, ""):
                    break
                first = self.peek()
                if self.recover:
                    start = first.start
                statement = self.statement(top_level=top_level)
                if (
                    directives
                    and isinstance(statement, ExpressionStatement)
                    and isinstance(statement.expression, Literal)
                    and isinstance(statement.expression.value, str)
                    and first.kind == "string"
                    and id(statement.expression) not in self.grouped
                ):
                    directive = first.text[1:-1]
                    statement = replace(statement, directive=directive)
                    if directive == "use strict":
                        if body and any(
                            item.legacy
                            for item in self.tokens
                            if body[0].span.start.offset <= item.start < first.start
                        ):
                            raise self.error("Legacy escape in strict directive prologue", first)
                        self.context = replace(self.context, strict=True)
                else:
                    directives = False
                body.append(statement)
            except ParseError as exc:
                if not self.recover:
                    raise
                self.diagnostics.append(exc.diagnostic)
                self.synchronize(start, closing, exc)
                body.append(self.node("Error", start, message=exc.diagnostic.message))
                directives = False
        return tuple(body)

    def synchronize(self, start: int, closing: str, exc: ParseError) -> None:
        while True:
            try:
                token = self.peek()
            except ParseError as lexical:
                self.offset = min(
                    len(self.source.text),
                    max(
                        self.offset + 1,
                        lexical.diagnostic.span.end.offset,
                    ),
                )
                self.end = self.offset
                self._look = None
                continue
            if token.kind == "eof" or token.text == closing:
                return
            if (
                token.start > start
                and (
                    token.line_break_before
                    or token.text
                    in {
                        "const",
                        "let",
                        "var",
                        "function",
                        "class",
                        "export",
                        "import",
                    }
                )
                and token.start >= exc.diagnostic.span.start.offset
            ):
                return
            try:
                self.take()
            except ParseError:
                continue
            if token.text == ";":
                return

    def block(self, *, directives: bool = False, scope_check: bool = True) -> BlockStatement:
        start = self.expect("{").start
        body = self.statements("}", directives=directives)
        self.expect("}")
        if scope_check:
            self.check_scope(body)
        return BlockStatement(self.source.span(start, self.end), body)

    def statement(
        self, *, top_level: bool = False, single: bool = False, case: bool = False
    ) -> Node:
        token = self.peek()
        start, word = token.start, token.text
        if word == "{":
            return self.block()
        if word in {";", "debugger"}:
            self.take()
            if word == "debugger":
                self.semi()
            return self.node("EmptyStatement" if word == ";" else "DebuggerStatement", start)
        let_expression = (
            single
            and word == "let"
            and (
                self.peek(1).text == "{"
                or self.peek(1).line_break_before
                and self.peek(1).text != "["
            )
        )
        if not let_expression and self.declaration():
            if word in {"using", "await"} and (case or top_level and self.mode == "script"):
                raise self.error("Resource declaration is not allowed in this statement list")
            if single and word != "var":
                raise self.error("Lexical declaration requires a statement list")
            result = self.variables()
            self.semi()
            return replace(result, span=self.source.span(start, self.end))
        if word == "function" or self.is_async_function():
            if single:
                raise self.error("Function declaration requires a statement list")
            return self.function(declaration=True)
        if word == "class":
            if single:
                raise self.error("Class declaration requires a statement list")
            return self.class_(declaration=True)
        if word == "export" or word == "import" and self.peek(1).text not in {"(", "."}:
            if self.mode != "module" or not top_level:
                raise self.error("Module declaration requires module top level")
            return self.import_() if word == "import" else self.export()
        if word in {"return", "throw", "break", "continue"}:
            return self.jump()
        if word == "if":
            self.take()
            test = self.parenthesized()
            consequent = self.statement(single=True)
            alternate = self.statement(single=True) if self.eat("else") else None
            return self.node(
                "IfStatement", start, test=test, consequent=consequent, alternate=alternate
            )
        if word in {"while", "do", "for"}:
            with self.scope(loop=self.context.loop + 1):
                return self.loop()
        if word == "switch":
            return self.switch()
        if word == "try":
            return self.try_()
        if word == "with":
            if self.context.strict:
                raise self.error("with is forbidden in strict code")
            self.take()
            obj = self.parenthesized()
            return self.node("WithStatement", start, object_=obj, body=self.statement(single=True))
        if token.kind == "identifier" and self.peek(1).text == ":":
            label = self.identifier(label=True)
            self.take()
            if any(name == label.name for name, _ in self.context.labels):
                raise self.error("Duplicate label", label)
            distance = 0
            while self.peek(distance).kind == "identifier" and self.peek(distance + 1).text == ":":
                distance += 2
            is_loop = self.peek(distance).text in {"for", "while", "do"}
            with self.scope(labels=(*self.context.labels, (label.name, is_loop))):
                body = self.statement(single=True)
            return self.node("LabeledStatement", start, label=label, body=body)
        expression = self.expression()
        self.semi()
        return ExpressionStatement(self.source.span(start, self.end), expression)

    def parenthesized(self) -> Node:
        self.expect("(")
        test = self.expression()
        self.expect(")")
        return test

    def jump(self) -> Node:
        token = self.take()
        word = token.text
        following = self.peek()
        separated = following.line_break_before or following.text in {";", "}", ""}
        if word == "return" and not self.context.function:
            raise self.error("return requires a function", token)
        if word == "throw" and separated:
            raise self.error("Expected an expression on the same line as throw")
        if word in {"break", "continue"}:
            label = None if separated else self.identifier(label=True)
            if label is not None:
                labels = dict(self.context.labels)
                if label.name not in labels or word == "continue" and not labels[label.name]:
                    raise self.error(f"Invalid {word} label", label)
            elif not (self.context.loop or word == "break" and self.context.switch):
                raise self.error(f"{word} requires an enclosing loop or switch", token)
            self.semi()
            return self.node(word.capitalize() + "Statement", token.start, label=label)
        argument = None if separated else self.expression()
        self.semi()
        return self.node(word.capitalize() + "Statement", token.start, argument=argument)

    def loop(self) -> Node:
        token = self.take()
        start = token.start
        if token.text == "while":
            test = self.parenthesized()
            return self.node("WhileStatement", start, test=test, body=self.statement(single=True))
        if token.text == "do":
            body = self.statement(single=True)
            self.expect("while")
            test = self.parenthesized()
            self.eat(";")
            return self.node("DoWhileStatement", start, body=body, test=test)
        await_ = bool(self.context.await_ and self.eat("await"))
        self.expect("(")
        if self.declaration(for_head=True):
            init = self.variables(for_head=True)
        else:
            init = None if self.at(";") else self.expression(allow_in=False)
        if self.at("in", "of"):
            word = self.take().text
            if await_ and word != "of":
                raise self.error("for await requires an of clause")
            if isinstance(init, VariableDeclaration):
                if len(init.declarations) != 1:
                    raise self.error("Expected a single declaration in loop head", init)
                declaration = init.declarations[0]
                if declaration.init is not None and (
                    self.context.strict
                    or word == "of"
                    or init.kind != "var"
                    or not isinstance(declaration.id, Identifier)
                ):
                    raise self.error("Unexpected initializer in loop head", declaration)
                if init.kind in {"using", "await using"} and word == "in":
                    raise self.error("Resource declarations require a for-of clause", init)
            elif init is not None:
                if (
                    word == "of"
                    and not await_
                    and isinstance(init, Identifier)
                    and self.source.text[init.span.start.offset : init.span.end.offset] == "async"
                    and id(init) not in self.grouped
                ):
                    raise self.error("Use parentheses around async as a for-of target", init)
                init = self.pattern(init)
            else:
                raise self.error("Expected a loop assignment target")
            right = self.assignment() if word == "of" else self.expression()
            self.expect(")")
            body = self.statement(single=True)
            self.check_loop_names(init, body)
            options = {"await_": await_} if word == "of" else {}
            return self.node(
                "ForOfStatement" if word == "of" else "ForInStatement",
                start,
                left=init,
                right=right,
                body=body,
                **options,
            )
        if await_:
            raise self.error("for await requires an of clause")
        if isinstance(init, VariableDeclaration):
            self.check_initializers(init)
        self.expect(";")
        test = None if self.at(";") else self.expression()
        self.expect(";")
        update = None if self.at(")") else self.expression()
        self.expect(")")
        body = self.statement(single=True)
        self.check_loop_names(init, body)
        return self.node("ForStatement", start, init=init, test=test, update=update, body=body)

    def check_loop_names(self, init: Node | None, body: Node) -> None:
        if not isinstance(init, VariableDeclaration) or init.kind == "var":
            return
        names = {
            name for declaration in init.declarations for name in self.bound_names(declaration.id)
        }
        for name, lexical, node in self.declarations((body,)):
            if not lexical and name in names:
                raise self.error(f"Duplicate loop binding {name!r}", node, "duplicate-binding")

    def switch(self) -> Node:
        start = self.expect("switch").start
        discriminant = self.parenthesized()
        self.expect("{")
        cases: list[Node] = []
        statements: list[Node] = []
        default = False
        with self.scope(switch=self.context.switch + 1):
            while not self.eat("}"):
                token = self.take()
                if token.text == "case":
                    test = self.expression()
                elif token.text == "default" and not default:
                    test = None
                    default = True
                else:
                    raise self.error("Expected case or a single default clause", token)
                self.expect(":")
                body: list[Node] = []
                while not self.at("case", "default", "}", ""):
                    body.append(self.statement(case=True))
                statements.extend(body)
                cases.append(
                    self.node("SwitchCase", token.start, test=test, consequent=tuple(body))
                )
        self.check_scope(tuple(statements))
        return self.node("SwitchStatement", start, discriminant=discriminant, cases=tuple(cases))

    def try_(self) -> Node:
        start = self.expect("try").start
        block = self.block()
        handler = finalizer = None
        if token := self.eat("catch"):
            param = None
            if self.eat("("):
                param = self.binding()
                self.check_bindings((param,))
                self.expect(")")
            body = self.block()
            if param is not None:
                self.check_scope(body.body, parameters=self.bound_names(param))
            handler = self.node("CatchClause", token.start, param=param, body=body)
        if self.eat("finally"):
            finalizer = self.block()
        if handler is None and finalizer is None:
            raise self.error("try requires catch or finally")
        return self.node("TryStatement", start, block=block, handler=handler, finalizer=finalizer)

    def expression(self, *, allow_in: bool = True) -> Node:
        first = self.assignment(allow_in=allow_in)
        if not self.eat(","):
            return first
        expressions = [first]
        while True:
            expressions.append(self.assignment(allow_in=allow_in))
            if not self.eat(","):
                return self.node(
                    "SequenceExpression", self.start(first), expressions=tuple(expressions)
                )

    def assignment(self, *, allow_in: bool = True) -> Node:
        token = self.peek()
        start = token.start
        if self.context.generator and self.eat("yield"):
            delegate = False
            argument = None
            if not self.peek().line_break_before and not self.at(";", ",", ")", "]", "}", ":", ""):
                delegate = bool(self.eat("*"))
                argument = self.assignment(allow_in=allow_in)
            return self.node("YieldExpression", start, argument=argument, delegate=delegate)
        if token.kind == "identifier" and self.peek(1).text == "=>":
            name = self.identifier(binding=True)
            return self.arrow(start, (name,), async_=False, allow_in=allow_in)
        if token.text == "async":
            following = self.peek(1)
            if (
                not following.line_break_before
                and following.kind == "identifier"
                and self.peek(2).text == "=>"
            ):
                self.take()
                name = self.identifier(binding=True)
                return self.arrow(start, (name,), async_=True, allow_in=allow_in)
        left = self.binary(1, allow_in=allow_in)
        if self.eat("?"):
            consequent = self.assignment()
            self.expect(":")
            alternate = self.assignment(allow_in=allow_in)
            left = self.node(
                "ConditionalExpression",
                start,
                test=left,
                consequent=consequent,
                alternate=alternate,
            )
        if self.peek().text in _ASSIGN:
            operator = self.take().text
            target = self.pattern(left) if operator == "=" else self.target(left)
            right = self.assignment(allow_in=allow_in)
            return AssignmentExpression(self.source.span(start, self.end), target, operator, right)
        return left

    def binary(self, minimum: int, *, allow_in: bool) -> Node:
        left = self.unary()
        while True:
            word = self.peek().text
            precedence = _PREC.get(word, 0)
            if precedence < minimum or word == "in" and not allow_in:
                break
            start = self.start(left)
            if (
                word == "**"
                and left.type in {"UnaryExpression", "AwaitExpression"}
                and id(left) not in self.grouped
            ):
                raise self.error("Exponentiation requires a parenthesized unary base", left)
            self.take()
            right = self.binary(precedence + (word != "**"), allow_in=allow_in)
            if word in _LOGICAL:
                for child in (left, right):
                    if (
                        isinstance(child, LogicalExpression)
                        and id(child) not in self.grouped
                        and ((word == "??") != (child.operator == "??"))
                    ):
                        raise self.error("Parenthesize the mix of ?? with && or ||", child)
                cls = LogicalExpression
            else:
                cls = BinaryExpression
            if isinstance(right, PrivateIdentifier):
                raise self.error("Private name cannot be a right operand", right)
            if right.type == "ArrowFunctionExpression" and id(right) not in self.grouped:
                raise self.error("Arrow function requires parentheses as a binary operand", right)
            if left.type == "ArrowFunctionExpression" and id(left) not in self.grouped:
                raise self.error("Arrow function requires parentheses as a binary operand", left)
            if isinstance(left, PrivateIdentifier) and word != "in":
                raise self.error("Private names on their own require an in expression", left)
            left = cls(self.source.span(start, self.end), left, word, right)
        return left

    def unary(self) -> Node:
        token = self.peek()
        start, word = token.start, token.text
        if word == "await" and self.context.await_:
            self.take()
            return self.node("AwaitExpression", start, argument=self.unary())
        if word in _UNARY | {"++", "--"}:
            self.take()
            argument = self.unary()
            if word in {"++", "--"}:
                return self.node(
                    "UpdateExpression",
                    start,
                    operator=word,
                    argument=self.target(argument),
                    prefix=True,
                )
            if word == "delete":
                target = (
                    argument.field("expression")
                    if isinstance(argument, SyntaxNode) and argument.type == "ChainExpression"
                    else argument
                )
                if isinstance(target, MemberExpression) and isinstance(
                    target.property, PrivateIdentifier
                ):
                    raise self.error("Cannot delete a private member", argument)
                if self.context.strict and isinstance(argument, Identifier):
                    raise self.error("Cannot delete an identifier in strict code", argument)
            return self.node(
                "UnaryExpression", start, operator=word, prefix=True, argument=argument
            )
        argument = self.left_hand_side()
        if self.at("++", "--") and not self.peek().line_break_before:
            return self.node(
                "UpdateExpression",
                start,
                operator=self.take().text,
                argument=self.target(argument),
                prefix=False,
            )
        return argument

    def left_hand_side(self, *, calls: bool = True) -> Node:
        expression = self.primary(calls=calls)
        start = self.start(expression)
        chain = False
        while True:
            word = self.peek().text
            optional = word == "?."
            if optional:
                if not calls or expression.type == "Super":
                    raise self.error("Optional chain is not allowed here")
                self.take()
                chain = True
                word = self.peek().text
            if word == "(" and calls:
                if expression.type == "Super" and not self.context.super_call:
                    raise self.error("super() requires a derived constructor", expression)
                arguments = self.arguments()
                expression = CallExpression(
                    self.source.span(start, self.end), expression, arguments, optional
                )
            elif word == "[":
                if expression.type == "Super" and not self.context.super_property:
                    raise self.error("super property requires a method context", expression)
                self.take()
                property_ = self.expression()
                self.expect("]")
                expression = MemberExpression(
                    self.source.span(start, self.end), expression, property_, True, optional
                )
            elif word == "." or optional and word not in {"(", "["}:
                if not optional:
                    self.take()
                if expression.type == "Super" and not self.context.super_property:
                    raise self.error("super property requires a method context", expression)
                property_ = self.property_identifier()
                if expression.type == "Super" and isinstance(property_, PrivateIdentifier):
                    raise self.error("super cannot reference a private name", property_)
                expression = MemberExpression(
                    self.source.span(start, self.end), expression, property_, False, optional
                )
            elif self.peek().kind in {"template", "template_head"}:
                if chain or expression.type == "Super":
                    raise self.error("Invalid tagged template target", expression)
                expression = self.node(
                    "TaggedTemplateExpression",
                    start,
                    tag=expression,
                    quasi=self.template(tagged=True),
                )
            else:
                break
        if expression.type == "Super":
            raise self.error("Expected a super member or call", expression)
        if chain:
            return self.node("ChainExpression", start, expression=expression)
        return expression

    def primary(self, *, calls: bool) -> Node:
        token = self.peek()
        start, word = token.start, token.text
        if token.kind in {"number", "bigint", "string"} or word in {"null", "true", "false"}:
            return self.literal()
        if word in {"/", "/="}:
            regexp = self.take("regexp")
            barrier = regexp.text.rindex("/")
            pattern, flags = regexp.text[1:barrier], regexp.text[barrier + 1 :]
            try:
                validate_regexp(pattern, flags)
            except ValueError as exc:
                raise self.error(str(exc), regexp, "invalid-regexp") from None
            return RegExpLiteral(regexp.span, None, regexp.text, pattern, flags)
        if token.kind in {"template", "template_head"}:
            return self.template(tagged=False)
        if word == "[":
            return self.array()
        if word == "{":
            return self.object()
        if word == "(":
            return self.cover()
        if word == "function" or self.is_async_function():
            return self.function(declaration=False)
        if word == "class":
            return self.class_(declaration=False)
        if word in {"this", "super"}:
            self.take()
            return self.node("ThisExpression" if word == "this" else "Super", start)
        if word == "new":
            keyword = self.take()
            if self.eat("."):
                if not self.context.new_target:
                    raise self.error("new.target requires a function or class context", keyword)
                return self.meta(keyword, "target")
            callee = self.left_hand_side(calls=False)
            arguments = self.arguments() if self.at("(") else ()
            return self.node("NewExpression", start, callee=callee, arguments=arguments)
        if word == "import":
            keyword = self.take()
            if self.eat("."):
                if self.mode != "module":
                    raise self.error("import.meta requires module mode", keyword)
                return self.meta(keyword, "meta")
            if not calls:
                raise self.error("Dynamic import cannot be a constructor", keyword)
            arguments = self.arguments()
            if not 1 <= len(arguments) <= 2 or any(
                arg.type == "SpreadElement" for arg in arguments
            ):
                raise self.error("import() takes one or two expressions", keyword)
            return self.node(
                "ImportExpression",
                start,
                source=arguments[0],
                options=arguments[1] if len(arguments) == 2 else None,
            )
        if token.kind == "private_identifier":
            if self.peek(1).text != "in":
                raise self.error("Expected in after private name", token)
            return self.property_identifier()
        if token.kind == "identifier":
            if (
                calls
                and word == "async"
                and self.peek(1).text == "("
                and not self.peek(1).line_break_before
            ):
                return self.cover(async_name=self.identifier())
            return self.identifier()
        raise self.error("Expected an expression")

    def meta(self, keyword: Token, property_name: str) -> Node:
        token = self.expect(property_name)
        return self.node(
            "MetaProperty",
            keyword.start,
            meta=Identifier(keyword.span, keyword.text),
            property=Identifier(token.span, token.text),
        )

    def literal(self) -> Literal:
        token = self.take()
        raw = token.text
        if token.kind == "string":
            return Literal(token.span, token.value, raw)
        if token.kind == "bigint":
            clean = raw[:-1].replace("_", "")
            return BigIntLiteral(token.span, None, raw, clean)
        if token.kind == "number":
            clean = raw.replace("_", "")
            if clean.lower().startswith(("0b", "0o", "0x")):
                integer = int(clean, 0)
                try:
                    value = float(integer) if integer > 2**53 else integer
                except OverflowError:
                    value = float("inf")
            elif token.legacy and all(char in "01234567" for char in clean):
                try:
                    value = float(int(clean, 8))
                except OverflowError:
                    value = float("inf")
            else:
                value = float(clean)
            return Literal(token.span, value, raw)
        return Literal(token.span, {"null": None, "true": True, "false": False}[raw], raw)

    def identifier(self, *, binding: bool = False, label: bool = False) -> Identifier:
        token = self.peek()
        name = token.value
        if token.kind != "identifier" or name is None:
            raise self.error("Expected an identifier", token)
        self.check_identifier(name, token, binding=binding)
        if self.context.class_initializer and name == "arguments" and not label:
            raise self.error("arguments is forbidden in a class initializer", token)
        self.take()
        return Identifier(token.span, name)

    def check_identifier(self, name: str, at: Token | Node, *, binding: bool = False) -> None:
        if (
            name in KEYWORDS
            or self.context.strict
            and name in STRICT_RESERVED
            or name == "await"
            and (self.context.await_ or self.mode == "module" or self.context.static_block)
            or name == "yield"
            and self.context.generator
            or binding
            and self.context.strict
            and name in {"eval", "arguments"}
        ):
            raise self.error(
                f"Invalid identifier {name!r} in this context", at, "reserved-identifier"
            )

    def property_identifier(self, *, declaration: bool = False) -> Identifier:
        token = self.peek()
        if token.kind not in {"identifier", "keyword", "private_identifier"}:
            raise self.error("Expected a property name", token)
        self.take()
        assert token.value is not None
        if token.kind != "private_identifier":
            return Identifier(token.span, token.value)
        name = PrivateIdentifier(token.span, token.value)
        if not declaration:
            if not self.private_names:
                raise self.error("Private name requires an enclosing class", name)
            self.private_names[-1][1].append(name)
        return name

    def arguments(self) -> tuple[Node, ...]:
        self.expect("(")
        items: list[Node] = []
        while not self.eat(")"):
            items.append(self.spread_or_assignment())
            if not self.eat(","):
                self.expect(")")
                break
        return tuple(items)

    def spread_or_assignment(self) -> Node:
        if token := self.eat("..."):
            return self.node("SpreadElement", token.start, argument=self.assignment())
        return self.assignment()

    def cover(self, async_name: Identifier | None = None) -> Node:
        start = self.expect("(").start
        items: list[Node] = []
        trailing = False
        while not self.at(")"):
            items.append(self.spread_or_assignment())
            trailing = bool(self.eat(","))
            if not trailing:
                break
        closing = self.expect(")")
        if self.at("=>"):
            if trailing and items[-1].type == "SpreadElement":
                raise self.error("Rest parameter cannot have a trailing comma", items[-1])
            if async_name is not None:
                self.check_async_cover(tuple(items))
            return self.arrow(
                start if async_name is None else async_name.span.start.offset,
                tuple(items),
                async_=async_name is not None,
            )
        if async_name is not None:
            return CallExpression(
                self.source.span(async_name.span.start.offset, self.end), async_name, tuple(items)
            )
        if not items or trailing or any(item.type == "SpreadElement" for item in items):
            raise self.error("Invalid parenthesized expression", closing)
        if len(items) == 1:
            result = items[0]
        else:
            result = SyntaxNode(
                self.source.span(items[0].span.start.offset, items[-1].span.end.offset),
                "SequenceExpression",
                (("expressions", tuple(items)),),
            )
        self.grouped[id(result)] = result, start
        return result

    def array(self) -> Node:
        start = self.expect("[").start
        items: list[Node | None] = []
        trailing_spread = False
        while not self.eat("]"):
            if self.eat(","):
                items.append(None)
                continue
            item = self.spread_or_assignment()
            items.append(item)
            comma = self.eat(",")
            if not comma:
                self.expect("]")
                break
            trailing_spread = item.type == "SpreadElement" and self.at("]")
        kind = "ArrayExpression"
        result = self.node(kind, start, elements=tuple(items))
        if trailing_spread:
            self.trailing_rest[id(result)] = result
        return result

    def template(self, *, tagged: bool) -> Node:
        first = part = self.take()
        elements: list[Node] = []
        expressions: list[Node] = []
        while True:
            tail = part.kind in {"template", "template_tail"}
            if part.value is None and not tagged:
                raise self.error("Invalid escape in an untagged template", part)
            begin, end = part.start + 1, part.end - (1 if tail else 2)
            raw = self.source.text[begin:end].replace("\r\n", "\n").replace("\r", "\n")
            elements.append(
                SyntaxNode(
                    self.source.span(begin, end),
                    "TemplateElement",
                    (("raw", raw), ("cooked", part.value), ("tail", tail)),
                )
            )
            if tail:
                break
            expressions.append(self.expression())
            if not self.at("}"):
                raise self.error("Expected a template substitution terminator")
            part = self.take("template_tail")
        return self.node(
            "TemplateLiteral", first.start, quasis=tuple(elements), expressions=tuple(expressions)
        )

    def declaration(self, *, for_head: bool = False) -> bool:
        word = self.peek().text
        if word in {"const", "var"}:
            return True
        if word == "let":
            next_ = self.peek(1)
            return next_.kind == "identifier" or next_.text in {"[", "{"}
        if word == "await" and self.context.await_:
            using = self.peek(1)
            if using.text != "using" or using.line_break_before:
                return False
            distance = 2
        elif word == "using":
            distance = 1
        else:
            return False
        next_ = self.peek(distance)
        if next_.kind != "identifier" or next_.line_break_before:
            return False
        if for_head and next_.text == "of":
            return self.peek(distance + 1).text in {"of", "="}
        return True

    def variables(self, *, for_head: bool = False) -> VariableDeclaration:
        first = self.take()
        kind = first.text
        if kind == "await":
            self.expect("using")
            kind = "await using"
        declarations: list[VariableDeclarator] = []
        while True:
            start = self.peek().start
            binding = self.binding()
            if kind in {"let", "const", "using", "await using"} and "let" in self.bound_names(
                binding
            ):
                raise self.error("Invalid lexical binding named let", binding)
            if kind in {"using", "await using"} and not isinstance(binding, Identifier):
                raise self.error("Resource declaration requires an identifier", binding)
            init = self.assignment(allow_in=not for_head) if self.eat("=") else None
            declarations.append(
                VariableDeclarator(self.source.span(start, self.end), binding, init)
            )
            if not self.eat(","):
                break
        result = VariableDeclaration(
            self.source.span(first.start, self.end), tuple(declarations), kind
        )
        if kind != "var":
            self.check_bindings(tuple(item.id for item in declarations))
        if not for_head:
            self.check_initializers(result)
        return result

    def check_initializers(self, node: VariableDeclaration) -> None:
        for item in node.declarations:
            if item.init is None and (
                node.kind in {"const", "using", "await using"}
                or not isinstance(item.id, Identifier)
            ):
                raise self.error("Declaration requires an initializer", item, "missing-initializer")

    def target(self, node: Node, *, binding: bool = False) -> Node:
        if isinstance(node, Identifier) and not isinstance(node, PrivateIdentifier):
            self.check_identifier(node.name, node, binding=True)
            return node
        if not binding and isinstance(node, MemberExpression):
            return node
        raise self.error("Invalid assignment target", node, "invalid-target")

    def binding(self) -> Node:
        if self.at("["):
            return self.pattern(self.array(), binding=True)
        if self.at("{"):
            return self.pattern(self.object(), binding=True)
        return self.identifier(binding=True)

    def pattern(
        self, node: Node, *, binding: bool = False, default: bool = False, rest: bool = False
    ) -> Node:
        if id(node) in self.grouped and (
            binding or node.type in {"ArrayExpression", "ObjectExpression"}
        ):
            raise self.error("Invalid parenthesized pattern", node)
        if isinstance(node, AssignmentExpression) and default and node.operator == "=":
            return SyntaxNode(
                node.span,
                "AssignmentPattern",
                (
                    ("left", self.pattern(node.left, binding=binding)),
                    ("right", node.right),
                ),
            )
        if not isinstance(node, SyntaxNode):
            return self.target(node, binding=binding)
        if node.type in {"ArrayPattern", "ObjectPattern"}:
            if binding:
                for name in self.bound_names(node):
                    self.check_identifier(name, node, binding=True)
                self.check_pattern_bindings(node)
            return node
        if node.type == "SpreadElement" and rest:
            arg = node.field("argument")
            assert isinstance(arg, Node)
            return SyntaxNode(
                node.span, "RestElement", (("argument", self.pattern(arg, binding=binding)),)
            )
        if node.type == "ArrayExpression":
            items = node.field("elements")
            assert isinstance(items, tuple)
            if id(node) in self.trailing_rest:
                raise self.error("Rest element cannot have a trailing comma", node)
            return SyntaxNode(
                node.span,
                "ArrayPattern",
                (
                    (
                        "elements",
                        tuple(
                            self.pattern(
                                item, binding=binding, default=True, rest=index == len(items) - 1
                            )
                            if item is not None
                            else None
                            for index, item in enumerate(items)
                        ),
                    ),
                ),
            )
        if node.type == "ObjectExpression":
            properties = node.field("properties")
            assert isinstance(properties, tuple)
            if id(node) in self.trailing_rest:
                raise self.error("Rest property cannot have a trailing comma", node)
            converted: list[Node] = []
            for index, item in enumerate(properties):
                assert isinstance(item, SyntaxNode)
                if item.type == "SpreadElement" and index == len(properties) - 1:
                    arg = item.field("argument")
                    assert isinstance(arg, Node)
                    converted.append(
                        SyntaxNode(
                            item.span,
                            "RestElement",
                            (("argument", self.target(arg, binding=binding)),),
                        )
                    )
                    continue
                if item.type != "Property" or item.field("method") or item.field("kind") != "init":
                    raise self.error("Invalid destructuring property", item)
                value = item.field("value")
                assert isinstance(value, Node)
                converted.append(
                    item.with_fields(value=self.pattern(value, binding=binding, default=True))
                )
            return SyntaxNode(node.span, "ObjectPattern", (("properties", tuple(converted)),))
        if node.type == "AssignmentPattern" and default:
            left = node.field("left")
            assert isinstance(left, Node)
            return node.with_fields(left=self.pattern(left, binding=binding))
        return self.target(node, binding=binding)

    def property_key(self, *, private: bool = False) -> tuple[Node, bool]:
        if self.eat("["):
            key = self.assignment()
            self.expect("]")
            return key, True
        if self.peek().kind in {"string", "number", "bigint"}:
            return self.literal(), False
        if self.peek().kind == "private_identifier" and not private:
            raise self.error("Private names cannot be object keys")
        return self.property_identifier(declaration=private), False

    def method_key(self, *, private: bool = False) -> tuple[Node, bool, bool, bool, str]:
        generator = bool(self.eat("*"))
        async_ = False
        kind = "init"
        key, computed = self.property_key(private=private)
        if not generator and not computed and isinstance(key, Identifier):
            word = self.source.text[key.span.start.offset : key.span.end.offset]
            next_ = self.peek()
            if (
                word == "async"
                and not next_.line_break_before
                and (
                    next_.text in {"*", "["}
                    or next_.kind
                    in {
                        "identifier",
                        "keyword",
                        "string",
                        "number",
                        "bigint",
                        "private_identifier",
                    }
                )
            ):
                async_ = True
                generator = bool(self.eat("*"))
                key, computed = self.property_key(private=private)
            elif (
                word in {"get", "set"}
                and (
                    next_.text == "["
                    or next_.kind
                    in {
                        "identifier",
                        "keyword",
                        "string",
                        "number",
                        "bigint",
                        "private_identifier",
                    }
                )
                and (not private or not next_.line_break_before)
            ):
                kind = word
                key, computed = self.property_key(private=private)
        return key, computed, async_, generator, kind

    def object(self) -> Node:
        start = self.expect("{").start
        properties: list[Node] = []
        trailing_spread = False
        while not self.eat("}"):
            if spread := self.eat("..."):
                item = self.node("SpreadElement", spread.start, argument=self.assignment())
            else:
                item = self.object_property()
            properties.append(item)
            if not self.eat(","):
                self.expect("}")
                break
            trailing_spread = item.type == "SpreadElement" and self.at("}")
        result = self.node("ObjectExpression", start, properties=tuple(properties))
        if trailing_spread:
            self.trailing_rest[id(result)] = result
        return result

    def object_property(self) -> Node:
        start = self.peek().start
        key, computed, async_, generator, kind = self.method_key()
        shorthand = method = False
        if self.at("(") or async_ or generator or kind != "init":
            value: Node = self.method(async_=async_, generator=generator, kind=kind)
            method = kind == "init"
        elif self.eat(":"):
            value = self.assignment()
        else:
            if computed or not isinstance(key, Identifier):
                raise self.error("Expected a property value")
            self.check_identifier(key.name, key)
            if self.context.class_initializer and key.name == "arguments":
                raise self.error("arguments is forbidden in a class initializer", key)
            shorthand = True
            value = replace(key)
            if self.eat("="):
                value = self.node("AssignmentPattern", start, left=value, right=self.assignment())
        return self.node(
            "Property",
            start,
            key=key,
            value=value,
            kind=kind,
            method=method,
            shorthand=shorthand,
            computed=computed,
        )

    def is_async_function(self) -> bool:
        if not self.at("async"):
            return False
        next_ = self.peek(1)
        return next_.text == "function" and not next_.line_break_before

    @contextmanager
    def function_scope(
        self,
        *,
        async_: bool,
        generator: bool = False,
        arrow: bool = False,
        home: bool = False,
        constructor: bool = False,
        body: bool = True,
    ) -> Iterator[None]:
        outer = self.context
        with self.scope(
            await_=async_,
            generator=generator,
            function=body,
            new_target=outer.new_target if arrow else True,
            super_property=outer.super_property if arrow else home,
            super_call=outer.super_call if arrow else constructor,
            static_block=False,
            class_initializer=outer.class_initializer if arrow else False,
            loop=0,
            switch=0,
            labels=(),
        ):
            yield

    def function(self, *, declaration: bool, anonymous: bool = False) -> Node:
        start = self.peek().start
        async_ = bool(self.eat("async"))
        self.expect("function")
        generator = bool(self.eat("*"))
        name = None
        if declaration and not anonymous or not self.at("("):
            if declaration:
                name = self.identifier(binding=True)
            else:
                with self.scope(await_=async_, generator=generator, static_block=False):
                    name = self.identifier(binding=True)
        with self.function_scope(async_=async_, generator=generator):
            params, body = self.function_parts(unique=async_ or generator, name=name)
        cls = FunctionDeclaration if declaration else FunctionExpression
        return cls(self.source.span(start, self.end), name, params, body, async_, generator)

    def method(
        self, *, async_: bool, generator: bool, kind: str, constructor: bool = False
    ) -> FunctionExpression:
        start = self.peek().start
        with self.function_scope(
            async_=async_, generator=generator, home=True, constructor=constructor
        ):
            params, body = self.function_parts(unique=True)
        if (
            kind == "get"
            and params
            or kind == "set"
            and (len(params) != 1 or params[0].type == "RestElement")
        ):
            raise self.error("Invalid accessor parameter list", body)
        return FunctionExpression(
            self.source.span(start, self.end), None, params, body, async_, generator
        )

    def function_parts(
        self, *, unique: bool, name: Identifier | None = None
    ) -> tuple[tuple[Node, ...], BlockStatement]:
        start = self.expect("(")
        params: list[Node] = []
        while not self.eat(")"):
            if rest := self.eat("..."):
                params.append(self.node("RestElement", rest.start, argument=self.binding()))
                self.expect(")")
                break
            binding = self.binding()
            if self.eat("="):
                binding = self.node(
                    "AssignmentPattern",
                    binding.span.start.offset,
                    left=binding,
                    right=self.assignment(),
                )
            params.append(binding)
            if not self.eat(","):
                self.expect(")")
                break
        self.check_parameter_expressions(tuple(params))
        body = self.block(directives=True, scope_check=False)
        self.validate_function(tuple(params), body, unique=unique, at=start, name=name)
        return tuple(params), body

    def arrow(
        self, start: int, items: tuple[Node, ...], *, async_: bool, allow_in: bool = True
    ) -> Node:
        if self.peek().line_break_before:
            raise self.error("Line terminator before arrow")
        self.expect("=>")
        outer = self.context
        with self.function_scope(async_=async_, arrow=True):
            params = tuple(
                self.pattern(item, binding=True, default=True, rest=index == len(items) - 1)
                for index, item in enumerate(items)
            )
            if outer.generator and any("yield" in self.bound_names(param) for param in params):
                raise self.error(
                    "yield is forbidden as an arrow parameter in a generator", params[0]
                )
            if outer.await_ and any("await" in self.bound_names(param) for param in params):
                raise self.error(
                    "await is forbidden as an arrow parameter in async code", params[0]
                )
            self.check_parameter_expressions(params)
            if self.at("{"):
                body = self.block(directives=True, scope_check=False)
                self.validate_function(params, body, unique=True, at=body)
            else:
                self.check_bindings(params)
                body = self.assignment(allow_in=allow_in)
        return ArrowFunctionExpression(
            self.source.span(start, self.end),
            None,
            params,
            body,
            async_,
            False,
            not isinstance(body, BlockStatement),
        )

    def class_(self, *, declaration: bool, anonymous: bool = False) -> Node:
        start = self.expect("class").start
        with self.scope(strict=True):
            name = None if self.at("{", "extends") else self.identifier(binding=True)
            if name is None and declaration and not anonymous:
                raise self.error("Class declaration requires a name")
            parent = self.left_hand_side() if self.eat("extends") else None
            if (
                parent is not None
                and parent.type == "ArrowFunctionExpression"
                and id(parent) not in self.grouped
            ):
                raise self.error("Class heritage requires a parenthesized arrow function", parent)
            body_start = self.expect("{").start
            members: list[Node] = []
            private: dict[str, str] = {}
            references: list[PrivateIdentifier] = []
            self.private_names.append((private, references))
            has_constructor = False
            try:
                while not self.eat("}"):
                    if self.eat(";"):
                        continue
                    member = self.class_member(derived=parent is not None, private=private)
                    if member.type == "MethodDefinition" and member.field("kind") == "constructor":
                        if has_constructor:
                            raise self.error("Duplicate class constructor", member)
                        has_constructor = True
                    members.append(member)
            finally:
                self.private_names.pop()
            for reference in references:
                if reference.name not in private:
                    if not self.private_names:
                        raise self.error(f"Undeclared private name #{reference.name}", reference)
                    self.private_names[-1][1].append(reference)
            body = self.node("ClassBody", body_start, body=tuple(members))
        return self.node(
            "ClassDeclaration" if declaration else "ClassExpression",
            start,
            id=name,
            super_class=parent,
            body=body,
        )

    def class_member(self, *, derived: bool, private: dict[str, str]) -> SyntaxNode:
        start = self.peek().start
        static = self.at("static") and self.peek(1).text not in {"(", "=", ";", "}"}
        if static:
            self.take()
            if self.at("{"):
                with self.scope(
                    static_block=True,
                    class_initializer=True,
                    function=False,
                    await_=False,
                    generator=False,
                    loop=0,
                    switch=0,
                    labels=(),
                    new_target=True,
                    super_property=True,
                    super_call=False,
                ):
                    block = self.block()
                return self.node("StaticBlock", start, body=block.body)
        key, computed, async_, generator, kind = self.method_key(private=True)
        name = None if computed else self.key_name(key)
        method = self.at("(") or async_ or generator or kind != "init"
        if name == "constructor" and (
            isinstance(key, PrivateIdentifier)
            or not method
            or not static
            and (async_ or generator or kind != "init")
        ):
            raise self.error("Invalid class constructor declaration", key)
        if not isinstance(key, PrivateIdentifier) and static and name == "prototype":
            raise self.error("Static class member cannot be named prototype", key)
        if isinstance(key, PrivateIdentifier):
            shape = f"{static}:{kind}"
            existing = private.get(key.name)
            if existing is not None and {existing, shape} != {f"{static}:get", f"{static}:set"}:
                raise self.error("Duplicate private name", key)
            private[key.name] = shape if existing is None else "accessors"
        constructor = name == "constructor" and not static
        if method:
            value = self.method(
                async_=async_, generator=generator, kind=kind, constructor=constructor and derived
            )
            if kind == "init":
                kind = "constructor" if constructor else "method"
            return self.node(
                "MethodDefinition",
                start,
                key=key,
                value=value,
                kind=kind,
                computed=computed,
                static=static,
            )
        value = None
        if self.eat("="):
            with self.scope(
                await_=False,
                generator=False,
                new_target=True,
                super_property=True,
                super_call=False,
                class_initializer=True,
            ):
                value = self.assignment()
        self.semi()
        return self.node(
            "PropertyDefinition", start, key=key, value=value, computed=computed, static=static
        )

    @staticmethod
    def key_name(key: Node) -> str | None:
        if isinstance(key, Identifier):
            return key.name
        if isinstance(key, Literal) and isinstance(key.value, str):
            return key.value
        return None

    def module_name(self) -> Node:
        if self.peek().kind == "string":
            name = self.literal()
            assert isinstance(name.value, str)
            if any(0xD800 <= ord(char) <= 0xDFFF for char in name.value):
                raise self.error("Module export name contains an unpaired surrogate", name)
            return name
        if self.peek().kind == "private_identifier":
            raise self.error("Private name cannot be a module export name")
        return self.property_identifier()

    def module_source(self) -> Literal:
        if self.peek().kind != "string":
            raise self.error("Expected a module specifier string")
        return self.literal()

    def attributes(self) -> tuple[Node, ...]:
        if not self.eat("with"):
            return ()
        self.expect("{")
        result: list[Node] = []
        names: set[str] = set()
        while not self.eat("}"):
            start = self.peek().start
            key = self.module_name()
            name = self.key_name(key)
            assert name is not None
            if name in names:
                raise self.error("Duplicate import attribute", key)
            names.add(name)
            self.expect(":")
            result.append(self.node("ImportAttribute", start, key=key, value=self.module_source()))
            if not self.eat(","):
                self.expect("}")
                break
        return tuple(result)

    def import_(self) -> Node:
        start = self.expect("import").start
        specifiers: list[Node] = []
        if self.peek().kind != "string":
            if not self.at("*", "{"):
                local = self.identifier(binding=True)
                specifiers.append(
                    self.node("ImportDefaultSpecifier", local.span.start.offset, local=local)
                )
                if not self.eat(","):
                    self.expect("from")
                    source = self.module_source()
                    attributes = self.attributes()
                    self.semi()
                    return self.node(
                        "ImportDeclaration",
                        start,
                        source=source,
                        specifiers=tuple(specifiers),
                        attributes=attributes,
                    )
            if star := self.eat("*"):
                self.expect("as")
                specifiers.append(
                    self.node(
                        "ImportNamespaceSpecifier", star.start, local=self.identifier(binding=True)
                    )
                )
            else:
                self.expect("{")
                while not self.eat("}"):
                    imported = self.module_name()
                    if self.eat("as"):
                        local = self.identifier(binding=True)
                    elif isinstance(imported, Identifier):
                        self.check_identifier(imported.name, imported, binding=True)
                        local = replace(imported)
                    else:
                        raise self.error("Expected an alias for a string import name", imported)
                    specifiers.append(
                        self.node(
                            "ImportSpecifier",
                            imported.span.start.offset,
                            imported=imported,
                            local=local,
                        )
                    )
                    if not self.eat(","):
                        self.expect("}")
                        break
            self.expect("from")
        source = self.module_source()
        attributes = self.attributes()
        self.semi()
        return self.node(
            "ImportDeclaration",
            start,
            source=source,
            specifiers=tuple(specifiers),
            attributes=attributes,
        )

    def export(self) -> Node:
        start = self.expect("export").start
        if self.eat("default"):
            if self.at("function") or self.is_async_function():
                declaration = self.function(declaration=True, anonymous=True)
            elif self.at("class"):
                declaration = self.class_(declaration=True, anonymous=True)
            else:
                declaration = self.assignment()
                self.semi()
            return self.node("ExportDefaultDeclaration", start, declaration=declaration)
        if self.eat("*"):
            exported = self.module_name() if self.eat("as") else None
            self.expect("from")
            source = self.module_source()
            attributes = self.attributes()
            self.semi()
            return self.node(
                "ExportAllDeclaration",
                start,
                source=source,
                exported=exported,
                attributes=attributes,
            )
        declaration = source = None
        attributes: tuple[Node, ...] = ()
        specifiers: list[Node] = []
        if self.eat("{"):
            while not self.eat("}"):
                local = self.module_name()
                exported = self.module_name() if self.eat("as") else replace(local)
                specifiers.append(
                    self.node(
                        "ExportSpecifier", local.span.start.offset, local=local, exported=exported
                    )
                )
                if not self.eat(","):
                    self.expect("}")
                    break
            if self.eat("from"):
                source = self.module_source()
                attributes = self.attributes()
            self.semi()
        elif self.at("var", "let", "const", "class", "function") or self.is_async_function():
            declaration = self.statement()
        else:
            raise self.error("Expected an export declaration")
        return self.node(
            "ExportNamedDeclaration",
            start,
            declaration=declaration,
            specifiers=tuple(specifiers),
            source=source,
            attributes=attributes,
        )

    @staticmethod
    def bound_names(node: Node) -> tuple[str, ...]:
        if isinstance(node, Identifier):
            return (node.name,)
        if not isinstance(node, SyntaxNode):
            return ()
        keys = {
            "AssignmentPattern": "left",
            "RestElement": "argument",
            "Property": "value",
            "ArrayPattern": "elements",
            "ObjectPattern": "properties",
        }
        key = keys.get(node.type)
        if key is None:
            return ()
        value = node.field(key)
        if isinstance(value, Node):
            return Parser.bound_names(value)
        if isinstance(value, tuple):
            return tuple(
                name for item in value if item is not None for name in Parser.bound_names(item)
            )
        return ()

    def check_pattern_bindings(self, node: Node) -> None:
        pending = [node]
        while pending:
            part = pending.pop()
            if isinstance(part, MemberExpression):
                raise self.error("Binding pattern requires an identifier", part)
            if isinstance(part, SyntaxNode):
                key = {
                    "AssignmentPattern": "left",
                    "RestElement": "argument",
                    "Property": "value",
                    "ArrayPattern": "elements",
                    "ObjectPattern": "properties",
                }.get(part.type)
                if key:
                    value = part.field(key)
                    if isinstance(value, Node):
                        pending.append(value)
                    elif isinstance(value, tuple):
                        pending.extend(item for item in value if item is not None)

    def check_bindings(self, nodes: tuple[Node, ...]) -> None:
        seen: set[str] = set()
        for node in nodes:
            for name in self.bound_names(node):
                self.check_identifier(name, node, binding=True)
                if name in seen:
                    raise self.error(f"Duplicate binding {name!r}", node, "duplicate-binding")
                seen.add(name)

    def check_async_cover(self, items: tuple[Node, ...]) -> None:
        pending = list(items)
        while pending:
            node = pending.pop()
            if isinstance(node, Identifier) and node.name == "await":
                raise self.error("await is forbidden in async arrow parameters", node)
            if isinstance(node, MemberExpression) and not node.computed:
                pending.append(node.object)
            elif (
                isinstance(node, SyntaxNode)
                and node.type == "Property"
                and not node.field("computed")
            ):
                pending.append(node.children[-1])
            elif node.type not in {"ClassExpression", "FunctionExpression", "FunctionDeclaration"}:
                pending.extend(node.children)

    def check_parameter_expressions(self, params: tuple[Node, ...]) -> None:
        pending = list(params)
        while pending:
            node = pending.pop()
            if node.type in {"AwaitExpression", "YieldExpression"}:
                raise self.error("await or yield is forbidden in a parameter initializer", node)
            if node.type not in {
                "FunctionExpression",
                "ArrowFunctionExpression",
                "FunctionDeclaration",
                "ClassExpression",
            }:
                pending.extend(node.children)

    def validate_function(
        self,
        params: tuple[Node, ...],
        body: BlockStatement,
        *,
        unique: bool,
        at: Token | Node,
        name: Identifier | None = None,
    ) -> None:
        simple = all(isinstance(param, Identifier) for param in params)
        names = tuple(name for param in params for name in self.bound_names(param))
        explicit_strict = any(
            isinstance(item, ExpressionStatement) and item.directive == "use strict"
            for item in body.body
        )
        if explicit_strict and not simple:
            raise self.error("Non-simple parameters cannot be used with a use strict directive", at)
        if name is not None:
            with self.scope(await_=False, generator=False, static_block=False):
                self.check_identifier(name.name, name, binding=True)
        if unique or self.context.strict or not simple:
            self.check_bindings(params)
        if explicit_strict:
            for token in self.tokens:
                if (
                    token.start < body.span.start.offset
                    and token.start >= at.span.start.offset
                    and token.legacy
                ):
                    raise self.error("Legacy literal or escape in strict parameter list", token)
        self.check_scope(body.body, parameters=names, function=True)

    def declarations(
        self, statements: tuple[Node, ...], *, module: bool = False, function: bool = False
    ) -> Iterator[tuple[str, bool, Node]]:
        for node in statements:
            while isinstance(node, SyntaxNode) and node.type in {
                "ExportNamedDeclaration",
                "ExportDefaultDeclaration",
            }:
                value = node.field("declaration")
                if not isinstance(value, Node):
                    break
                node = value
            if isinstance(node, VariableDeclaration) and node.kind != "var":
                for declaration in node.declarations:
                    for name in self.bound_names(declaration.id):
                        yield name, True, declaration
            elif isinstance(node, FunctionDeclaration) and node.id is not None:
                yield node.id.name, module or not function, node
            elif isinstance(node, SyntaxNode) and node.type == "ClassDeclaration":
                id_ = node.field("id")
                if isinstance(id_, Identifier):
                    yield id_.name, True, node
            elif isinstance(node, SyntaxNode) and node.type == "ImportDeclaration":
                specifiers = node.field("specifiers")
                assert isinstance(specifiers, tuple)
                for specifier in specifiers:
                    assert isinstance(specifier, SyntaxNode)
                    local = specifier.field("local")
                    assert isinstance(local, Identifier)
                    yield local.name, True, local
        pending = list(reversed(statements))
        while pending:
            node = pending.pop()
            if isinstance(node, VariableDeclaration) and node.kind == "var":
                for declaration in node.declarations:
                    for name in self.bound_names(declaration.id):
                        yield name, False, declaration
            elif node.type not in {
                "FunctionDeclaration",
                "FunctionExpression",
                "ArrowFunctionExpression",
                "ClassDeclaration",
                "ClassExpression",
                "StaticBlock",
            }:
                pending.extend(reversed(node.children))

    def check_scope(
        self,
        statements: tuple[Node, ...],
        *,
        module: bool = False,
        parameters: tuple[str, ...] = (),
        function: bool = False,
    ) -> None:
        lexical: set[str] = set()
        var = set(parameters)
        for name, is_lexical, node in self.declarations(
            statements, module=module, function=function
        ):
            if name in lexical or is_lexical and name in var:
                raise self.error(f"Duplicate binding {name!r}", node, "duplicate-binding")
            (lexical if is_lexical else var).add(name)

    def check_exports(self, program: Program) -> None:
        local_names = {name for name, _, _ in self.declarations(program.body, module=True)}
        exported: set[str] = set()
        for statement in program.body:
            if not isinstance(statement, SyntaxNode):
                continue
            names: list[str] = []
            if statement.type == "ExportDefaultDeclaration":
                names.append("default")
            elif statement.type == "ExportAllDeclaration":
                export = statement.field("exported")
                if isinstance(export, Node):
                    name = self.key_name(export)
                    assert name is not None
                    names.append(name)
            elif statement.type == "ExportNamedDeclaration":
                names.extend(name for name, _, _ in self.declarations((statement,), module=True))
                specifiers = statement.field("specifiers")
                assert isinstance(specifiers, tuple)
                for item in specifiers:
                    assert isinstance(item, SyntaxNode)
                    local, export = item.field("local"), item.field("exported")
                    assert isinstance(local, Node) and isinstance(export, Node)
                    if statement.field("source") is None and (
                        not isinstance(local, Identifier) or local.name not in local_names
                    ):
                        raise self.error("Export refers to an undeclared local binding", local)
                    name = self.key_name(export)
                    assert name is not None
                    names.append(name)
            for name in names:
                if name in exported:
                    raise self.error(f"Duplicate export {name!r}", statement, "duplicate-export")
                exported.add(name)

    def check_cover(self, root: Node) -> None:
        pending = [(root, False)]
        while pending:
            node, pattern = pending.pop()
            if node.type == "ObjectPattern" or node.type == "ArrayPattern":
                pending.extend((child, True) for child in node.children)
            elif node.type == "AssignmentPattern" and isinstance(node, SyntaxNode):
                left, right = node.children
                pending.extend(((left, pattern), (right, False)))
            elif node.type == "Property" and isinstance(node, SyntaxNode):
                key, value = node.children
                if node.field("shorthand") and value.type == "AssignmentPattern" and not pattern:
                    raise self.error("Shorthand property initializer requires a pattern", value)
                pending.extend(((key, False), (value, pattern)))
            else:
                if node.type == "ObjectExpression" and isinstance(node, SyntaxNode):
                    count = 0
                    for prop in node.children:
                        if (
                            isinstance(prop, SyntaxNode)
                            and prop.type == "Property"
                            and not prop.field("computed")
                            and not prop.field("shorthand")
                            and not prop.field("method")
                            and prop.field("kind") == "init"
                            and self.key_name(prop.children[0]) == "__proto__"
                        ):
                            count += 1
                    if count > 1:
                        raise self.error("Duplicate __proto__ setter", node)
                pending.extend((child, False) for child in node.children)
