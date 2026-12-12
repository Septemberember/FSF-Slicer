import javalang
from javalang import tree
from javalang.parser import JavaSyntaxError
from javalang.tokenizer import BasicType, Identifier, Operator


def walk_nodes(root):
    stack = [root]
    while stack:
        item = stack.pop()
        if isinstance(item, javalang.ast.Node):
            yield item
            stack.extend(reversed(item.children))
        elif isinstance(item, (list, tuple)):
            stack.extend(reversed(item))


class JavaParser(javalang.parser.Parser):
    def _can_start_cast(self):
        first = self.tokens.look(1)
        if isinstance(first, BasicType):
            return True
        return isinstance(first, Identifier) and self.tokens.look(2).value in {")", ".", "<", "["}

    def parse_expression_3(self):
        prefixes = []
        while self.tokens.look().value in Operator.PREFIX:
            prefixes.append(self.tokens.next().value)
        parenthesized = self.tokens.look().value == "("
        if parenthesized:
            if not hasattr(self, "_has_lambda"):
                self._has_lambda = any(token.value == "->" for token in self.tokens.list)
        if parenthesized and self._has_lambda:
            try:
                with self.tokens:
                    expression = self.parse_lambda_expression()
                    if expression:
                        if prefixes:
                            self.illegal("Unary operator on a lambda")
                        return expression
            except JavaSyntaxError:
                pass
        if parenthesized and self._can_start_cast():
            try:
                with self.tokens:
                    self.accept("(")
                    target = self.parse_type()
                    self.accept(")")
                    if (
                        not isinstance(target, tree.BasicType) or target.dimensions
                    ) and self.tokens.look().value in {"+", "-", "++", "--"}:
                        self.illegal("A reference cast requires a non-additive unary expression")
                    expression = self.parse_expression_3()
                    cast = tree.Cast(type=target, expression=expression)
                    cast.prefix_operators = prefixes
                    cast.postfix_operators = []
                    cast.selectors = []
                    return cast
            except JavaSyntaxError:
                pass
        primary = self.parse_primary()
        primary.prefix_operators = prefixes + (getattr(primary, "prefix_operators", None) or [])
        primary.selectors = list(getattr(primary, "selectors", None) or [])
        primary.postfix_operators = list(getattr(primary, "postfix_operators", None) or [])
        while self.tokens.look().value in {"[", "."}:
            token = self.tokens.look()
            selector = self.parse_selector()
            selector._position = token.position
            primary.selectors.append(selector)
        while self.tokens.look().value in Operator.POSTFIX:
            primary.postfix_operators.append(self.tokens.next().value)
        return primary


def parse_compilation_unit(source, *, tokens=None):
    if tokens is None:
        tokens = javalang.tokenizer.tokenize(source)
    return JavaParser(tokens).parse()
