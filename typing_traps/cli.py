"""Scan Python for typing mistakes that nothing complains about.

Annotations feel like documentation with a compiler attached,
which is why the failures are so quiet. ``x: int = "three"``
stores the string; nothing at runtime ever checks. ``def
f(retries: int = None)`` promises an int and defaults to None,
and the first caller who omits the argument finds out deep in
some arithmetic. ``isinstance(x, list[int])`` looks like the
natural spelling and raises ``TypeError`` the first time that
branch runs. A ``Protocol`` without ``@runtime_checkable``
works perfectly in mypy and raises on the ``isinstance`` call
somebody added for a plugin loader. ``Literal[True, 1]`` has
one value, not two, because ``True == 1`` and they hash the
same. ``Optional[Optional[int]]`` is just ``Optional[int]``
wearing a second coat. A ``TypeVar`` used exactly once
constrains nothing. ``class C: count: int`` creates no
attribute at all, so ``self.count`` raises ``AttributeError``
unless something assigns it first. ``-> None`` on a function
that returns a value, a bare ``return`` in a ``-> int``
function, an ``async def`` annotated ``-> Coroutine[...]``
when the annotation is supposed to name what awaiting gives
you: checkers catch some of these if the project runs one
strictly, and none of them if it does not, and a few of them
(the runtime ones) no checker configuration turns into a
startup error.

typing-traps parses Python source with the standard library
``ast`` module and flags the shapes that produce those bugs,
explaining in plain English what Python, the ``typing``
machinery, or the next reader actually does with the code and
what to write instead: ``Optional[int]`` for a ``None``
default, ``isinstance(x, list)`` plus a separate element
check, ``@runtime_checkable`` on a protocol meant for
``isinstance``, a ``type: ignore[code]`` that names the error
it silences instead of a blanket ignore that also silences
the next one. It never imports or executes the code it
scans, which matters here: several of these traps raise at
class creation or first call, so importing the file to
inspect it would be the bug, not the check. Standard library
only, Python 3.9+.

It complements mypy and pyright; it does not replace them.
A checker knows the types of expressions across files, and
this tool deliberately does not. Detection is name- and
shape-based: a base class called ``Protocol`` or
``TypedDict``, a call called ``cast`` or ``TypeVar``, a
literal sitting next to the annotation it contradicts. That
trade buys two things a checker does not give you: it runs
on code with no checker configuration, no stubs and no
imports resolved, and it flags runtime traps (subscripted
``isinstance``, uncheckable protocols, ``get_type_hints`` on
a class defined inside a function) in the same pass as the
annotation smells. The cost, documented in the README, is
that same-named things from other libraries can be judged
as if they were the ``typing`` ones.
"""

import argparse
import ast
import io
import json
import os
import re
import sys
import tokenize
from typing import NamedTuple

__version__ = "0.1.0"

SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}

# Stable rule codes. The slug is the human-readable name; the
# code never changes once shipped, so CI baselines can key
# on it.
RULES = {
    "TY001": "syntax-error",
    "TY002": "literal-type-mismatch",
    "TY003": "none-default-non-optional",
    "TY004": "mutable-argument-default",
    "TY005": "deprecated-typing-spelling",
    "TY006": "bare-generic-annotation",
    "TY007": "any-annotation",
    "TY008": "cast-literal-mismatch",
    "TY009": "type-ignore-blanket",
    "TY010": "type-ignore-malformed",
    "TY011": "future-annotations-runtime-eval",
    "TY012": "subscripted-generic-runtime-check",
    "TY013": "protocol-not-runtime-checkable",
    "TY014": "typeddict-misuse",
    "TY015": "typeddict-field-default",
    "TY016": "namedtuple-mutable-default",
    "TY017": "literal-duplicate-values",
    "TY018": "redundant-union",
    "TY019": "bare-callable-annotation",
    "TY020": "callable-malformed",
    "TY021": "typevar-bound-and-constraints",
    "TY022": "typevar-single-use",
    "TY023": "typevar-variance-misuse",
    "TY024": "generic-unused-typevar",
    "TY025": "newtype-misuse",
    "TY026": "final-reassignment",
    "TY027": "classvar-mutable-shared",
    "TY028": "annotated-attribute-no-value",
    "TY029": "none-return-returns-value",
    "TY030": "annotated-return-missing-value",
    "TY031": "async-coroutine-annotation",
    "TY032": "iterator-yield-mismatch",
    "TY033": "version-gated-typing-import",
    "TY034": "pipe-union-runtime-eval",
    "TY035": "annotated-malformed",
    "TY036": "overload-no-implementation",
    "TY037": "undefined-annotation-name",
    "TY038": "unnecessary-quoted-annotation",
    "TY039": "bool-as-int",
    "TY040": "get-type-hints-local-class",
    "TY041": "special-form-misplaced",
    "TY042": "paramspec-args-misuse",
}

SEVERITIES = {
    "TY001": "error", "TY002": "warning", "TY003": "warning",
    "TY004": "warning", "TY005": "info", "TY006": "info",
    "TY007": "info", "TY008": "warning", "TY009": "info",
    "TY010": "warning", "TY011": "warning", "TY012": "error",
    "TY013": "error", "TY014": "warning", "TY015": "warning",
    "TY016": "warning", "TY017": "warning", "TY018": "info",
    "TY019": "info", "TY020": "warning", "TY021": "error",
    "TY022": "info", "TY023": "warning", "TY024": "warning",
    "TY025": "error", "TY026": "warning", "TY027": "warning",
    "TY028": "warning", "TY029": "warning", "TY030": "warning",
    "TY031": "warning", "TY032": "warning", "TY033": "info",
    "TY034": "info", "TY035": "error", "TY036": "warning",
    "TY037": "warning", "TY038": "info", "TY039": "info",
    "TY040": "warning", "TY041": "warning", "TY042": "warning",
}


class Finding(NamedTuple):
    file: str
    line: int
    col: int
    severity: str  # "error", "warning" or "info"
    code: str       # stable code, e.g. "TY012"
    rule: str       # slug, e.g. "subscripted-generic-runtime-check"
    message: str

    def __str__(self):
        return "%s:%d:%d: %s %s %s: %s" % (
            self.file, self.line, self.col, self.severity,
            self.code, self.rule, self.message)

    def as_dict(self):
        return {"file": self.file, "line": self.line,
                "col": self.col, "severity": self.severity,
                "code": self.code, "rule": self.rule,
                "message": self.message}


# ------------------------------------------------------------------
# Name classification. Detection is name- and shape-based only:
# the tool has no types and follows no imports into other
# files, so it leans on the names typing code conventionally
# uses.
# ------------------------------------------------------------------

# typing spellings superseded by builtin generics (PEP 585,
# Python 3.9) or collections.abc (PEP 585 as well). The old
# names still work; they are flagged as info because mixing
# spellings in one file is how ``list`` vs ``List`` confusion
# starts, not because they break.
DEPRECATED_SPELLINGS = {
    "List": "list", "Dict": "dict", "Set": "set",
    "FrozenSet": "frozenset", "Tuple": "tuple",
    "DefaultDict": "collections.defaultdict",
    "Counter": "collections.Counter",
    "Deque": "collections.deque",
    "OrderedDict": "collections.OrderedDict",
    "ChainMap": "collections.ChainMap",
    "Iterable": "collections.abc.Iterable",
    "Iterator": "collections.abc.Iterator",
    "Mapping": "collections.abc.Mapping",
    "MutableMapping": "collections.abc.MutableMapping",
    "Sequence": "collections.abc.Sequence",
    "MutableSequence": "collections.abc.MutableSequence",
    "AbstractSet": "collections.abc.Set",
    "MutableSet": "collections.abc.MutableSet",
    "Callable": "collections.abc.Callable",
    "Awaitable": "collections.abc.Awaitable",
    "Coroutine": "collections.abc.Coroutine",
    "AsyncIterable": "collections.abc.AsyncIterable",
    "AsyncIterator": "collections.abc.AsyncIterator",
    "Generator": "collections.abc.Generator",
    "AsyncGenerator": "collections.abc.AsyncGenerator",
    "Hashable": "collections.abc.Hashable",
    "Sized": "collections.abc.Sized",
    "Text": "str",
}
# Bare names that say nothing about their element type.
BARE_GENERICS = {
    "list", "dict", "set", "frozenset", "tuple",
    "List", "Dict", "Set", "FrozenSet", "Tuple",
    "Iterable", "Iterator", "Mapping", "MutableMapping",
    "Sequence", "MutableSequence", "Collection",
    "AbstractSet", "MutableSet", "Generator",
    "AsyncIterable", "AsyncIterator", "AsyncGenerator",
    "Awaitable", "Coroutine",
}
# Containers where an Any element leaks unchecked values.
ANY_CONTAINERS = {
    "dict", "list", "set", "frozenset", "tuple",
    "Dict", "List", "Set", "FrozenSet", "Tuple",
    "Mapping", "MutableMapping", "Sequence",
    "MutableSequence", "Iterable", "Iterator",
}
SCALAR_ANNOTATIONS = {
    "int", "str", "float", "bool", "bytes", "complex",
}
# Which literal type names satisfy which scalar annotation.
# int satisfies float/complex (PEP 484 numeric tower); bool
# is deliberately absent from int here -- that gets its own
# rule (TY039), because checkers accept it and the surprise
# is semantic, not a mismatch.
LITERAL_OK = {
    "int": {"int"},
    "float": {"float", "int"},
    "complex": {"complex", "float", "int"},
    "str": {"str"},
    "bytes": {"bytes"},
    "bool": {"bool"},
}
MUTABLE_CONSTRUCTORS = {
    "list", "dict", "set", "bytearray", "OrderedDict",
    "Counter", "defaultdict", "deque",
}
# Names that only exist in typing from a given version on.
# Importing them from typing on an older interpreter is an
# ImportError at startup; typing_extensions is the spelling
# that works everywhere. Info, because the scanner does not
# know the project's floor version.
VERSION_GATED = {
    "ParamSpec": "3.10", "Concatenate": "3.10",
    "TypeAlias": "3.10", "TypeGuard": "3.10",
    "Self": "3.11", "Never": "3.11", "assert_never": "3.11",
    "TypeVarTuple": "3.11", "Unpack": "3.11",
    "Required": "3.11", "NotRequired": "3.11",
    "LiteralString": "3.11", "dataclass_transform": "3.11",
    "override": "3.12", "TypeAliasType": "3.12",
    "get_original_bases": "3.12", "ReadOnly": "3.13",
    "TypeIs": "3.13", "deprecated": "3.13",
}
BUILTINS = {
    "bool", "bytearray", "bytes", "complex", "dict", "float",
    "frozenset", "int", "list", "memoryview", "object",
    "range", "set", "slice", "str", "tuple", "type",
    "BaseException", "Exception", "ValueError", "TypeError",
    "KeyError", "IndexError", "RuntimeError", "StopIteration",
    "NotImplementedError", "AttributeError", "ImportError",
    "OSError", "IOError", "FileNotFoundError",
    "PermissionError", "TimeoutError", "ConnectionError",
    "ArithmeticError", "LookupError", "AssertionError",
    "NameError", "UnboundLocalError", "ZeroDivisionError",
    "OverflowError", "RecursionError", "MemoryError",
    "UnicodeError", "UnicodeDecodeError", "UnicodeEncodeError",
    "EOFError", "KeyboardInterrupt", "SystemExit",
    "GeneratorExit", "StopAsyncIteration", "Warning",
    "DeprecationWarning", "UserWarning", "FutureWarning",
    "None", "True", "False", "Ellipsis", "NotImplemented",
}
# Names that are legitimate inside annotations without any
# import or definition in the file.
TYPING_NAMES = {
    "Any", "Optional", "Union", "Literal", "Final",
    "ClassVar", "Annotated", "Callable", "Iterable",
    "Iterator", "Mapping", "MutableMapping", "Sequence",
    "MutableSequence", "Collection", "AbstractSet",
    "MutableSet", "Generator", "AsyncIterable",
    "AsyncIterator", "AsyncGenerator", "Awaitable",
    "Coroutine", "Hashable", "Sized", "Protocol",
    "TypedDict", "NamedTuple", "Generic", "TypeVar",
    "ParamSpec", "TypeVarTuple", "NewType", "cast",
    "overload", "override", "runtime_checkable", "Self",
    "Never", "NoReturn", "Required", "NotRequired",
    "TypeAlias", "TypeGuard", "TypeIs", "LiteralString",
    "Concatenate", "Unpack", "ReadOnly", "InitVar",
    "dataclass", "field", "Enum", "IntEnum", "StrEnum",
    "Flag", "IntFlag", "auto", "ABC", "abstractmethod",
    "datetime", "date", "time", "timedelta", "timezone",
    "Decimal", "Fraction", "Path", "PurePath", "UUID",
    "OrderedDict", "Counter", "defaultdict", "deque",
    "ChainMap",
} | set(DEPRECATED_SPELLINGS)
SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", ".tox",
             "node_modules", ".mypy_cache", ".pytest_cache",
             ".eggs", "dist", "build"}


