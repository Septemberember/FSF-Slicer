class FSFToolError(Exception):
    pass


class JavaParseError(FSFToolError):
    pass


class UnsupportedJavaError(FSFToolError):
    pass


class FSFValidationError(FSFToolError):
    pass


class ExpressionError(FSFToolError):
    pass