def _dotted(node):
    """Dotted path of a Name/Attribute chain, else None."""
    parts = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _short_name(node):
    """Last component of a call target / name chain, else None."""
    func = node.func if isinstance(node, ast.Call) else node
    name = _dotted(func)
    if name:
        return name.rsplit(".", 1)[-1]
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _kwargs(call):
    """Keyword arguments of a call as {name: value node}."""
    out = {}
    for kw in call.keywords:
        if kw.arg is not None:
            out[kw.arg] = kw.value
    return out


def _is_none(node):
    return isinstance(node, ast.Constant) and node.value is None


def _literal_type(node):
    """Type name of a literal node, else None.

    bool is reported as bool, not int, even though it is a
    subclass; the distinction is the whole point of TY039.
    """
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, int):
            return "int"
        if isinstance(value, float):
            return "float"
        if isinstance(value, complex):
            return "complex"
        if isinstance(value, str):
            return "str"
        if isinstance(value, bytes):
            return "bytes"
        return None
    if isinstance(node, ast.JoinedStr):
        return "str"
    if isinstance(node, ast.List):
        return "list"
    if isinstance(node, ast.Dict):
        return "dict"
    if isinstance(node, ast.Set):
        return "set"
    if isinstance(node, ast.Tuple):
        return "tuple"
    if isinstance(node, ast.UnaryOp) and \
            isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = _literal_type(node.operand)
        if inner in ("int", "float", "complex"):
            return inner
    if isinstance(node, ast.BinOp) and \
            isinstance(node.op, (ast.Add, ast.Sub)):
        # 1 + 2j and friends
        left = _literal_type(node.left)
        right = _literal_type(node.right)
        if "complex" in (left, right) and \
                left in ("int", "float", "complex") and \
                right in ("int", "float", "complex"):
            return "complex"
    return None


def _unquote(node):
    """Parse a string annotation; return (node, was_quoted).

    ``x: "list[int]"`` is an annotation like any other once
    parsed. An unparseable string is returned as-is.
    """
    if isinstance(node, ast.Constant) and \
            isinstance(node.value, str):
        try:
            parsed = ast.parse(node.value.strip(),
                               mode="eval").body
        except (SyntaxError, ValueError):
            return node, True
        # Keep the position of the string so findings point
        # at the annotation, not at line 1 of the snippet.
        for sub in ast.walk(parsed):
            sub.lineno = getattr(node, "lineno", 1)
            sub.col_offset = getattr(node, "col_offset", 0)
        return parsed, True
    return node, False


def _ann_base(node):
    """Base name of an annotation: list[int] -> 'list'.

    Unwraps quotes, subscripts and attribute chains. Returns
    None for unions, literals and anything shapeless.
    """
    node, _ = _unquote(node)
    while isinstance(node, ast.Subscript):
        node = node.value
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _ann_args(node):
    """Subscript arguments of an annotation as a list."""
    node, _ = _unquote(node)
    if not isinstance(node, ast.Subscript):
        return []
    sl = node.slice
    if isinstance(sl, ast.Tuple):
        return list(sl.elts)
    return [sl]


def _dump(node):
    """Structural dump for comparing annotation shapes."""
    node, _ = _unquote(node)
    return ast.dump(node)


def _is_mutable_value(node):
    """A list/dict/set literal or mutable-constructor call."""
    if isinstance(node, (ast.List, ast.Dict, ast.Set)):
        return True
    if isinstance(node, ast.Call) and \
            _short_name(node) in MUTABLE_CONSTRUCTORS:
        return True
    return False


def _decorator_names(node):
    return {_short_name(dec) for dec in node.decorator_list}


class _ClassInfo(object):
    """What the scanner knows about one class in the file."""

    def __init__(self, node):
        self.node = node
        self.name = node.name
        self.bases = [_short_name(base) for base in node.bases]
        self.decorators = _decorator_names(node)
        self.methods = {}       # name -> FunctionDef
        self.fields = {}        # name -> (ann node, has value)
        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
                self.methods[stmt.name] = stmt
            elif isinstance(stmt, ast.AnnAssign) and \
                    isinstance(stmt.target, ast.Name):
                self.fields[stmt.target.id] = (
                    stmt.annotation, stmt.value is not None,
                    stmt)

    @property
    def is_protocol(self):
        return "Protocol" in self.bases

    @property
    def is_typeddict(self):
        return "TypedDict" in self.bases

    @property
    def is_namedtuple(self):
        return "NamedTuple" in self.bases

    @property
    def is_dataclass(self):
        return "dataclass" in self.decorators

    @property
    def runtime_checkable(self):
        return "runtime_checkable" in self.decorators

    def typeddict_total(self):
        for kw in self.node.keywords:
            if kw.arg == "total" and \
                    isinstance(kw.value, ast.Constant):
                return bool(kw.value.value)
        return True

    def data_members(self):
        return [name for name in self.fields
                if name not in self.methods]


class _Scanner(object):
    def __init__(self, text, filename):
        self.text = text
        self.filename = filename
        self.findings = []
        self.future_annotations = False
        self.star_import = False
        self.defined = set()        # names bound anywhere
        self.imported_from = {}     # name -> module
        self.classes = {}           # name -> _ClassInfo
        self.class_list = []
        self.typevars = {}          # name -> (kind, call node)
        self.newtypes = set()
        self.ann_roots = []         # (node, context) type exprs
        self._ann_seen = set()

    def add(self, node, code, message):
        self.findings.append(Finding(
            file=self.filename,
            line=getattr(node, "lineno", 1) or 1,
            col=getattr(node, "col_offset", 0) or 0,
            severity=SEVERITIES[code], code=code,
            rule=RULES[code], message=message))

    def run(self):
        try:
            tree = ast.parse(self.text)
        except SyntaxError as exc:
            self.findings.append(Finding(
                file=self.filename,
                line=exc.lineno or 1,
                col=(exc.offset or 1) - 1,
                severity=SEVERITIES["TY001"], code="TY001",
                rule=RULES["TY001"],
                message="this file does not parse (%s), so "
                        "nothing in it was scanned. Fix the "
                        "syntax error and run again; a file "
                        "that cannot be parsed is reported "
                        "rather than silently skipped, because "
                        "a green run over unparseable code is "
                        "worse than no run" % exc.msg))
            return self.findings
        self._collect(tree)
        self._check_type_ignores()
        self._check_annotations(tree)
        self._check_assignments(tree)
        self._check_functions(tree)
        self._check_classes(tree)
        self._check_calls(tree)
        self._check_typevars(tree)
        self._check_overloads(tree)
        self.findings.sort(
            key=lambda f: (f.line, f.col, f.code))
        return self.findings

    # ------------------------------------------------------
    # Collection pass
    # ------------------------------------------------------
    def _collect(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module == "__future__":
                    for alias in node.names:
                        if alias.name == "annotations":
                            self.future_annotations = True
                for alias in node.names:
                    if alias.name == "*":
                        self.star_import = True
                        continue
                    bound = alias.asname or alias.name
                    self.defined.add(bound)
                    self.imported_from[bound] = node.module or ""
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or \
                        alias.name.split(".")[0]
                    self.defined.add(bound)
                    self.imported_from[bound] = alias.name
            elif isinstance(node, (ast.FunctionDef,
                                   ast.AsyncFunctionDef)):
                self.defined.add(node.name)
            elif isinstance(node, ast.ClassDef):
                self.defined.add(node.name)
                info = _ClassInfo(node)
                self.classes[node.name] = info
                self.class_list.append(info)
            elif isinstance(node, ast.Name) and \
                    isinstance(node.ctx, ast.Store):
                self.defined.add(node.id)
            elif isinstance(node, ast.arg):
                self.defined.add(node.arg)
            elif isinstance(node, ast.ExceptHandler) and \
                    node.name:
                self.defined.add(node.name)
        # TypeVar / ParamSpec / TypeVarTuple / NewType calls
        # bound to a name: T = TypeVar("T") and friends.
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign) or \
                    not isinstance(node.value, ast.Call):
                continue
            kind = _short_name(node.value)
            if kind not in ("TypeVar", "ParamSpec",
                            "TypeVarTuple", "NewType"):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if kind == "NewType":
                        self.newtypes.add(target.id)
                    else:
                        self.typevars[target.id] = (
                            kind, node.value)
        self._collect_ann_roots(tree)

    def _add_ann_root(self, node, context):
        if node is None or id(node) in self._ann_seen:
            return
        self._ann_seen.add(id(node))
        self.ann_roots.append((node, context))

    def _collect_ann_roots(self, tree):
        """Every place a type expression is written.

        Annotations proper, plus the spots that hold a type
        without being an annotation: alias assignments
        (``Alias = Union[int, str]``), the first argument of
        ``cast``, and a TypeVar's ``bound=``. The alias and
        cast forms are evaluated at runtime even under
        ``from __future__ import annotations``, which is
        exactly the difference TY034 cares about, so they
        carry a different context tag.
        """
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign):
                self._add_ann_root(node.annotation, "annotation")
            elif isinstance(node, ast.arg):
                if node.annotation is not None:
                    self._add_ann_root(node.annotation,
                                       "annotation")
            elif isinstance(node, (ast.FunctionDef,
                                   ast.AsyncFunctionDef)):
                if node.returns is not None:
                    self._add_ann_root(node.returns,
                                       "annotation")
            elif isinstance(node, ast.Assign):
                value = node.value
                if isinstance(value, ast.Subscript) and \
                        _ann_base(value) in (
                            TYPING_NAMES | BUILTINS):
                    self._add_ann_root(value, "alias")
                elif isinstance(value, ast.BinOp) and \
                        isinstance(value.op, ast.BitOr):
                    # Alias = int | str, but not flags =
                    # READ | WRITE: at least one side has
                    # to look like a type.
                    parts = self._flatten_pipe(value)
                    if any(_is_none(part) or
                           _ann_base(part) in
                           (TYPING_NAMES | BUILTINS) or
                           isinstance(part, ast.Subscript)
                           for part in parts):
                        self._add_ann_root(value, "alias")
            elif isinstance(node, ast.Call):
                name = _short_name(node)
                if name == "cast" and node.args:
                    self._add_ann_root(node.args[0], "alias")
                elif name == "TypeVar":
                    bound = _kwargs(node).get("bound")
                    if bound is not None:
                        self._add_ann_root(bound, "alias")

    # ------------------------------------------------------
    # TY009 / TY010: type: ignore comments
    # ------------------------------------------------------
    def _check_type_ignores(self):
        try:
            tokens = tokenize.generate_tokens(
                io.StringIO(self.text).readline)
            comments = [(tok.start, tok.string)
                        for tok in tokens
                        if tok.type == tokenize.COMMENT]
        except (tokenize.TokenError, IndentationError,
                SyntaxError):
            comments = []
            for lineno, line in enumerate(
                    self.text.splitlines(), 1):
                if "#" in line:
                    comments.append(
                        ((lineno, line.index("#")),
                         line[line.index("#"):]))
        for (lineno, col), comment in comments:
            match = re.search(r"#\s*type:\s*ignore\b(.*)$",
                              comment)
            if not match:
                continue
            rest = match.group(1).strip()
            node = ast.Constant(value=None)
            node.lineno = lineno
            node.col_offset = col
            if not rest:
                self.add(
                    node, "TY009",
                    "blanket '# type: ignore' with no error "
                    "code: it silences the error it was added "
                    "for and every future error on this line, "
                    "so the next real bug here is invisible "
                    "to the checker. Name the code -- '# "
                    "type: ignore[assignment]' (mypy) or the "
                    "pyright equivalent -- so only the known "
                    "error is suppressed")
                continue
            bracket = re.match(r"\[([^\]]*)\]", rest)
            if not bracket:
                self.add(
                    node, "TY010",
                    "malformed '# type: ignore%s': the error "
                    "codes belong in square brackets right "
                    "after 'ignore', as in '# type: "
                    "ignore[assignment]'. As written, mypy "
                    "treats this as a blanket ignore (or "
                    "warns about the syntax) and the code "
                    "you meant to name is not what gets "
                    "suppressed" % rest)
                continue
            codes = bracket.group(1).strip()
            if not codes or not re.fullmatch(
                    r"[A-Za-z][\w-]*(?:\s*,\s*[A-Za-z][\w-]*)*",
                    codes):
                self.add(
                    node, "TY010",
                    "malformed error code list '[%s]' in "
                    "'# type: ignore': codes are plain "
                    "identifiers separated by commas, as in "
                    "'# type: ignore[assignment, arg-type]'. "
                    "An empty or garbled list suppresses "
                    "nothing the way you expect and can "
                    "itself become a checker warning"
                    % bracket.group(1))

    # ------------------------------------------------------
    # Annotation-shape checks: TY005, TY006, TY007, TY017,
    # TY018, TY019, TY020, TY034, TY035, TY037, TY038
    # ------------------------------------------------------
    def _check_annotations(self, tree):
        for root, context in self.ann_roots:
            parsed, quoted = _unquote(root)
            if quoted and context == "annotation":
                self._check_quoted(root, parsed)
            self._walk_type_expr(parsed, context, root)
        # Alias assigned a string: Alias = "list[int]" is a
        # str object, not a type; nothing will ever resolve
        # it the way a quoted annotation is resolved.
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign) or \
                    not isinstance(node.value, ast.Constant) \
                    or not isinstance(node.value.value, str):
                continue
            text = node.value.value.strip()
            if not re.fullmatch(
                    r"[A-Za-z_][\w.\[\], |]*", text) or \
                    ("[" not in text and "|" not in text):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name) and \
                        target.id[:1].isupper():
                    self.add(
                        node, "TY038",
                        "'%s = %r' assigns a string, not a "
                        "type: quoted forward references only "
                        "work inside annotations, where the "
                        "checker (or get_type_hints) resolves "
                        "them. As a plain assignment this is "
                        "just a str, and using %s as an "
                        "annotation later gives the checker a "
                        "string it may or may not resolve "
                        "depending on where it lands. Write "
                        "the alias unquoted -- %s = %s -- or "
                        "use TypeAliasType"
                        % (target.id, text, target.id,
                           target.id, text))

    def _check_quoted(self, root, parsed):
        # x: "int" -- quoting a plain, already-defined name
        # buys nothing and costs a string the checker and
        # get_type_hints have to parse back.
        if isinstance(parsed, ast.Name) and \
                parsed.id in BUILTINS:
            self.add(
                root, "TY038",
                "unnecessary quotes around %r: the name is "
                "already defined, so the annotation can be "
                "written plainly. Quoted annotations are "
                "for forward references to names that do "
                "not exist yet at that point in the file; "
                "quoting everything else just leaves "
                "strings in __annotations__ for "
                "get_type_hints to re-parse (and to fail "
                "on, if the name later moves)"
                % parsed.id)

    def _walk_type_expr(self, node, context, root):
        """Check one type expression and its nested parts."""
        if isinstance(node, ast.Constant) and \
                isinstance(node.value, str):
            inner, _ = _unquote(node)
            if inner is not node:
                self._walk_type_expr(inner, context, root)
            return
        if isinstance(node, ast.BinOp) and \
                isinstance(node.op, ast.BitOr):
            self._check_pipe_union(node, context)
            self._check_redundant_union_parts(
                self._flatten_pipe(node), node)
            self._walk_type_expr(node.left, context, root)
            self._walk_type_expr(node.right, context, root)
            return
        if isinstance(node, ast.Subscript):
            base = _ann_base(node)
            args = _ann_args(node)
            self._check_deprecated(node, base)
            if base == "Literal":
                self._check_literal(node, args)
            elif base in ("Union", "Optional"):
                self._check_union(node, base, args)
            elif base == "Callable":
                self._check_callable(node, args)
            elif base == "Annotated":
                self._check_annotated(node, args)
            elif base in ANY_CONTAINERS:
                for arg in args:
                    if _ann_base(arg) == "Any":
                        self.add(
                            node, "TY007",
                            "%s[..., Any] leaks unchecked "
                            "values: everything pulled out of "
                            "this container is Any, so "
                            "attribute access, calls and "
                            "arithmetic on it are all "
                            "silently allowed by the checker "
                            "from here on. Name the element "
                            "type, or use object if callers "
                            "really must narrow before use"
                            % base)
                        break
            # Recurse into arguments, but not into Literal
            # values (they are values, not types) or
            # Annotated metadata (also values).
            if base == "Literal":
                return
            skip = 1 if base == "Annotated" else None
            for arg in args[:skip]:
                # Any as a container element was already
                # reported as a leak above; Any inside
                # Coroutine[Any, Any, T] / Callable[..., Any]
                # is the standard spelling, not a smell.
                if _ann_base(arg) == "Any" and (
                        base in ANY_CONTAINERS or
                        base in ("Coroutine", "Callable")):
                    continue
                self._walk_type_expr(arg, context, root)
            return
        if isinstance(node, (ast.Name, ast.Attribute)):
            name = _ann_base(node)
            self._check_deprecated(node, name)
            if name == "Any":
                self.add(
                    node, "TY007",
                    "Any here switches the checker off for "
                    "this value: anything can be assigned "
                    "to it, and anything it flows into "
                    "becomes unchecked too, with no error "
                    "at either end. If the type is truly "
                    "unknown, object forces callers to "
                    "narrow; if it is one of a few types, "
                    "a Union says so")
            elif name == "Callable":
                self.add(
                    node, "TY019",
                    "bare Callable with no signature: it "
                    "means Callable[..., Any], so the "
                    "checker accepts any callable and "
                    "checks nothing about how it is "
                    "called or what it returns. Write "
                    "Callable[[Arg, ...], Result], or "
                    "Callable[..., Result] if the "
                    "arguments really are unknowable")
            elif name in BARE_GENERICS:
                self.add(
                    node, "TY006",
                    "bare %s with no element type: it "
                    "means %s[Any, ...] to the checker, "
                    "so values pulled out of it are "
                    "unchecked. Write %s[ElementType], "
                    "or %s[Any] spelled out if Any is "
                    "really the intent -- the spelled-out "
                    "version at least shows a decision "
                    "was made" % (name, name, name, name))
            self._check_undefined_name(node, name)
            return
        if isinstance(node, ast.Tuple):
            for elt in node.elts:
                self._walk_type_expr(elt, context, root)
            return
        # Anything else (a call, a constant) is not a type
        # expression shape worth judging here.

    def _check_deprecated(self, node, name):
        if name not in DEPRECATED_SPELLINGS:
            return
        # A class defined in this file with that name is
        # the author's own, not typing's.
        if name in self.classes:
            return
        # Only flag when it plausibly came from typing:
        # imported from typing, written typing.X, or not
        # imported from somewhere else entirely.
        module = self.imported_from.get(name)
        dotted = _dotted(node.value if isinstance(
            node, ast.Subscript) else node)
        if module is not None and module != "typing" and \
                not (dotted or "").startswith("typing."):
            return
        if name == "Callable" and module == \
                "collections.abc":
            return
        self.add(
            node, "TY005",
            "typing.%s is the pre-3.9 spelling; since "
            "Python 3.9 the builtin/collections form %s "
            "works in annotations (PEP 585), and the "
            "typing alias is kept only for compatibility. "
            "It still runs, so this is about one spelling "
            "per file: mixing List and list is how a "
            "reader ends up unsure whether they differ"
            % (name, DEPRECATED_SPELLINGS[name]))

    def _check_undefined_name(self, node, name):
        if name is None or self.star_import:
            return
        if name in BUILTINS or name in TYPING_NAMES or \
                name in self.defined or \
                name in self.typevars or \
                name in self.newtypes:
            return
        # Attribute annotations (mod.Foo) are resolved
        # through the module; only bare names can be
        # judged from this file.
        if isinstance(node, ast.Attribute):
            return
        self.add(
            node, "TY037",
            "annotation name %r is not defined, imported "
            "or a builtin anywhere in this file: if this "
            "annotation is ever evaluated at runtime "
            "(get_type_hints, dataclasses, pydantic, a "
            "typing.get_type_hints call in a framework), "
            "it raises NameError, and a checker reports "
            "it as an undefined name. It is usually a "
            "typo, a renamed class, or an import that "
            "only exists under TYPE_CHECKING in another "
            "module. Define it, import it, or fix the "
            "spelling" % name)

    def _flatten_pipe(self, node):
        parts = []
        stack = [node]
        while stack:
            cur = stack.pop()
            if isinstance(cur, ast.BinOp) and \
                    isinstance(cur.op, ast.BitOr):
                stack.append(cur.right)
                stack.append(cur.left)
            else:
                parts.append(cur)
        return parts

    def _check_pipe_union(self, node, context):
        # X | Y in an annotation is postponed under
        # __future__ annotations and native from 3.10.
        # In an alias assignment or cast it is evaluated
        # the moment the line runs, future import or not,
        # and raises TypeError before 3.10.
        if context == "annotation" and \
                self.future_annotations:
            return
        where = ("this alias/cast is evaluated at runtime "
                 "even under 'from __future__ import "
                 "annotations', which only postpones "
                 "annotations"
                 if context != "annotation" else
                 "without 'from __future__ import "
                 "annotations' this annotation is "
                 "evaluated when the def/class statement "
                 "runs")
        self.add(
            node, "TY034",
            "X | Y union syntax: %s, and the | operator "
            "on types only exists from Python 3.10, so "
            "on 3.9 this line raises TypeError at import "
            "time. If the project's floor is 3.10+ this "
            "is fine and the modern spelling; if 3.9 "
            "still matters, write Union[X, Y] / "
            "Optional[X], or add the __future__ import "
            "for annotations" % where)

    def _check_redundant_union_parts(self, parts, node):
        seen = {}
        names = []
        for part in parts:
            key = _dump(part)
            base = _ann_base(part)
            names.append(base)
            if key in seen:
                self.add(
                    node, "TY018",
                    "redundant union member: %s appears "
                    "twice, and a union with a duplicate "
                    "member is just the union without it. "
                    "Harmless at runtime, but it usually "
                    "means one of the two was meant to be "
                    "a different type -- check before "
                    "deleting" % (base or "the same type"))
                return
            seen[key] = part
        if "int" in names and "bool" in names:
            self.add(
                node, "TY018",
                "Union[int, bool] (or int | bool) is "
                "redundant in a sneaky way: bool is a "
                "subclass of int, so every bool already "
                "satisfies int, and isinstance(True, "
                "int) is True. The annotation suggests "
                "two distinct cases where the checker "
                "and the runtime both see one. If bools "
                "must be excluded, that takes a runtime "
                "check (type(x) is int), not an "
                "annotation")

    def _check_union(self, node, base, args):
        if base == "Optional":
            if len(args) != 1:
                self.add(
                    node, "TY018",
                    "Optional takes exactly one argument; "
                    "Optional[%s] with %d is a TypeError "
                    "when evaluated and a checker error "
                    "before that. For several alternatives "
                    "plus None, write Union[X, Y, None]"
                    % (", ".join(_ann_base(a) or "?"
                                 for a in args),
                       len(args)))
                return
            inner = args[0]
            if _ann_base(inner) == "Optional":
                self.add(
                    node, "TY018",
                    "Optional[Optional[...]] is just "
                    "Optional[...]: None is already in "
                    "the inner union, so the outer layer "
                    "adds nothing. One of the two layers "
                    "was probably meant to be a different "
                    "type, or the value can be missing "
                    "twice over (a missing key holding "
                    "None) and deserves a sentinel")
            elif _is_none(inner):
                self.add(
                    node, "TY018",
                    "Optional[None] is just None: the "
                    "only value it admits is None. Write "
                    "None, or Optional[TheActualType] if "
                    "a type was dropped by mistake")
            return
        # Union[...]
        if len(args) == 1:
            self.add(
                node, "TY018",
                "Union with a single member is that "
                "member: Union[X] admits exactly X. "
                "Write X, or add the alternative that "
                "was meant to be here")
            return
        self._check_redundant_union_parts(args, node)

    def _check_literal(self, node, args):
        seen = {}
        for arg in args:
            if not isinstance(arg, ast.Constant):
                continue
            value = arg.value
            try:
                hash(value)
            except TypeError:
                continue
            for prior_value, prior_node in seen.items():
                if value == prior_value:
                    if type(value) is not type(prior_value):
                        self.add(
                            node, "TY017",
                            "Literal[%r, %r] collapses to "
                            "one value: %r == %r and they "
                            "hash the same (bool is a "
                            "subclass of int, and 1 == "
                            "1.0), so the Literal admits a "
                            "single case where the code "
                            "suggests two. A checker may "
                            "also reject the duplicate "
                            "outright. Pick the one type "
                            "you mean" % (prior_value,
                                           value,
                                           prior_value,
                                           value))
                    else:
                        self.add(
                            node, "TY017",
                            "Literal value %r appears "
                            "twice: the duplicate admits "
                            "nothing new, and checkers "
                            "flag it. One of the two was "
                            "probably meant to be a "
                            "different value -- check "
                            "before deleting" % (value,))
                    return
            seen[value] = arg

    def _check_callable(self, node, args):
        if len(args) != 2:
            self.add(
                node, "TY020",
                "Callable takes exactly two arguments, "
                "Callable[[Arg, ...], Result]; this "
                "spelling has %d, which raises TypeError "
                "when evaluated (or a checker error "
                "first). Callable[[int], str] is a "
                "function from int to str; the argument "
                "list is a list, not more top-level "
                "arguments" % len(args))
            return
        params, _result = args
        params, _ = _unquote(params)
        if isinstance(params, ast.Constant) and \
                params.value is Ellipsis:
            return
        if isinstance(params, ast.List):
            return
        base = _ann_base(params)
        if base in ("ParamSpec",) or \
                (isinstance(params, ast.Name) and
                 params.id in self.typevars and
                 self.typevars[params.id][0] ==
                 "ParamSpec"):
            return
        if isinstance(params, ast.Subscript) and \
                _ann_base(params) == "Concatenate":
            return
        self.add(
            node, "TY020",
            "Callable's first argument must be a list of "
            "parameter types, '...', or a ParamSpec: "
            "Callable[[int], str], not Callable[int, "
            "str]. The flat spelling raises TypeError "
            "when the annotation is evaluated and "
            "confuses every reader about which type is "
            "the return. If the arguments came second "
            "here, they are also in the wrong order: "
            "parameters first, result last")

    def _check_annotated(self, node, args):
        if len(args) < 2:
            self.add(
                node, "TY035",
                "Annotated needs a type plus at least "
                "one metadata item, Annotated[int, "
                "...]: Annotated with a single argument "
                "raises TypeError when evaluated. If "
                "there is no metadata to attach, write "
                "the plain type; if the metadata was "
                "dropped, put it back")
            return
        if _ann_base(args[0]) == "Annotated":
            self.add(
                node, "TY035",
                "Annotated nested inside Annotated: "
                "the metadata flattens into one tuple "
                "at runtime, so the inner grouping "
                "means nothing and get_type_hints "
                "(include_extras=True) hands back a "
                "flat list nobody wrote. Write one "
                "Annotated with all the metadata")

    # ------------------------------------------------------
    # Scoped traversal helpers
    # ------------------------------------------------------
    def _walk_scoped(self, tree):
        """Yield (node, scope, class_info) for every node.

        scope is 'module', 'class' or 'function'; class_info
        is the innermost enclosing class, if any.
        """
        stack = [(tree, "module", None)]
        while stack:
            node, scope, info = stack.pop()
            yield node, scope, info
            for child in ast.iter_child_nodes(node):
                child_scope, child_info = scope, info
                if isinstance(child, ast.ClassDef):
                    child_scope = "class"
                    child_info = self.classes.get(child.name)
                elif isinstance(child, (ast.FunctionDef,
                                        ast.AsyncFunctionDef,
                                        ast.Lambda)):
                    child_scope = "function"
                stack.append((child, child_scope, child_info))

    def _own_nodes(self, func):
        """Nodes in a function body, excluding nested scopes."""
        stack = list(func.body)
        while stack:
            node = stack.pop()
            yield node
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef,
                                      ast.AsyncFunctionDef,
                                      ast.ClassDef,
                                      ast.Lambda)):
                    continue
                stack.append(child)

    def _admits_none(self, ann):
        ann, _ = _unquote(ann)
        if _is_none(ann):
            return True
        base = _ann_base(ann)
        if base in ("Optional", "Any"):
            return True
        if base == "Union":
            return any(self._admits_none(a)
                       for a in _ann_args(ann))
        if base == "Annotated" and _ann_args(ann):
            return self._admits_none(_ann_args(ann)[0])
        if isinstance(ann, ast.BinOp) and \
                isinstance(ann.op, ast.BitOr):
            return any(self._admits_none(p)
                       for p in self._flatten_pipe(ann))
        return False

    def _check_literal_against(self, node, ann, value,
                               what):
        """TY002 / TY039 for a literal next to an annotation."""
        base = _ann_base(ann)
        lit = _literal_type(value)
        if lit is None or _is_none(value):
            return
        if base in ("list", "dict", "set", "frozenset",
                    "tuple"):
            if lit != base:
                self.add(
                    node, "TY002",
                    "%s is annotated %s but the literal "
                    "value is a %s: annotations are not "
                    "checked at runtime, so the %s is "
                    "stored as-is and the first .append, "
                    "key lookup or iteration written "
                    "against %s is where it surfaces. "
                    "Fix the value or the annotation, "
                    "whichever is lying"
                    % (what, base, lit, lit, base))
            return
        if base not in SCALAR_ANNOTATIONS:
            return
        if base == "int" and lit == "bool":
            self.add(
                node, "TY039",
                "%s is annotated int but the value is a "
                "bool: bool is a subclass of int, so the "
                "checker accepts it and arithmetic works "
                "(True + 1 == 2), but json.dumps writes "
                "true, repr shows True, and every reader "
                "expects a count. If a flag is meant, "
                "annotate bool; if a number is meant, "
                "write 1/0 or int(flag)" % what)
            return
        if lit not in LITERAL_OK[base]:
            self.add(
                node, "TY002",
                "%s is annotated %s but the literal value "
                "is a %s: annotations are not checked at "
                "runtime, so the %s is stored as-is and "
                "the mismatch surfaces later, wherever "
                "the value is used as %s. A checker "
                "flags this if one runs; without one, "
                "nothing does. Fix the value or the "
                "annotation, whichever is lying"
                % (what, base, lit, lit, base))

    # ------------------------------------------------------
    # Assignments: TY002, TY003, TY026, TY027, TY039, TY041
    # ------------------------------------------------------
    def _check_assignments(self, tree):
        for node, scope, info in self._walk_scoped(tree):
            if not isinstance(node, ast.AnnAssign):
                continue
            base = _ann_base(node.annotation)
            target = node.target
            name = target.id if isinstance(
                target, ast.Name) else None
            if node.value is not None and name:
                self._check_literal_against(
                    node, node.annotation, node.value,
                    "'%s'" % name)
                if _is_none(node.value) and \
                        not self._admits_none(node.annotation) \
                        and base not in (None, "Any"):
                    self.add(
                        node, "TY003",
                        "'%s' is annotated %s but assigned "
                        "None: the annotation promises a "
                        "value and the assignment breaks "
                        "the promise immediately, with no "
                        "runtime check to object. Annotate "
                        "Optional[%s] / %s | None if None "
                        "is a real state, or assign an "
                        "actual %s"
                        % (name, base, base, base, base))
            if base == "ClassVar" and node.value is not None \
                    and _is_mutable_value(node.value):
                self.add(
                    node, "TY027",
                    "ClassVar holding a mutable %s: there "
                    "is exactly one of these, shared by "
                    "the class and every instance, so "
                    "appending through one instance "
                    "changes what every other instance "
                    "sees. That is right for a deliberate "
                    "registry or cache and a bug for "
                    "per-instance state, which belongs in "
                    "__init__ (self.%s = ...) or a "
                    "dataclass field(default_factory=...)"
                    % (_literal_type(node.value) or
                       "object", name or "x"))
            # Misplaced special forms in annotations.
            if base == "ClassVar" and scope != "class":
                self.add(
                    node, "TY041",
                    "ClassVar outside a class body means "
                    "nothing: it only tells dataclasses "
                    "and checkers 'this is shared class "
                    "state, not a field', and here there "
                    "is no class for it to be state of. "
                    "Write the plain type")
            if base in ("Required", "NotRequired") and \
                    not (info is not None and
                         info.is_typeddict and
                         scope == "class"):
                self.add(
                    node, "TY041",
                    "%s only means something on a "
                    "TypedDict field, where it overrides "
                    "the class's total= setting for one "
                    "key. Anywhere else it is decoration "
                    "the checker ignores or rejects. "
                    "Write the plain type, or move this "
                    "into the TypedDict it describes"
                    % base)
            if base == "Self" and scope != "class":
                self.add(
                    node, "TY041",
                    "Self outside a method annotation "
                    "has no class to refer to: it means "
                    "'the type of self', so it belongs "
                    "in method parameters and returns. "
                    "Here, name the actual type")
        self._check_final_reassignment(tree)

    def _check_final_reassignment(self, tree):
        # Name Finals, per scope: module and function
        # locals. A second assignment in the same scope
        # after the Final declaration is the trap; the
        # checker catches it, the runtime shrugs.
        scopes = [tree]
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
                scopes.append(node)
        for scope_node in scopes:
            if isinstance(scope_node, ast.Module):
                body_nodes = list(self._module_nodes(tree))
            else:
                body_nodes = list(self._own_nodes(scope_node))
            finals = {}
            for node in body_nodes:
                if isinstance(node, ast.AnnAssign) and \
                        isinstance(node.target, ast.Name) \
                        and _ann_base(node.annotation) == \
                        "Final" and node.value is not None:
                    finals[node.target.id] = node
            if not finals:
                continue
            for node in body_nodes:
                targets = []
                if isinstance(node, ast.Assign):
                    targets = [t for t in node.targets
                               if isinstance(t, ast.Name)]
                elif isinstance(node, ast.AugAssign) and \
                        isinstance(node.target, ast.Name):
                    targets = [node.target]
                elif isinstance(node, ast.AnnAssign) and \
                        isinstance(node.target, ast.Name) \
                        and node.value is not None:
                    targets = [node.target]
                for target in targets:
                    decl = finals.get(target.id)
                    if decl is not None and \
                            node is not decl and \
                            node.lineno > decl.lineno:
                        self.add(
                            node, "TY026",
                            "'%s' is declared Final and "
                            "then reassigned here: Final "
                            "is a checker-only promise, "
                            "so at runtime the second "
                            "assignment simply wins and "
                            "anything that read the first "
                            "value (a default argument, a "
                            "closure, an import-time "
                            "table) keeps the stale one. "
                            "Pick one value, or drop "
                            "Final if it really changes"
                            % target.id)
        # Attribute Finals: declared with a value in the
        # class body or __init__, assigned again in a
        # method. Declared without a value in the class
        # body and assigned once in __init__ is the
        # intended pattern and is left alone.
        for info in self.class_list:
            declared = {}
            for fname, (ann, has_value, stmt) in \
                    info.fields.items():
                if _ann_base(ann) == "Final" and has_value:
                    declared[fname] = stmt
            init = info.methods.get("__init__")
            if init is not None:
                for node in self._own_nodes(init):
                    if isinstance(node, ast.AnnAssign) and \
                            isinstance(node.target,
                                       ast.Attribute) and \
                            _ann_base(node.annotation) == \
                            "Final" and \
                            node.value is not None:
                        declared[node.target.attr] = node
            if not declared:
                continue
            for mname, method in info.methods.items():
                for node in self._own_nodes(method):
                    targets = []
                    if isinstance(node, ast.Assign):
                        targets = node.targets
                    elif isinstance(node, ast.AugAssign):
                        targets = [node.target]
                    for target in targets:
                        if isinstance(target, ast.Attribute) \
                                and isinstance(
                                    target.value, ast.Name) \
                                and target.value.id == "self" \
                                and target.attr in declared \
                                and node is not \
                                declared[target.attr]:
                            self.add(
                                node, "TY026",
                                "self.%s is declared "
                                "Final on %s and assigned "
                                "again in %s: Final is "
                                "checker-only, so this "
                                "runs fine and quietly "
                                "breaks the promise every "
                                "reader of the declaration "
                                "relied on. Set it once, "
                                "in __init__, or drop "
                                "Final" % (target.attr,
                                           info.name,
                                           mname))

    def _module_nodes(self, tree):
        stack = list(tree.body)
        while stack:
            node = stack.pop()
            yield node
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef,
                                      ast.AsyncFunctionDef,
                                      ast.ClassDef,
                                      ast.Lambda)):
                    continue
                stack.append(child)

    # ------------------------------------------------------
    # Functions: TY002, TY003, TY004, TY029, TY030, TY031,
    # TY032, TY039, TY041, TY042
    # ------------------------------------------------------
    def _check_functions(self, tree):
        for node, scope, info in self._walk_scoped(tree):
            if isinstance(node, ast.Lambda):
                self._check_defaults(node)
                continue
            if not isinstance(node, (ast.FunctionDef,
                                     ast.AsyncFunctionDef)):
                continue
            self._check_defaults(node)
            self._check_params(node, info)
            self._check_returns(node, info)

    def _all_args(self, func):
        args = func.args
        out = list(getattr(args, "posonlyargs", [])) + \
            list(args.args) + list(args.kwonlyargs)
        if args.vararg is not None:
            out.append(args.vararg)
        if args.kwarg is not None:
            out.append(args.kwarg)
        return out

    def _check_defaults(self, func):
        args = func.args
        positional = list(getattr(args, "posonlyargs",
                                  [])) + list(args.args)
        pairs = []
        if args.defaults:
            pairs.extend(zip(
                positional[len(positional) -
                           len(args.defaults):],
                args.defaults))
        pairs.extend(
            (arg, default) for arg, default in
            zip(args.kwonlyargs, args.kw_defaults)
            if default is not None)
        for arg, default in pairs:
            if _is_mutable_value(default):
                ann = ""
                if getattr(arg, "annotation", None) is \
                        not None:
                    ann = (" The annotation does not "
                           "change this; annotations are "
                           "never copied either.")
                self.add(
                    default, "TY004",
                    "mutable default for parameter "
                    "'%s': the default object is built "
                    "once, when the def statement runs, "
                    "and shared by every call that omits "
                    "the argument, so appends from one "
                    "call are visible in the next.%s "
                    "Use None as the sentinel and build "
                    "a fresh value inside, annotating "
                    "the parameter Optional[...] if "
                    "None is part of the contract"
                    % (arg.arg, ann))
            ann = getattr(arg, "annotation", None)
            if ann is None:
                continue
            base = _ann_base(ann)
            if _is_none(default) and \
                    not self._admits_none(ann) and \
                    base not in (None, "Any"):
                self.add(
                    default, "TY003",
                    "parameter '%s' is annotated %s but "
                    "defaults to None: callers who omit "
                    "it get None where the annotation "
                    "promises %s, and nothing checks "
                    "at runtime. Annotate Optional[%s] "
                    "/ %s | None, or give it a real "
                    "default"
                    % (arg.arg, base, base, base, base))
            self._check_literal_against(
                default, ann, default,
                "parameter '%s'" % arg.arg)

    def _check_params(self, func, info):
        args = func.args
        for arg in self._all_args(func):
            ann = getattr(arg, "annotation", None)
            if ann is None:
                continue
            base = _ann_base(ann)
            if base in ("ClassVar", "Final"):
                self.add(
                    ann, "TY041",
                    "%s on a parameter means nothing: "
                    "%s describes class attributes, and "
                    "a parameter is not one. Checkers "
                    "ignore or reject it, so the "
                    "annotation is decoration that "
                    "looks like a guarantee. Write the "
                    "plain type" % (base, base))
            if base in ("Required", "NotRequired"):
                self.add(
                    ann, "TY041",
                    "%s on a parameter means nothing: "
                    "it only overrides total= on a "
                    "TypedDict field. A parameter is "
                    "required by having no default, "
                    "which is already how this reads. "
                    "Write the plain type" % base)
            if base == "Self" and info is None:
                self.add(
                    ann, "TY041",
                    "Self in a standalone function has "
                    "no class to refer to: it means "
                    "'the type of self' and belongs in "
                    "method annotations. Name the "
                    "actual type here")
        # ParamSpec / TypeVarTuple argument spelling.
        vararg = args.vararg
        if vararg is not None and \
                vararg.annotation is not None:
            ann, _ = _unquote(vararg.annotation)
            if isinstance(ann, ast.Name) and \
                    ann.id in self.typevars:
                kind = self.typevars[ann.id][0]
                if kind == "ParamSpec":
                    self.add(
                        ann, "TY042",
                        "*%s annotated with the "
                        "ParamSpec itself: the "
                        "spelling is *%s: %s.args (and "
                        "**kwargs: %s.kwargs), because "
                        "the ParamSpec stands for the "
                        "whole parameter list, not for "
                        "the type of each positional "
                        "argument. As written the "
                        "checker treats every argument "
                        "as an instance of a type that "
                        "does not exist"
                        % (vararg.arg, vararg.arg, ann.id,
                           ann.id))
                elif kind == "TypeVarTuple":
                    self.add(
                        ann, "TY042",
                        "*%s annotated with a "
                        "TypeVarTuple name: the "
                        "spelling is *%s: *%s, with "
                        "the star, because the tuple "
                        "of types has to be unpacked "
                        "into the argument list. "
                        "Without it the checker reads "
                        "each argument as the whole "
                        "tuple type"
                        % (vararg.arg, vararg.arg, ann.id))
        kwarg = args.kwarg
        if kwarg is not None and \
                kwarg.annotation is not None:
            ann, _ = _unquote(kwarg.annotation)
            if isinstance(ann, ast.Name) and \
                    ann.id in self.typevars and \
                    self.typevars[ann.id][0] == "ParamSpec":
                self.add(
                    ann, "TY042",
                    "**%s annotated with the ParamSpec "
                    "itself: the spelling is **%s: "
                    "%s.kwargs (with *args: %s.args "
                    "alongside). The bare ParamSpec "
                    "name is not the type of the "
                    "keyword arguments"
                    % (kwarg.arg, kwarg.arg, ann.id,
                       ann.id))
        # @override with nothing to override.
        if "override" in _decorator_names(func) and \
                info is not None:
            bases = [b for b in info.bases
                     if b and b != "object"]
            if not bases:
                self.add(
                    func, "TY041",
                    "@override on %s.%s, but %s has no "
                    "base class: there is nothing being "
                    "overridden, so either the base "
                    "class was dropped in a refactor or "
                    "the decorator is aspirational. "
                    "Checkers with override checking "
                    "on will flag this; the runtime "
                    "ignores it either way"
                    % (info.name, func.name, info.name))
            else:
                known = [self.classes[b] for b in bases
                         if b in self.classes]
                if known and len(known) == len(bases) and \
                        not any(func.name in k.methods
                                for k in known):
                    self.add(
                        func, "TY041",
                        "@override on %s.%s, but no "
                        "base class defined in this "
                        "file (%s) has a %s method: "
                        "the override is overriding "
                        "nothing, which usually means "
                        "the base method was renamed "
                        "and this one silently stopped "
                        "being called through the base "
                        "interface"
                        % (info.name, func.name,
                           ", ".join(bases), func.name))

    def _check_returns(self, func, info):
        own = list(self._own_nodes(func))
        returns = [n for n in own
                   if isinstance(n, ast.Return)]
        has_yield = any(isinstance(
            n, (ast.Yield, ast.YieldFrom)) for n in own)
        ann = func.returns
        if ann is None:
            return
        parsed, _ = _unquote(ann)
        base = _ann_base(ann)
        is_none_ann = _is_none(parsed) or base == "None" or \
            (isinstance(parsed, ast.Name) and
             parsed.id == "None")
        if isinstance(func, ast.AsyncFunctionDef) and \
                base in ("Coroutine", "Awaitable"):
            self.add(
                ann, "TY031",
                "async def annotated -> %s[...]: the "
                "return annotation of an async function "
                "names what awaiting it gives you, not "
                "the coroutine object, so this says "
                "awaiting yields a %s and callers will "
                "await twice or annotate a second "
                "layer that never exists. Annotate the "
                "awaited type directly; reserve "
                "Coroutine[...] for plain defs that "
                "return a coroutine"
                % (base, base))
        # Iterator / yield shape.
        if base in ("Iterator", "Generator") and \
                not has_yield and \
                not isinstance(func, ast.AsyncFunctionDef):
            returns_iter = any(
                isinstance(r.value, ast.GeneratorExp) or
                (isinstance(r.value, ast.Call) and
                 _short_name(r.value) in (
                     "iter", "map", "filter", "zip",
                     "enumerate", "reversed", "range"))
                for r in returns if r.value is not None)
            if not returns_iter:
                self.add(
                    ann, "TY032",
                    "annotated -> %s[...] but the body "
                    "never yields: without a yield this "
                    "is an ordinary function, and "
                    "whatever it returns (a list, "
                    "None) is handed to callers "
                    "expecting to iterate lazily. "
                    "Either yield the items, return "
                    "iter(...), or annotate what it "
                    "actually returns" % base)
        if has_yield and base in (
                "list", "dict", "set", "frozenset",
                "tuple", "str", "bytes", "int", "float",
                "bool"):
            self.add(
                ann, "TY032",
                "the body yields, so calling this "
                "returns a generator, but the "
                "annotation promises %s: callers "
                "will index it, len() it or compare "
                "it to a %s and get a generator "
                "object instead, and the body does "
                "not even run until first iteration. "
                "Annotate Iterator[...] / "
                "Generator[...], or build and return "
                "the %s" % (base, base, base))
        if is_none_ann:
            for ret in returns:
                if ret.value is not None and \
                        not _is_none(ret.value):
                    self.add(
                        ret, "TY029",
                        "annotated -> None but returns "
                        "a value here: the checker "
                        "rejects this if one runs, and "
                        "if none does, callers reading "
                        "the annotation throw the value "
                        "away while callers reading the "
                        "body depend on it. One of the "
                        "two is lying; annotate the "
                        "real return type or drop the "
                        "value")
            return
        if base in ("Any", "NoReturn", "Never"):
            return
        for ret in returns:
            if ret.value is None:
                self.add(
                    ret, "TY030",
                    "bare return in a function "
                    "annotated -> %s: this path "
                    "returns None where the "
                    "annotation promises a %s, and "
                    "nothing checks at runtime, so "
                    "the None travels until something "
                    "uses it as a %s. Return a value, "
                    "raise, or widen the annotation "
                    "to Optional[%s]"
                    % (base or "a value", base or "value",
                       base or "value", base or "value"))
            elif _is_none(ret.value) and \
                    not self._admits_none(ann):
                self.add(
                    ret, "TY030",
                    "returns None from a function "
                    "annotated -> %s: the annotation "
                    "does not admit None, so callers "
                    "have no reason to check for it "
                    "and the failure lands wherever "
                    "the result is used. Return a "
                    "value, raise, or annotate "
                    "Optional[%s]"
                    % (base or "a value",
                       base or "value"))
            elif ret.value is not None:
                self._check_literal_against(
                    ret, ann, ret.value,
                    "the return value of '%s'" % func.name)
        if not returns and not has_yield:
            body = func.body
            stub = len(body) == 1 and isinstance(
                body[0], (ast.Pass, ast.Raise)) or \
                (len(body) == 1 and
                 isinstance(body[0], ast.Expr) and
                 isinstance(body[0].value, ast.Constant)
                 and body[0].value.value is Ellipsis)
            abstract = "abstractmethod" in \
                _decorator_names(func) or \
                (info is not None and info.is_protocol)
            if not stub and not abstract:
                self.add(
                    func, "TY030",
                    "'%s' is annotated -> %s but "
                    "never returns: every call falls "
                    "off the end and returns None, "
                    "which the annotation says cannot "
                    "happen. If this is a stub, write "
                    "... as the body so it reads as "
                    "one; otherwise return the %s"
                    % (func.name, base or "a value",
                       base or "value"))

    # ------------------------------------------------------
    # Classes: TY015, TY016, TY024, TY025, TY028
    # ------------------------------------------------------
    def _check_classes(self, tree):
        for info in self.class_list:
            node = info.node
            for base_name in info.bases:
                if base_name in self.newtypes:
                    self.add(
                        node, "TY025",
                        "%s subclasses the NewType %s: a "
                        "NewType is a function that "
                        "returns its argument unchanged, "
                        "not a class, so this raises "
                        "TypeError at class creation (or, "
                        "with a metaclass trick, creates "
                        "something no checker accepts). "
                        "For a real subtype write a real "
                        "class; for a checked alias, "
                        "just use %s as an annotation"
                        % (info.name, base_name,
                           base_name))
            if info.is_typeddict:
                for fname, (ann, has_value, stmt) in \
                        info.fields.items():
                    if has_value and _ann_base(ann) not in (
                            "ClassVar", "Final"):
                        self.add(
                            stmt, "TY015",
                            "TypedDict field '%s' has a "
                            "default value: TypedDicts "
                            "are plain dicts at runtime "
                            "and the class body default "
                            "is not applied when you "
                            "construct one, so %s(...) "
                            "without %s produces a dict "
                            "with no %s key and the "
                            "first read raises KeyError. "
                            "Supply the value at "
                            "construction, or mark the "
                            "key NotRequired and read it "
                            "with .get()"
                            % (fname, info.name, fname,
                               fname))
            if info.is_namedtuple:
                for fname, (ann, has_value, stmt) in \
                        info.fields.items():
                    if has_value and _is_mutable_value(
                            stmt.value):
                        self.add(
                            stmt, "TY016",
                            "NamedTuple field '%s' "
                            "defaults to a mutable "
                            "value: the default is built "
                            "once and shared by every "
                            "instance that omits it, and "
                            "tuples being immutable does "
                            "not stop anyone appending "
                            "to the list inside. Default "
                            "to an immutable value (a "
                            "tuple, a frozenset) or None "
                            "and convert in a factory"
                            % fname)
            self._check_generic_unused(info)
            self._check_annotated_no_value(info)

    def _check_generic_unused(self, info):
        declared = []
        for base in info.node.bases:
            if _ann_base(base) in ("Generic", "Protocol"):
                for arg in _ann_args(base):
                    if isinstance(arg, ast.Name):
                        declared.append(arg.id)
        for param in getattr(info.node, "type_params", []):
            declared.append(param.name)
        if not declared:
            return
        used = set()
        for stmt in info.node.body:
            anns = []
            if isinstance(stmt, ast.AnnAssign):
                anns.append(stmt.annotation)
            elif isinstance(stmt, (ast.FunctionDef,
                                   ast.AsyncFunctionDef)):
                anns.extend(
                    a.annotation for a in
                    self._all_args(stmt)
                    if a.annotation is not None)
                if stmt.returns is not None:
                    anns.append(stmt.returns)
            for ann in anns:
                parsed, _ = _unquote(ann)
                for sub in ast.walk(parsed):
                    if isinstance(sub, ast.Name):
                        used.add(sub.id)
        for name in declared:
            if name not in used:
                self.add(
                    info.node, "TY024",
                    "%s is Generic[%s] but %s never "
                    "appears in any field or method "
                    "annotation in the class body: "
                    "the parameter constrains nothing, "
                    "so %s[int] and %s[str] are the "
                    "same type wearing different "
                    "labels, and callers who think "
                    "they pinned down an element type "
                    "pinned down nothing. Use %s "
                    "where the element type belongs, "
                    "or drop the Generic base"
                    % (info.name, name, name, info.name,
                       info.name, name))

    def _check_annotated_no_value(self, info):
        if info.is_dataclass or info.is_typeddict or \
                info.is_namedtuple or info.is_protocol:
            return
        if "Enum" in info.bases or "ABC" in info.bases:
            return
        assigned = set()
        read = {}
        for method in info.methods.values():
            for node in self._own_nodes(method):
                if isinstance(node, ast.Attribute) and \
                        isinstance(node.value, ast.Name) \
                        and node.value.id == "self":
                    if isinstance(node.ctx, ast.Store):
                        assigned.add(node.attr)
                    elif isinstance(node.ctx, ast.Load):
                        read.setdefault(node.attr, node)
        for fname, (ann, has_value, stmt) in \
                info.fields.items():
            if has_value or fname in assigned or \
                    fname in info.methods:
                continue
            if _ann_base(ann) in ("ClassVar", "Final"):
                continue
            if fname in read:
                self.add(
                    stmt, "TY028",
                    "'%s: %s' in the class body "
                    "creates no attribute: an "
                    "annotation without a value only "
                    "writes an entry in "
                    "__annotations__, so self.%s "
                    "(read in this class) raises "
                    "AttributeError until something "
                    "assigns it, and nothing in the "
                    "class does. Assign it in "
                    "__init__, give it a class-level "
                    "value, or make the class a "
                    "dataclass, where the annotation "
                    "really does declare a field"
                    % (fname, _ann_base(ann) or "T",
                       fname))

    # ------------------------------------------------------
    # Calls: TY008, TY011, TY012, TY013, TY014, TY016,
    # TY025, TY040, TY041
    # ------------------------------------------------------
    def _typeddict_vars(self, tree):
        """Variables known to hold a TypedDict from here."""
        out = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign) and \
                    isinstance(node.target, ast.Name):
                base = _ann_base(node.annotation)
                info = self.classes.get(base)
                if info is not None and info.is_typeddict:
                    out[node.target.id] = info
            elif isinstance(node, ast.arg) and \
                    node.annotation is not None:
                base = _ann_base(node.annotation)
                info = self.classes.get(base)
                if info is not None and info.is_typeddict:
                    out[node.arg] = info
            elif isinstance(node, ast.Assign) and \
                    isinstance(node.value, ast.Call):
                base = _short_name(node.value)
                info = self.classes.get(base)
                if info is not None and info.is_typeddict:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            out[target.id] = info
        return out

    def _newtype_vars(self, tree):
        out = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign) and \
                    isinstance(node.target, ast.Name) and \
                    _ann_base(node.annotation) in \
                    self.newtypes:
                out[node.target.id] = _ann_base(
                    node.annotation)
            elif isinstance(node, ast.arg) and \
                    node.annotation is not None and \
                    _ann_base(node.annotation) in \
                    self.newtypes:
                out[node.arg] = _ann_base(node.annotation)
        return out

    def _local_defs(self, tree):
        """Names of classes/functions defined in a function.

        get_type_hints resolves annotations against module
        globals, so a local class's forward references to
        other locals (or to itself by a name that only
        exists in the enclosing scope) cannot resolve.
        """
        out = set()
        stack = [(tree, False)]
        while stack:
            node, in_func = stack.pop()
            for child in ast.iter_child_nodes(node):
                child_in_func = in_func or isinstance(
                    node, (ast.FunctionDef,
                           ast.AsyncFunctionDef))
                if child_in_func and isinstance(
                        child, (ast.ClassDef,
                                ast.FunctionDef,
                                ast.AsyncFunctionDef)):
                    out.add(child.name)
                stack.append((child, child_in_func))
        return out

    def _has_quoted_annotations(self):
        return any(
            isinstance(root, ast.Constant) and
            isinstance(root.value, str)
            for root, _ctx in self.ann_roots)

    def _check_calls(self, tree):
        td_vars = self._typeddict_vars(tree)
        nt_vars = self._newtype_vars(tree)
        local_defs = self._local_defs(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and \
                    isinstance(node.value, ast.Name) and \
                    node.value.id in td_vars and \
                    isinstance(node.slice, ast.Constant) \
                    and isinstance(node.slice.value, str):
                self._check_typeddict_access(
                    node, td_vars[node.value.id],
                    node.slice.value)
                continue
            if isinstance(node, ast.BinOp) and \
                    isinstance(node.op, (ast.Add, ast.Sub,
                                         ast.Mult)):
                for side in (node.left, node.right):
                    bad = None
                    if isinstance(side, ast.Name) and \
                            side.id in nt_vars:
                        bad = nt_vars[side.id]
                    elif isinstance(side, ast.Call) and \
                            _short_name(side) in \
                            self.newtypes:
                        bad = _short_name(side)
                    if bad:
                        self.add(
                            node, "TY025",
                            "arithmetic on a %s value: a "
                            "NewType is only a checker "
                            "label over the underlying "
                            "type, so this computes with "
                            "the raw value and the result "
                            "is a plain %s, not a %s -- "
                            "the distinct type evaporates "
                            "at the first operation and "
                            "nothing says so. Convert "
                            "back explicitly (%s(result)) "
                            "if the result should keep "
                            "the label, or use a real "
                            "class if it needs behavior"
                            % (bad, "value", bad, bad))
                        break
                continue
            if not isinstance(node, ast.Call):
                continue
            name = _short_name(node)
            if name in ("isinstance", "issubclass") and \
                    len(node.args) >= 2:
                self._check_runtime_check(node, name)
            elif name == "cast":
                self._check_cast(node)
            elif name == "get_type_hints" and node.args:
                self._check_get_type_hints(
                    node, local_defs)
            elif name == "namedtuple":
                defaults = _kwargs(node).get("defaults")
                if isinstance(defaults, (ast.List,
                                         ast.Tuple)):
                    for elt in defaults.elts:
                        if _is_mutable_value(elt):
                            self.add(
                                elt, "TY016",
                                "namedtuple default is "
                                "a mutable value: it is "
                                "built once and shared "
                                "by every instance that "
                                "omits the field, and "
                                "the tuple's immutability "
                                "does not protect the "
                                "list inside it. Default "
                                "to an immutable value "
                                "or None")
            elif name in ("reveal_type", "assert_type") and \
                    name not in self.defined:
                self.add(
                    node, "TY041",
                    "%s() left in running code without "
                    "an import: checkers understand it "
                    "statically, but at runtime the "
                    "name does not exist unless it is "
                    "imported (typing.assert_type from "
                    "3.11, typing_extensions for "
                    "reveal_type), so this line raises "
                    "NameError when reached. It is a "
                    "debugging aid; delete it before "
                    "shipping, or import it knowingly"
                    % name)

    def _check_typeddict_access(self, node, info, key):
        if key not in info.fields:
            self.add(
                node, "TY014",
                "%s has no key %r: TypedDict keys are "
                "fixed by the class definition, so this "
                "read raises KeyError for any dict "
                "actually built as a %s, and a checker "
                "flags the unknown key. It is usually a "
                "typo or a field that was renamed in "
                "one place and not the other; the keys "
                "are: %s"
                % (info.name, key, info.name,
                   ", ".join(sorted(info.fields)) or
                   "(none)"))
            return
        ann, _has_value, _stmt = info.fields[key]
        base = _ann_base(ann)
        optional = False
        if base == "NotRequired":
            optional = True
        elif base != "Required" and \
                not info.typeddict_total():
            optional = True
        if optional:
            self.add(
                node, "TY014",
                "key %r of %s is optional (%s), so "
                "reading it with [] raises KeyError "
                "whenever the key is absent -- which "
                "the type explicitly allows. Read it "
                "with .get(%r) and handle None, or "
                "check %r in the dict first. Note the "
                "mirror trap: .get() on a required "
                "key returns Optional[...] to the "
                "checker and invites a None check "
                "that can never trigger"
                % (key, info.name,
                   "NotRequired" if base ==
                   "NotRequired" else "total=False",
                   key, key))

    def _check_runtime_check(self, node, func_name):
        target = node.args[1]
        candidates = target.elts if isinstance(
            target, ast.Tuple) else [target]
        for cand in candidates:
            if isinstance(cand, ast.Subscript):
                self.add(
                    cand, "TY012",
                    "%s() with a subscripted generic "
                    "(%s[...]): generics are erased at "
                    "runtime, so this raises TypeError "
                    "('Subscripted generics cannot be "
                    "used with class and instance "
                    "checks') the first time the branch "
                    "runs -- a checker accepts the "
                    "annotation spelling and says "
                    "nothing. Check the bare class "
                    "(%s(x, %s)) and validate the "
                    "elements separately if they matter"
                    % (func_name, _ann_base(cand) or "T",
                       func_name,
                       _ann_base(cand) or "the class"))
                continue
            name = _short_name(cand)
            if name in self.newtypes:
                self.add(
                    cand, "TY025",
                    "%s() against the NewType %s: a "
                    "NewType is a function returning "
                    "its argument, not a class, so "
                    "this raises TypeError at runtime "
                    "and the checker rejects it too. "
                    "There is no runtime trace of a "
                    "NewType to test for; check the "
                    "underlying type, or use a real "
                    "class if runtime identity matters"
                    % (func_name, name))
                continue
            info = self.classes.get(name)
            if info is None:
                continue
            if info.is_typeddict:
                self.add(
                    cand, "TY014",
                    "%s() against the TypedDict %s: a "
                    "TypedDict is a dict with a "
                    "checked shape, not a class, so "
                    "this raises TypeError ('TypedDict "
                    "does not support instance and "
                    "class checks'). Check "
                    "isinstance(x, dict) and validate "
                    "the keys, or use a dataclass / "
                    "pydantic model if runtime "
                    "identity is the point"
                    % (func_name, name))
            elif info.is_protocol:
                if not info.runtime_checkable:
                    self.add(
                        cand, "TY013",
                        "%s() against protocol %s, "
                        "which is not decorated with "
                        "@runtime_checkable: protocols "
                        "are a checker-only concept by "
                        "default, so this raises "
                        "TypeError ('Instance and class "
                        "checks can only be used with "
                        "@runtime_checkable protocols') "
                        "when the branch runs. Add "
                        "@runtime_checkable if the "
                        "runtime check is intended -- "
                        "knowing it only checks that "
                        "the methods exist, not their "
                        "signatures -- or drop the "
                        "check and trust the annotation"
                        % (func_name, name))
                elif func_name == "issubclass" and \
                        info.data_members():
                    self.add(
                        cand, "TY013",
                        "issubclass() against "
                        "@runtime_checkable protocol "
                        "%s, which has data members "
                        "(%s): runtime_checkable only "
                        "supports isinstance, and only "
                        "for method presence; issubclass "
                        "against a protocol with "
                        "non-method members raises "
                        "TypeError. Check instances, "
                        "or split the data members "
                        "into a separate protocol"
                        % (name, ", ".join(
                            info.data_members())))

    def _check_cast(self, node):
        if len(node.args) != 2:
            self.add(
                node, "TY008",
                "cast() takes exactly two arguments, "
                "cast(Type, value); this call has %d, "
                "so it raises TypeError when reached. "
                "cast is a checker directive that "
                "returns its second argument unchanged "
                "at runtime, which makes a malformed "
                "one easy to miss in testing"
                % len(node.args))
            return
        base = _ann_base(node.args[0])
        if base not in SCALAR_ANNOTATIONS:
            return
        lit = _literal_type(node.args[1])
        if lit is None or _is_none(node.args[1]):
            return
        if lit not in LITERAL_OK[base]:
            self.add(
                node, "TY008",
                "cast(%s, <%s literal>): cast does "
                "nothing at runtime -- it returns the "
                "value unchanged -- so this produces "
                "a %s that every reader and the "
                "checker now believe is a %s. cast is "
                "for values whose type you know "
                "better than the checker; casting a "
                "literal to an unrelated type is "
                "almost always the annotation or the "
                "value being wrong, now with the "
                "evidence suppressed"
                % (base, lit, lit, base))

    def _check_get_type_hints(self, node, local_defs):
        target = node.args[0]
        target_name = _short_name(target)
        if target_name in local_defs:
            self.add(
                node, "TY040",
                "get_type_hints() on %s, which is "
                "defined inside a function: "
                "annotations are resolved against "
                "the module globals (plus the class's "
                "own namespace), not the enclosing "
                "function's locals, so any forward "
                "reference to a local name -- "
                "including %s referring to itself or "
                "a sibling local class -- raises "
                "NameError here even though the "
                "annotation read fine where it was "
                "written. Local annotations are not "
                "stored the way module and class "
                "annotations are, either. Move the "
                "class to module level, pass an "
                "explicit globalns/localns, or read "
                "__annotations__ directly if the "
                "strings are enough"
                % (target_name, target_name))
        if self.future_annotations or \
                self._has_quoted_annotations():
            self.add(
                node, "TY011",
                "get_type_hints() in a file where "
                "annotations are postponed or quoted "
                "(%s): the annotations are strings "
                "until this call evaluates them, and "
                "evaluation resolves names in the "
                "module globals at call time. Names "
                "that only exist under TYPE_CHECKING, "
                "were renamed, or live in a local "
                "scope raise NameError here -- often "
                "inside a framework (dataclasses, "
                "pydantic) doing this on your behalf "
                "at import. Keep runtime-needed "
                "names importable at module level, "
                "or pass globalns/localns explicitly"
                % ("from __future__ import annotations"
                   if self.future_annotations else
                   "quoted annotations"))

    # ------------------------------------------------------
    # TypeVars and version-gated imports: TY021, TY022,
    # TY023, TY033
    # ------------------------------------------------------
    def _check_typevars(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and \
                    node.module == "typing":
                for alias in node.names:
                    version = VERSION_GATED.get(alias.name)
                    if version:
                        self.add(
                            node, "TY033",
                            "typing.%s only exists from "
                            "Python %s: on an older "
                            "interpreter this import "
                            "raises ImportError at "
                            "startup, before any of the "
                            "code it annotates runs. If "
                            "the project's floor is %s+ "
                            "this is the right spelling; "
                            "below that, import it from "
                            "typing_extensions, which "
                            "exists precisely to backport "
                            "these"
                            % (alias.name, version,
                               version))
            elif isinstance(node, ast.Attribute) and \
                    isinstance(node.value, ast.Name) and \
                    node.value.id == "typing" and \
                    node.attr in VERSION_GATED:
                self.add(
                    node, "TY033",
                    "typing.%s only exists from Python "
                    "%s: on an older interpreter this "
                    "raises AttributeError when the "
                    "annotation is evaluated. If the "
                    "floor is %s+ it is fine; below "
                    "that, typing_extensions.%s is "
                    "the backport"
                    % (node.attr,
                       VERSION_GATED[node.attr],
                       VERSION_GATED[node.attr],
                       node.attr))
        # Uses of each TypeVar name, for TY022. The
        # definition itself binds the name and holds it as
        # a string, so Load occurrences are all uses.
        uses = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and \
                    isinstance(node.ctx, ast.Load):
                uses[node.id] = uses.get(node.id, 0) + 1
        for name, (kind, call) in self.typevars.items():
            kwargs = _kwargs(call)
            if kind == "TypeVar":
                constraints = call.args[1:]
                if constraints and "bound" in kwargs:
                    self.add(
                        call, "TY021",
                        "TypeVar %s has both a bound "
                        "and value constraints: "
                        "TypeVar raises TypeError "
                        "('Bound and constraints cannot "
                        "be combined') when this line "
                        "runs. A bound says 'any subtype "
                        "of X'; constraints say 'exactly "
                        "one of these types'. Pick the "
                        "one you mean" % name)
                count = uses.get(name, 0)
                if count <= 1:
                    self.add(
                        call, "TY022",
                        "TypeVar %s is used %s in this "
                        "file: a type variable that "
                        "appears once constrains "
                        "nothing -- it does not tie an "
                        "input to an output or an "
                        "element to a container -- so "
                        "the signature promises a "
                        "relationship that is not "
                        "there. Use the concrete type "
                        "(or object, if anything goes), "
                        "or use %s in the second place "
                        "it was meant for. If %s is "
                        "exported for other modules to "
                        "use, this one is a false alarm"
                        % (name,
                           "once" if count == 1
                           else "nowhere", name, name))
            covariant = kwargs.get("covariant")
            contravariant = kwargs.get("contravariant")
            cov = isinstance(covariant, ast.Constant) and \
                covariant.value is True
            contra = isinstance(contravariant,
                                ast.Constant) and \
                contravariant.value is True
            if cov and contra:
                self.add(
                    call, "TY023",
                    "%s is both covariant and "
                    "contravariant: TypeVar raises "
                    "ValueError when this line runs, "
                    "because a type parameter cannot "
                    "vary in both directions at once "
                    "-- that is invariance, which is "
                    "the default. Drop both flags for "
                    "invariant, keep one for the "
                    "direction you mean" % name)
            elif name.endswith("_co") and not cov:
                self.add(
                    call, "TY023",
                    "%s is named like a covariant "
                    "type variable (the _co suffix is "
                    "the convention) but is not "
                    "declared covariant=True: readers "
                    "and checkers will assume "
                    "%s-bearing types vary with their "
                    "element type, and they do not. "
                    "Add covariant=True, or rename it "
                    "so the name stops promising "
                    "variance the declaration does "
                    "not have" % (name, name))
            elif name.endswith("_contra") and not contra:
                self.add(
                    call, "TY023",
                    "%s is named like a "
                    "contravariant type variable "
                    "(the _contra suffix is the "
                    "convention) but is not declared "
                    "contravariant=True: the name "
                    "promises variance the "
                    "declaration does not have, and "
                    "anyone reasoning from the name "
                    "will get subtyping backwards. "
                    "Add contravariant=True, or "
                    "rename it" % name)
            elif cov and name.endswith("_contra"):
                self.add(
                    call, "TY023",
                    "%s is declared covariant=True "
                    "but named _contra, the "
                    "contravariant convention: the "
                    "name and the declaration point "
                    "in opposite directions, and "
                    "subtyping reasoning from either "
                    "one will contradict the other. "
                    "Make them agree" % name)
            elif contra and name.endswith("_co"):
                self.add(
                    call, "TY023",
                    "%s is declared "
                    "contravariant=True but named "
                    "_co, the covariant convention: "
                    "the name and the declaration "
                    "point in opposite directions. "
                    "Make them agree" % name)

    # ------------------------------------------------------
    # TY036: overloads with no implementation
    # ------------------------------------------------------
    def _check_overloads(self, tree):
        bodies = [tree.body]
        for node in ast.walk(tree):
            if isinstance(node, (ast.ClassDef,
                                 ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
                bodies.append(node.body)
        for body in bodies:
            overloads = {}
            implemented = set()
            for stmt in body:
                if not isinstance(stmt, (ast.FunctionDef,
                                         ast.AsyncFunctionDef)):
                    continue
                if "overload" in _decorator_names(stmt):
                    overloads.setdefault(
                        stmt.name, []).append(stmt)
                else:
                    implemented.add(stmt.name)
            for name, defs in overloads.items():
                if name not in implemented:
                    self.add(
                        defs[-1], "TY036",
                        "@overload definitions of %s "
                        "with no implementation: the "
                        "overloads are checker-only "
                        "signatures whose bodies never "
                        "run, so at runtime %s is "
                        "whatever the last overload "
                        "body does -- usually raise "
                        "NotImplementedError or return "
                        "None -- for every call, "
                        "including the ones the "
                        "overloads promise to handle. "
                        "Add the undecorated "
                        "implementation def after the "
                        "overloads; it is the only one "
                        "that executes"
                        % (name, name))


def scan_text(text, filename="<stdin>"):
    """Scan Python source *text* and return a list of Finding.

    A file that does not parse yields one ``TY001`` finding
    rather than an exception or a silent skip.
    """
    return _Scanner(text, filename).run()


def scan_file(path):
    """Read and scan one file. Raises OSError if unreadable."""
    with open(path, "rb") as fh:
        raw = fh.read()
    return scan_text(raw.decode("utf-8", errors="replace"),
                     filename=path)


def _collect_paths(paths):
    """Expand directories to their *.py files, recursively."""
    files = []
    errors = []
    for path in paths:
        if path == "-":
            files.append(path)
        elif os.path.isdir(path):
            found = []
            for root, dirs, names in os.walk(path):
                dirs[:] = sorted(d for d in dirs
                                 if d not in SKIP_DIRS)
                for name in sorted(names):
                    if name.endswith(".py"):
                        found.append(os.path.join(root, name))
            if not found:
                errors.append("typing-traps: no *.py files "
                              "under %s" % path)
            files.extend(found)
        elif os.path.isfile(path):
            files.append(path)
        else:
            errors.append(
                "typing-traps: %s: no such file or directory"
                % path)
    return files, errors


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="typing-traps",
        description="Scan Python for typing mistakes that "
                    "nothing complains about: literal "
                    "values contradicting their "
                    "annotation, None defaults on "
                    "non-Optional parameters, mutable "
                    "argument defaults, subscripted "
                    "generics in isinstance, protocols "
                    "that are not runtime-checkable, "
                    "blanket type: ignore comments, "
                    "redundant unions, single-use "
                    "TypeVars, Final reassignment, "
                    "return annotations the body does "
                    "not honor, and more. It complements "
                    "mypy/pyright rather than replacing "
                    "them. Exit code: 0 clean (info "
                    "findings don't count), 1 warning "
                    "or error findings, 2 usage problems "
                    "or unreadable files.")
    parser.add_argument("paths", nargs="*", metavar="PATH",
                        help="Python files to scan; a "
                             "directory is scanned "
                             "recursively for *.py, and - "
                             "reads standard input")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable JSON output")
    parser.add_argument("--format", choices=("text", "json"),
                        default=None, help="output format")
    parser.add_argument(
        "--min-severity",
        choices=("error", "warning", "info"),
        default="info",
        help="only report findings at this severity or "
             "above (default: info, i.e. everything); "
             "filtered-out findings do not affect the "
             "exit code")
    parser.add_argument("--version", action="version",
                        version="typing-traps " + __version__)
    args = parser.parse_args(argv)
    if not args.paths:
        parser.error("give at least one Python file, "
                     "directory, or - for stdin")
    as_json = args.json or args.format == "json"
    min_rank = SEVERITY_RANK[args.min_severity]

    files, errors = _collect_paths(args.paths)
    for message in errors:
        print(message, file=sys.stderr)
    unreadable = bool(errors)

    all_findings = []
    scanned = 0
    for path in files:
        try:
            if path == "-":
                found = scan_text(sys.stdin.read(),
                                  filename="<stdin>")
            else:
                found = scan_file(path)
        except OSError as exc:
            print("typing-traps: %s: %s"
                  % (path, exc.strerror or exc),
                  file=sys.stderr)
            unreadable = True
            continue
        scanned += 1
        all_findings.extend(
            f for f in found
            if SEVERITY_RANK[f.severity] <= min_rank)

    counts = {"error": 0, "warning": 0, "info": 0}
    for finding in all_findings:
        counts[finding.severity] += 1

    if as_json:
        print(json.dumps({
            "files": scanned,
            "findings": [f.as_dict() for f in all_findings],
            "summary": counts,
        }, indent=2, ensure_ascii=True))
    else:
        for finding in all_findings:
            print(finding)
        print("typing-traps: %d file(s), %d error(s), %d "
              "warning(s), %d info"
              % (scanned, counts["error"],
                 counts["warning"], counts["info"]))

    if unreadable:
        return 2
    if counts["error"] or counts["warning"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
