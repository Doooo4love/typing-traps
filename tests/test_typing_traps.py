import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from typing_traps import RULES, main, scan_file, scan_text  # noqa: E402
from typing_traps.cli import SEVERITIES  # noqa: E402


def codes(source, filename="<stdin>"):
    return [f.code for f in scan_text(source, filename=filename)]


def run_cli(argv, stdin_text=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        if stdin_text is None:
            rc = main(argv)
        else:
            with mock.patch.object(sys, "stdin",
                                   io.StringIO(stdin_text)):
                rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


class SyntaxErrorRule(unittest.TestCase):
    def test_unparseable(self):
        self.assertIn("TY001", codes("def broken(:\n"))

    def test_clean(self):
        self.assertNotIn("TY001", codes("x = 1\n"))

    def test_annotated_clean(self):
        src = "def f(x: int) -> int:\n    return x\n"
        self.assertNotIn("TY001", codes(src))


class LiteralTypeMismatch(unittest.TestCase):
    def test_str_for_int(self):
        self.assertIn("TY002", codes('x: int = "three"\n'))

    def test_int_for_str(self):
        self.assertIn("TY002", codes("x: str = 1\n"))

    def test_list_for_dict(self):
        self.assertIn("TY002", codes("x: dict = []\n"))

    def test_return_mismatch(self):
        src = "def f() -> str:\n    return 1\n"
        self.assertIn("TY002", codes(src))

    def test_matching_literal_ok(self):
        self.assertNotIn("TY002", codes("x: int = 1\n"))

    def test_int_for_float_ok(self):
        # PEP 484 numeric tower: int satisfies float.
        self.assertNotIn("TY002", codes("x: float = 1\n"))

    def test_variable_value_not_judged(self):
        self.assertNotIn("TY002", codes("y = 'a'\nx: int = y\n"))


class NoneDefaultNonOptional(unittest.TestCase):
    def test_param_none_default(self):
        src = "def f(retries: int = None):\n    pass\n"
        self.assertIn("TY003", codes(src))

    def test_assignment_none(self):
        self.assertIn("TY003", codes("name: str = None\n"))

    def test_optional_ok(self):
        src = ("from typing import Optional\n"
               "def f(x: Optional[int] = None):\n    pass\n")
        self.assertNotIn("TY003", codes(src))

    def test_pipe_none_ok(self):
        src = ("from __future__ import annotations\n"
               "def f(x: int | None = None):\n    pass\n")
        self.assertNotIn("TY003", codes(src))

    def test_real_default_ok(self):
        src = "def f(x: int = 3):\n    pass\n"
        self.assertNotIn("TY003", codes(src))


class MutableArgumentDefault(unittest.TestCase):
    def test_list_default(self):
        src = "def f(tags=[]):\n    pass\n"
        self.assertIn("TY004", codes(src))

    def test_dict_default_annotated(self):
        src = "def f(cache: dict = {}):\n    pass\n"
        self.assertIn("TY004", codes(src))

    def test_set_call_default(self):
        src = "def f(seen=set()):\n    pass\n"
        self.assertIn("TY004", codes(src))

    def test_kwonly_mutable(self):
        src = "def f(*, tags=[]):\n    pass\n"
        self.assertIn("TY004", codes(src))

    def test_none_sentinel_ok(self):
        src = "def f(tags=None):\n    pass\n"
        self.assertNotIn("TY004", codes(src))

    def test_tuple_default_ok(self):
        src = "def f(tags=()):\n    pass\n"
        self.assertNotIn("TY004", codes(src))


class DeprecatedTypingSpelling(unittest.TestCase):
    def test_list_from_typing(self):
        src = "from typing import List\nx: List[int] = []\n"
        self.assertIn("TY005", codes(src))

    def test_typing_dict_attribute(self):
        src = "import typing\nx: typing.Dict[str, int] = {}\n"
        self.assertIn("TY005", codes(src))

    def test_builtin_generic_ok(self):
        self.assertNotIn("TY005", codes("x: list[int] = []\n"))

    def test_own_class_named_list_ok(self):
        src = "class List:\n    pass\nx: List\n"
        self.assertNotIn("TY005", codes(src))

    def test_collections_callable_ok(self):
        src = ("from collections.abc import Callable\n"
               "x: Callable[[int], str]\n")
        self.assertNotIn("TY005", codes(src))


class BareGenericAnnotation(unittest.TestCase):
    def test_bare_list(self):
        self.assertIn("TY006", codes("x: list = []\n"))

    def test_bare_dict_param(self):
        src = "def f(cache: dict):\n    pass\n"
        self.assertIn("TY006", codes(src))

    def test_parameterized_ok(self):
        self.assertNotIn("TY006", codes("x: list[int] = []\n"))

    def test_scalar_ok(self):
        self.assertNotIn("TY006", codes("x: int = 1\n"))


class AnyAnnotation(unittest.TestCase):
    def test_bare_any(self):
        src = "from typing import Any\nx: Any = None\n"
        self.assertIn("TY007", codes(src))

    def test_dict_any_leak(self):
        src = "from typing import Any\nx: dict[str, Any] = {}\n"
        self.assertIn("TY007", codes(src))

    def test_dict_any_reported_once(self):
        src = "from typing import Any\nx: dict[str, Any] = {}\n"
        self.assertEqual(codes(src).count("TY007"), 1)

    def test_object_ok(self):
        self.assertNotIn("TY007", codes("x: object = None\n"))

    def test_coroutine_any_any_ok(self):
        src = ("from collections.abc import Coroutine\n"
               "from typing import Any\n"
               "def f() -> Coroutine[Any, Any, int]:\n"
               "    ...\n")
        self.assertNotIn("TY007", codes(src))


class CastLiteralMismatch(unittest.TestCase):
    def test_cast_str_literal_to_int(self):
        src = "from typing import cast\nx = cast(int, 'three')\n"
        self.assertIn("TY008", codes(src))

    def test_cast_int_literal_to_str(self):
        src = "from typing import cast\nx = cast(str, 1)\n"
        self.assertIn("TY008", codes(src))

    def test_cast_wrong_arity(self):
        src = "from typing import cast\nx = cast(int)\n"
        self.assertIn("TY008", codes(src))

    def test_cast_variable_ok(self):
        src = "from typing import cast\ny = 'a'\nx = cast(int, y)\n"
        self.assertNotIn("TY008", codes(src))

    def test_cast_matching_literal_ok(self):
        src = "from typing import cast\nx = cast(float, 1)\n"
        self.assertNotIn("TY008", codes(src))


class TypeIgnoreBlanket(unittest.TestCase):
    def test_blanket(self):
        self.assertIn("TY009", codes("x = 1  # type: ignore\n"))

    def test_coded_ok(self):
        src = "x = 1  # type: ignore[assignment]\n"
        self.assertNotIn("TY009", codes(src))

    def test_plain_comment_ok(self):
        self.assertNotIn("TY009", codes("x = 1  # ignore this\n"))

    def test_string_is_not_a_comment(self):
        src = 'x = "# type: ignore"\n'
        self.assertNotIn("TY009", codes(src))


class TypeIgnoreMalformed(unittest.TestCase):
    def test_empty_brackets(self):
        self.assertIn("TY010", codes("x = 1  # type: ignore[]\n"))

    def test_garbled_codes(self):
        src = "x = 1  # type: ignore[not a code]\n"
        self.assertIn("TY010", codes(src))

    def test_unclosed_bracket(self):
        src = "x = 1  # type: ignore[assignment\n"
        self.assertIn("TY010", codes(src))

    def test_multiple_codes_ok(self):
        src = "x = 1  # type: ignore[assignment, arg-type]\n"
        self.assertNotIn("TY010", codes(src))


class FutureAnnotationsRuntimeEval(unittest.TestCase):
    def test_future_plus_get_type_hints(self):
        src = ("from __future__ import annotations\n"
               "from typing import get_type_hints\n"
               "def f(x: int) -> int:\n    return x\n"
               "hints = get_type_hints(f)\n")
        self.assertIn("TY011", codes(src))

    def test_quoted_plus_get_type_hints(self):
        src = ("from typing import get_type_hints\n"
               "def f(x: 'int') -> int:\n    return x\n"
               "hints = get_type_hints(f)\n")
        self.assertIn("TY011", codes(src))

    def test_plain_get_type_hints_ok(self):
        src = ("from typing import get_type_hints\n"
               "def f(x: int) -> int:\n    return x\n"
               "hints = get_type_hints(f)\n")
        self.assertNotIn("TY011", codes(src))

    def test_future_without_call_ok(self):
        src = ("from __future__ import annotations\n"
               "def f(x: int) -> int:\n    return x\n")
        self.assertNotIn("TY011", codes(src))


class SubscriptedGenericRuntimeCheck(unittest.TestCase):
    def test_isinstance_list_int(self):
        src = "x = []\nok = isinstance(x, list[int])\n"
        self.assertIn("TY012", codes(src))

    def test_issubclass_dict(self):
        src = "ok = issubclass(dict, dict[str, int])\n"
        self.assertIn("TY012", codes(src))

    def test_tuple_of_checks(self):
        src = "ok = isinstance(x, (int, list[int]))\n"
        self.assertIn("TY012", codes(src))

    def test_bare_class_ok(self):
        self.assertNotIn("TY012", codes("ok = isinstance(x, list)\n"))

    def test_pipe_union_ok(self):
        src = "ok = isinstance(x, int | str)\n"
        self.assertNotIn("TY012", codes(src))


class ProtocolNotRuntimeCheckable(unittest.TestCase):
    def test_isinstance_protocol(self):
        src = ("from typing import Protocol\n"
               "class Sink(Protocol):\n"
               "    def write(self, data): ...\n"
               "ok = isinstance(obj, Sink)\n")
        self.assertIn("TY013", codes(src))

    def test_issubclass_data_protocol(self):
        src = ("from typing import Protocol, runtime_checkable\n"
               "@runtime_checkable\n"
               "class Named(Protocol):\n"
               "    name: str\n"
               "    def label(self): ...\n"
               "ok = issubclass(cls, Named)\n")
        self.assertIn("TY013", codes(src))

    def test_runtime_checkable_isinstance_ok(self):
        src = ("from typing import Protocol, runtime_checkable\n"
               "@runtime_checkable\n"
               "class Sink(Protocol):\n"
               "    def write(self, data): ...\n"
               "ok = isinstance(obj, Sink)\n")
        self.assertNotIn("TY013", codes(src))

    def test_plain_class_ok(self):
        src = "class Sink:\n    pass\nok = isinstance(obj, Sink)\n"
        self.assertNotIn("TY013", codes(src))


class TypedDictMisuse(unittest.TestCase):
    def test_total_false_subscript(self):
        src = ("from typing import TypedDict\n"
               "class Invoice(TypedDict, total=False):\n"
               "    number: str\n"
               "def f(inv: Invoice):\n"
               "    return inv['number']\n")
        self.assertIn("TY014", codes(src))

    def test_notrequired_subscript(self):
        src = ("from typing import TypedDict\n"
               "from typing_extensions import NotRequired\n"
               "class Invoice(TypedDict):\n"
               "    number: str\n"
               "    note: NotRequired[str]\n"
               "def f(inv: Invoice):\n"
               "    return inv['note']\n")
        self.assertIn("TY014", codes(src))

    def test_unknown_key(self):
        src = ("from typing import TypedDict\n"
               "class Invoice(TypedDict):\n"
               "    number: str\n"
               "def f(inv: Invoice):\n"
               "    return inv['numbr']\n")
        self.assertIn("TY014", codes(src))

    def test_isinstance_typeddict(self):
        src = ("from typing import TypedDict\n"
               "class Invoice(TypedDict):\n"
               "    number: str\n"
               "ok = isinstance(obj, Invoice)\n")
        self.assertIn("TY014", codes(src))

    def test_required_key_subscript_ok(self):
        src = ("from typing import TypedDict\n"
               "class Invoice(TypedDict):\n"
               "    number: str\n"
               "def f(inv: Invoice):\n"
               "    return inv['number']\n")
        self.assertNotIn("TY014", codes(src))

    def test_get_optional_ok(self):
        src = ("from typing import TypedDict\n"
               "class Invoice(TypedDict, total=False):\n"
               "    number: str\n"
               "def f(inv: Invoice):\n"
               "    return inv.get('number')\n")
        self.assertNotIn("TY014", codes(src))


class TypedDictFieldDefault(unittest.TestCase):
    def test_field_default(self):
        src = ("from typing import TypedDict\n"
               "class Receipt(TypedDict):\n"
               "    paid: bool = False\n")
        self.assertIn("TY015", codes(src))

    def test_no_default_ok(self):
        src = ("from typing import TypedDict\n"
               "class Receipt(TypedDict):\n"
               "    paid: bool\n")
        self.assertNotIn("TY015", codes(src))

    def test_plain_class_default_ok(self):
        src = "class Receipt:\n    paid: bool = False\n"
        self.assertNotIn("TY015", codes(src))


class NamedTupleMutableDefault(unittest.TestCase):
    def test_mutable_field_default(self):
        src = ("from typing import NamedTuple\n"
               "class Point(NamedTuple):\n"
               "    x: int\n"
               "    trail: list[int] = []\n")
        self.assertIn("TY016", codes(src))

    def test_namedtuple_function_defaults(self):
        src = ("from collections import namedtuple\n"
               "Point = namedtuple('Point', ['x', 'trail'], "
               "defaults=[0, []])\n")
        self.assertIn("TY016", codes(src))

    def test_tuple_default_ok(self):
        src = ("from typing import NamedTuple\n"
               "class Point(NamedTuple):\n"
               "    trail: tuple[int, ...] = ()\n")
        self.assertNotIn("TY016", codes(src))

    def test_int_default_ok(self):
        src = ("from typing import NamedTuple\n"
               "class Point(NamedTuple):\n"
               "    x: int = 0\n")
        self.assertNotIn("TY016", codes(src))


class LiteralDuplicateValues(unittest.TestCase):
    def test_duplicate_str(self):
        src = "from typing import Literal\nx: Literal['a', 'a']\n"
        self.assertIn("TY017", codes(src))

    def test_true_one_collapse(self):
        src = "from typing import Literal\nx: Literal[True, 1]\n"
        self.assertIn("TY017", codes(src))

    def test_int_float_collapse(self):
        src = "from typing import Literal\nx: Literal[1, 1.0]\n"
        self.assertIn("TY017", codes(src))

    def test_distinct_ok(self):
        src = "from typing import Literal\nx: Literal['a', 'b']\n"
        self.assertNotIn("TY017", codes(src))

    def test_distinct_ints_ok(self):
        src = "from typing import Literal\nx: Literal[1, 2]\n"
        self.assertNotIn("TY017", codes(src))


class RedundantUnion(unittest.TestCase):
    def test_optional_optional(self):
        src = ("from typing import Optional\n"
               "x: Optional[Optional[int]] = None\n")
        self.assertIn("TY018", codes(src))

    def test_union_duplicate(self):
        src = "from typing import Union\nx: Union[int, int]\n"
        self.assertIn("TY018", codes(src))

    def test_union_int_bool(self):
        src = "from typing import Union\nx: Union[int, bool]\n"
        self.assertIn("TY018", codes(src))

    def test_pipe_duplicate(self):
        src = ("from __future__ import annotations\n"
               "x: int | int\n")
        self.assertIn("TY018", codes(src))

    def test_optional_ok(self):
        src = "from typing import Optional\nx: Optional[int]\n"
        self.assertNotIn("TY018", codes(src))

    def test_union_distinct_ok(self):
        src = "from typing import Union\nx: Union[int, str]\n"
        self.assertNotIn("TY018", codes(src))


class BareCallableAnnotation(unittest.TestCase):
    def test_bare_callable(self):
        src = "from collections.abc import Callable\nx: Callable\n"
        self.assertIn("TY019", codes(src))

    def test_signed_callable_ok(self):
        src = ("from collections.abc import Callable\n"
               "x: Callable[[int], str]\n")
        self.assertNotIn("TY019", codes(src))

    def test_ellipsis_callable_ok(self):
        src = ("from collections.abc import Callable\n"
               "x: Callable[..., int]\n")
        self.assertNotIn("TY019", codes(src))


class CallableMalformed(unittest.TestCase):
    def test_flat_arguments(self):
        src = ("from collections.abc import Callable\n"
               "x: Callable[int, str]\n")
        self.assertIn("TY020", codes(src))

    def test_missing_result(self):
        src = ("from collections.abc import Callable\n"
               "x: Callable[[int]]\n")
        self.assertIn("TY020", codes(src))

    def test_reversed(self):
        src = ("from collections.abc import Callable\n"
               "x: Callable[str, [int]]\n")
        self.assertIn("TY020", codes(src))

    def test_correct_ok(self):
        src = ("from collections.abc import Callable\n"
               "x: Callable[[int], str]\n")
        self.assertNotIn("TY020", codes(src))

    def test_paramspec_ok(self):
        src = ("from collections.abc import Callable\n"
               "from typing import ParamSpec\n"
               "P = ParamSpec('P')\n"
               "x: Callable[P, int]\n")
        self.assertNotIn("TY020", codes(src))


class TypeVarBoundAndConstraints(unittest.TestCase):
    def test_bound_and_constraints(self):
        src = ("from typing import TypeVar\n"
               "T = TypeVar('T', int, str, bound=object)\n")
        self.assertIn("TY021", codes(src))

    def test_bound_only_ok(self):
        src = ("from typing import TypeVar\n"
               "T = TypeVar('T', bound=object)\n"
               "def f(x: T) -> T:\n    return x\n")
        self.assertNotIn("TY021", codes(src))

    def test_constraints_only_ok(self):
        src = ("from typing import TypeVar\n"
               "T = TypeVar('T', int, str)\n"
               "def f(x: T) -> T:\n    return x\n")
        self.assertNotIn("TY021", codes(src))


class TypeVarSingleUse(unittest.TestCase):
    def test_single_use(self):
        src = ("from typing import TypeVar\n"
               "T = TypeVar('T')\n"
               "def f(x: T) -> int:\n    return 1\n")
        self.assertIn("TY022", codes(src))

    def test_unused(self):
        src = "from typing import TypeVar\nT = TypeVar('T')\n"
        self.assertIn("TY022", codes(src))

    def test_used_twice_ok(self):
        src = ("from typing import TypeVar\n"
               "T = TypeVar('T')\n"
               "def f(x: T) -> T:\n    return x\n")
        self.assertNotIn("TY022", codes(src))

    def test_paramspec_single_use_ok(self):
        src = ("from collections.abc import Callable\n"
               "from typing import ParamSpec\n"
               "P = ParamSpec('P')\n"
               "x: Callable[P, int]\n")
        self.assertNotIn("TY022", codes(src))


class TypeVarVarianceMisuse(unittest.TestCase):
    def test_co_name_without_covariant(self):
        src = "from typing import TypeVar\nT_co = TypeVar('T_co')\n"
        self.assertIn("TY023", codes(src))

    def test_contra_name_without_contravariant(self):
        src = ("from typing import TypeVar\n"
               "T_contra = TypeVar('T_contra')\n")
        self.assertIn("TY023", codes(src))

    def test_both_variances(self):
        src = ("from typing import TypeVar\n"
               "T = TypeVar('T', covariant=True, "
               "contravariant=True)\n")
        self.assertIn("TY023", codes(src))

    def test_co_declared_ok(self):
        src = ("from typing import TypeVar\n"
               "T_co = TypeVar('T_co', covariant=True)\n")
        self.assertNotIn("TY023", codes(src))

    def test_plain_name_ok(self):
        src = "from typing import TypeVar\nT = TypeVar('T')\n"
        self.assertNotIn("TY023", codes(src))


class GenericUnusedTypeVar(unittest.TestCase):
    def test_unused_generic_param(self):
        src = ("from typing import Generic, TypeVar\n"
               "T = TypeVar('T')\n"
               "class Box(Generic[T]):\n"
               "    def __init__(self, value: object):\n"
               "        self.value = value\n")
        self.assertIn("TY024", codes(src))

    def test_used_in_field_ok(self):
        src = ("from typing import Generic, TypeVar\n"
               "T = TypeVar('T')\n"
               "class Box(Generic[T]):\n"
               "    value: T\n")
        self.assertNotIn("TY024", codes(src))

    def test_used_in_method_ok(self):
        src = ("from typing import Generic, TypeVar\n"
               "T = TypeVar('T')\n"
               "class Box(Generic[T]):\n"
               "    def get(self) -> T:\n"
               "        ...\n")
        self.assertNotIn("TY024", codes(src))

    def test_plain_class_ok(self):
        src = "class Box:\n    value: int = 0\n"
        self.assertNotIn("TY024", codes(src))


class NewTypeMisuse(unittest.TestCase):
    def test_isinstance_newtype(self):
        src = ("from typing import NewType\n"
               "UserId = NewType('UserId', int)\n"
               "ok = isinstance(x, UserId)\n")
        self.assertIn("TY025", codes(src))

    def test_subclass_newtype(self):
        src = ("from typing import NewType\n"
               "UserId = NewType('UserId', int)\n"
               "class AdminId(UserId):\n    pass\n")
        self.assertIn("TY025", codes(src))

    def test_arithmetic_on_newtype(self):
        src = ("from typing import NewType\n"
               "UserId = NewType('UserId', int)\n"
               "def f(first: UserId, second: UserId):\n"
               "    return first + second\n")
        self.assertIn("TY025", codes(src))

    def test_construction_ok(self):
        src = ("from typing import NewType\n"
               "UserId = NewType('UserId', int)\n"
               "uid = UserId(1)\n")
        self.assertNotIn("TY025", codes(src))

    def test_isinstance_underlying_ok(self):
        src = ("from typing import NewType\n"
               "UserId = NewType('UserId', int)\n"
               "ok = isinstance(x, int)\n")
        self.assertNotIn("TY025", codes(src))


class FinalReassignment(unittest.TestCase):
    def test_module_final_reassigned(self):
        src = ("from typing import Final\n"
               "MAX: Final = 3\nMAX = 5\n")
        self.assertIn("TY026", codes(src))

    def test_attribute_final_reassigned(self):
        src = ("from typing import Final\n"
               "class Config:\n"
               "    limit: Final[int] = 10\n"
               "    def relax(self):\n"
               "        self.limit = 100\n")
        self.assertIn("TY026", codes(src))

    def test_final_kept_ok(self):
        src = "from typing import Final\nMAX: Final = 3\n"
        self.assertNotIn("TY026", codes(src))

    def test_final_set_in_init_ok(self):
        src = ("from typing import Final\n"
               "class Config:\n"
               "    limit: Final[int]\n"
               "    def __init__(self):\n"
               "        self.limit = 10\n")
        self.assertNotIn("TY026", codes(src))


class ClassVarMutableShared(unittest.TestCase):
    def test_classvar_list(self):
        src = ("from typing import ClassVar\n"
               "class Registry:\n"
               "    entries: ClassVar[list] = []\n")
        self.assertIn("TY027", codes(src))

    def test_classvar_dict(self):
        src = ("from typing import ClassVar\n"
               "class Registry:\n"
               "    cache: ClassVar[dict] = {}\n")
        self.assertIn("TY027", codes(src))

    def test_classvar_int_ok(self):
        src = ("from typing import ClassVar\n"
               "class Registry:\n"
               "    limit: ClassVar[int] = 10\n")
        self.assertNotIn("TY027", codes(src))

    def test_plain_field_not_classvar(self):
        src = "class Registry:\n    entries: list = []\n"
        self.assertNotIn("TY027", codes(src))


class AnnotatedAttributeNoValue(unittest.TestCase):
    def test_read_never_assigned(self):
        src = ("class Registry:\n"
               "    count: int\n"
               "    def bump(self):\n"
               "        return self.count + 1\n")
        self.assertIn("TY028", codes(src))

    def test_assigned_in_init_ok(self):
        src = ("class Registry:\n"
               "    count: int\n"
               "    def __init__(self):\n"
               "        self.count = 0\n"
               "    def bump(self):\n"
               "        return self.count + 1\n")
        self.assertNotIn("TY028", codes(src))

    def test_dataclass_field_ok(self):
        src = ("from dataclasses import dataclass\n"
               "@dataclass\n"
               "class Registry:\n"
               "    count: int\n"
               "    def bump(self):\n"
               "        return self.count + 1\n")
        self.assertNotIn("TY028", codes(src))

    def test_value_given_ok(self):
        src = ("class Registry:\n"
               "    count: int = 0\n"
               "    def bump(self):\n"
               "        return self.count + 1\n")
        self.assertNotIn("TY028", codes(src))

    def test_never_read_ok(self):
        src = "class Registry:\n    count: int\n"
        self.assertNotIn("TY028", codes(src))


class NoneReturnReturnsValue(unittest.TestCase):
    def test_returns_value(self):
        src = "def f() -> None:\n    return 1\n"
        self.assertIn("TY029", codes(src))

    def test_bare_return_ok(self):
        src = "def f() -> None:\n    return\n"
        self.assertNotIn("TY029", codes(src))

    def test_return_none_ok(self):
        src = "def f() -> None:\n    return None\n"
        self.assertNotIn("TY029", codes(src))

    def test_int_return_ok(self):
        src = "def f() -> int:\n    return 1\n"
        self.assertNotIn("TY029", codes(src))


class AnnotatedReturnMissingValue(unittest.TestCase):
    def test_bare_return(self):
        src = ("def f(text) -> int:\n"
               "    if not text:\n        return\n"
               "    return len(text)\n")
        self.assertIn("TY030", codes(src))

    def test_return_none(self):
        src = "def f() -> int:\n    return None\n"
        self.assertIn("TY030", codes(src))

    def test_no_return_at_all(self):
        src = "def f() -> str:\n    print('hi')\n"
        self.assertIn("TY030", codes(src))

    def test_optional_return_none_ok(self):
        src = ("from typing import Optional\n"
               "def f() -> Optional[int]:\n"
               "    return None\n")
        self.assertNotIn("TY030", codes(src))

    def test_stub_ok(self):
        src = "def f() -> int:\n    ...\n"
        self.assertNotIn("TY030", codes(src))

    def test_abstract_ok(self):
        src = ("from abc import abstractmethod\n"
               "class Base:\n"
               "    @abstractmethod\n"
               "    def f(self) -> int:\n"
               "        pass\n")
        self.assertNotIn("TY030", codes(src))


class AsyncCoroutineAnnotation(unittest.TestCase):
    def test_async_coroutine(self):
        src = ("from collections.abc import Coroutine\n"
               "from typing import Any\n"
               "async def f() -> Coroutine[Any, Any, int]:\n"
               "    return 1\n")
        self.assertIn("TY031", codes(src))

    def test_async_awaitable(self):
        src = ("from collections.abc import Awaitable\n"
               "async def f() -> Awaitable[int]:\n"
               "    return 1\n")
        self.assertIn("TY031", codes(src))

    def test_async_plain_ok(self):
        src = "async def f() -> int:\n    return 1\n"
        self.assertNotIn("TY031", codes(src))

    def test_sync_returning_coroutine_ok(self):
        src = ("from collections.abc import Coroutine\n"
               "from typing import Any\n"
               "def f() -> Coroutine[Any, Any, int]:\n"
               "    ...\n")
        self.assertNotIn("TY031", codes(src))


class IteratorYieldMismatch(unittest.TestCase):
    def test_list_annotation_yields(self):
        src = ("def f() -> list[int]:\n"
               "    yield 1\n")
        self.assertIn("TY032", codes(src))

    def test_iterator_no_yield(self):
        src = ("from collections.abc import Iterator\n"
               "def f() -> Iterator[int]:\n"
               "    return [1, 2]\n")
        self.assertIn("TY032", codes(src))

    def test_iterator_yields_ok(self):
        src = ("from collections.abc import Iterator\n"
               "def f() -> Iterator[int]:\n"
               "    yield 1\n")
        self.assertNotIn("TY032", codes(src))

    def test_iterator_returns_iter_ok(self):
        src = ("from collections.abc import Iterator\n"
               "def f() -> Iterator[int]:\n"
               "    return iter([1, 2])\n")
        self.assertNotIn("TY032", codes(src))

    def test_list_returns_list_ok(self):
        src = "def f() -> list[int]:\n    return [1]\n"
        self.assertNotIn("TY032", codes(src))


class VersionGatedTypingImport(unittest.TestCase):
    def test_self_from_typing(self):
        src = "from typing import Self\n"
        self.assertIn("TY033", codes(src))

    def test_typing_attribute(self):
        src = "import typing\nx: typing.ParamSpec\n"
        self.assertIn("TY033", codes(src))

    def test_typing_extensions_ok(self):
        src = "from typing_extensions import Self\n"
        self.assertNotIn("TY033", codes(src))

    def test_old_typing_name_ok(self):
        src = "from typing import Optional\nx: Optional[int]\n"
        self.assertNotIn("TY033", codes(src))


class PipeUnionRuntimeEval(unittest.TestCase):
    def test_pipe_annotation_no_future(self):
        src = "def f(x: int | str):\n    pass\n"
        self.assertIn("TY034", codes(src))

    def test_alias_pipe_with_future(self):
        src = ("from __future__ import annotations\n"
               "Alias = int | str\n")
        self.assertIn("TY034", codes(src))

    def test_pipe_annotation_with_future_ok(self):
        src = ("from __future__ import annotations\n"
               "def f(x: int | str):\n    pass\n")
        self.assertNotIn("TY034", codes(src))

    def test_union_spelling_ok(self):
        src = ("from typing import Union\n"
               "def f(x: Union[int, str]):\n    pass\n")
        self.assertNotIn("TY034", codes(src))


class AnnotatedMalformed(unittest.TestCase):
    def test_single_argument(self):
        src = "from typing import Annotated\nx: Annotated[int]\n"
        self.assertIn("TY035", codes(src))

    def test_nested_annotated(self):
        src = ("from typing import Annotated\n"
               "x: Annotated[Annotated[int, 'a'], 'b']\n")
        self.assertIn("TY035", codes(src))

    def test_with_metadata_ok(self):
        src = ("from typing import Annotated\n"
               "x: Annotated[int, 'positive']\n")
        self.assertNotIn("TY035", codes(src))

    def test_plain_ok(self):
        self.assertNotIn("TY035", codes("x: int = 1\n"))


class OverloadNoImplementation(unittest.TestCase):
    def test_module_overloads_only(self):
        src = ("from typing import overload\n"
               "@overload\ndef f(x: str) -> int: ...\n"
               "@overload\ndef f(x: int) -> str: ...\n")
        self.assertIn("TY036", codes(src))

    def test_method_overloads_only(self):
        src = ("from typing import overload\n"
               "class C:\n"
               "    @overload\n"
               "    def f(self, x: str) -> int: ...\n"
               "    @overload\n"
               "    def f(self, x: int) -> str: ...\n")
        self.assertIn("TY036", codes(src))

    def test_with_implementation_ok(self):
        src = ("from typing import overload\n"
               "@overload\ndef f(x: str) -> int: ...\n"
               "@overload\ndef f(x: int) -> str: ...\n"
               "def f(x):\n    return x\n")
        self.assertNotIn("TY036", codes(src))

    def test_plain_function_ok(self):
        src = "def f(x: int) -> int:\n    return x\n"
        self.assertNotIn("TY036", codes(src))


class UndefinedAnnotationName(unittest.TestCase):
    def test_undefined_name(self):
        src = "def f(x: Frobnicate):\n    pass\n"
        self.assertIn("TY037", codes(src))

    def test_defined_class_ok(self):
        src = ("class Widget:\n    pass\n"
               "def f(x: Widget):\n    pass\n")
        self.assertNotIn("TY037", codes(src))

    def test_imported_name_ok(self):
        src = ("from somewhere import Widget\n"
               "def f(x: Widget):\n    pass\n")
        self.assertNotIn("TY037", codes(src))

    def test_builtin_ok(self):
        src = "def f(x: int):\n    pass\n"
        self.assertNotIn("TY037", codes(src))

    def test_star_import_suppresses(self):
        src = ("from somewhere import *\n"
               "def f(x: Widget):\n    pass\n")
        self.assertNotIn("TY037", codes(src))

    def test_attribute_annotation_ok(self):
        src = "import mod\ndef f(x: mod.Widget):\n    pass\n"
        self.assertNotIn("TY037", codes(src))


class UnnecessaryQuotedAnnotation(unittest.TestCase):
    def test_quoted_builtin(self):
        self.assertIn("TY038", codes('x: "int" = 1\n'))

    def test_alias_assigned_string(self):
        self.assertIn("TY038", codes('Alias = "list[int]"\n'))

    def test_forward_reference_ok(self):
        src = ('class Node:\n'
               '    parent: "Node"\n')
        self.assertNotIn("TY038", codes(src))

    def test_plain_annotation_ok(self):
        self.assertNotIn("TY038", codes("x: int = 1\n"))


class BoolAsInt(unittest.TestCase):
    def test_bool_assigned_to_int(self):
        self.assertIn("TY039", codes("x: int = True\n"))

    def test_bool_returned_as_int(self):
        src = "def f() -> int:\n    return True\n"
        self.assertIn("TY039", codes(src))

    def test_bool_param_default(self):
        src = "def f(count: int = True):\n    pass\n"
        self.assertIn("TY039", codes(src))

    def test_bool_annotation_ok(self):
        self.assertNotIn("TY039", codes("x: bool = True\n"))

    def test_int_value_ok(self):
        self.assertNotIn("TY039", codes("x: int = 1\n"))


class GetTypeHintsLocalClass(unittest.TestCase):
    def test_local_class(self):
        src = ("from typing import get_type_hints\n"
               "def make():\n"
               "    class Draft:\n"
               "        title: str\n"
               "    return get_type_hints(Draft)\n")
        self.assertIn("TY040", codes(src))

    def test_module_class_ok(self):
        src = ("from typing import get_type_hints\n"
               "class Draft:\n"
               "    title: str\n"
               "hints = get_type_hints(Draft)\n")
        self.assertNotIn("TY040", codes(src))

    def test_module_function_ok(self):
        src = ("from typing import get_type_hints\n"
               "def f(x: int):\n    pass\n"
               "hints = get_type_hints(f)\n")
        self.assertNotIn("TY040", codes(src))


class SpecialFormMisplaced(unittest.TestCase):
    def test_final_parameter(self):
        src = ("from typing import Final\n"
               "def f(limit: Final[int]):\n    pass\n")
        self.assertIn("TY041", codes(src))

    def test_classvar_parameter(self):
        src = ("from typing import ClassVar\n"
               "def f(shared: ClassVar[int]):\n    pass\n")
        self.assertIn("TY041", codes(src))

    def test_required_parameter(self):
        src = ("from typing_extensions import Required\n"
               "def f(name: Required[str]):\n    pass\n")
        self.assertIn("TY041", codes(src))

    def test_self_standalone(self):
        src = ("from typing_extensions import Self\n"
               "def f(other: Self):\n    pass\n")
        self.assertIn("TY041", codes(src))

    def test_override_without_base(self):
        src = ("from typing_extensions import override\n"
               "class C:\n"
               "    @override\n"
               "    def render(self):\n"
               "        pass\n")
        self.assertIn("TY041", codes(src))

    def test_override_missing_base_method(self):
        src = ("from typing_extensions import override\n"
               "class Base:\n"
               "    def draw(self):\n"
               "        pass\n"
               "class C(Base):\n"
               "    @override\n"
               "    def render(self):\n"
               "        pass\n")
        self.assertIn("TY041", codes(src))

    def test_reveal_type_left_in(self):
        src = "x = 1\nreveal_type(x)\n"
        self.assertIn("TY041", codes(src))

    def test_required_in_typeddict_ok(self):
        src = ("from typing import TypedDict\n"
               "from typing_extensions import Required\n"
               "class Invoice(TypedDict, total=False):\n"
               "    number: Required[str]\n")
        self.assertNotIn("TY041", codes(src))

    def test_classvar_in_class_ok(self):
        src = ("from typing import ClassVar\n"
               "class C:\n"
               "    limit: ClassVar[int] = 10\n")
        self.assertNotIn("TY041", codes(src))

    def test_self_in_method_ok(self):
        src = ("from typing_extensions import Self\n"
               "class C:\n"
               "    def clone(self, other: Self) -> Self:\n"
               "        return other\n")
        self.assertNotIn("TY041", codes(src))

    def test_override_real_ok(self):
        src = ("from typing_extensions import override\n"
               "class Base:\n"
               "    def render(self):\n"
               "        pass\n"
               "class C(Base):\n"
               "    @override\n"
               "    def render(self):\n"
               "        pass\n")
        self.assertNotIn("TY041", codes(src))


class ParamSpecArgsMisuse(unittest.TestCase):
    def test_vararg_bare_paramspec(self):
        src = ("from typing import ParamSpec\n"
               "P = ParamSpec('P')\n"
               "def f(*args: P):\n    pass\n")
        self.assertIn("TY042", codes(src))

    def test_kwarg_bare_paramspec(self):
        src = ("from typing import ParamSpec\n"
               "P = ParamSpec('P')\n"
               "def f(**kwargs: P):\n    pass\n")
        self.assertIn("TY042", codes(src))

    def test_vararg_typevartuple(self):
        src = ("from typing_extensions import TypeVarTuple\n"
               "Ts = TypeVarTuple('Ts')\n"
               "def f(*args: Ts):\n    pass\n")
        self.assertIn("TY042", codes(src))

    def test_args_kwargs_spelling_ok(self):
        src = ("from typing import ParamSpec\n"
               "P = ParamSpec('P')\n"
               "def f(*args: P.args, **kwargs: P.kwargs):\n"
               "    pass\n")
        self.assertNotIn("TY042", codes(src))

    def test_plain_vararg_ok(self):
        src = "def f(*args: int):\n    pass\n"
        self.assertNotIn("TY042", codes(src))


class CliBehavior(unittest.TestCase):
    def test_clean_file_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "clean.py")
            with open(path, "w") as fh:
                fh.write("def f(x: int) -> int:\n"
                         "    return x\n")
            rc, out, _err = run_cli([path])
        self.assertEqual(rc, 0)
        self.assertIn("0 error(s), 0 warning(s), 0 info", out)

    def test_warning_exit_one(self):
        rc, out, _err = run_cli(
            ["-"], stdin_text="x: int = 'three'\n")
        self.assertEqual(rc, 1)
        self.assertIn("TY002", out)

    def test_info_only_exit_zero(self):
        rc, out, _err = run_cli(
            ["-"], stdin_text="x: list = []\n")
        self.assertEqual(rc, 0)
        self.assertIn("TY006", out)

    def test_min_severity_error_filters_warning(self):
        rc, out, _err = run_cli(
            ["--min-severity", "error", "-"],
            stdin_text="x: int = 'three'\n")
        self.assertEqual(rc, 0)
        self.assertNotIn("TY002", out)

    def test_min_severity_warning_filters_info(self):
        rc, out, _err = run_cli(
            ["--min-severity", "warning", "-"],
            stdin_text="x: list = []\ny: int = 'three'\n")
        self.assertEqual(rc, 1)
        self.assertNotIn("TY006", out)
        self.assertIn("TY002", out)

    def test_json_output(self):
        rc, out, _err = run_cli(
            ["--json", "-"], stdin_text="x: int = 'three'\n")
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertEqual(data["files"], 1)
        self.assertEqual(data["summary"]["warning"], 1)
        self.assertEqual(data["findings"][0]["code"], "TY002")
        self.assertEqual(data["findings"][0]["rule"],
                         "literal-type-mismatch")

    def test_format_json_same_as_json_flag(self):
        rc, out, _err = run_cli(
            ["--format", "json", "-"],
            stdin_text="x: int = 'three'\n")
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["files"], 1)

    def test_directory_scan_skips_non_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "a.py"), "w") as fh:
                fh.write("x: int = 'three'\n")
            with open(os.path.join(tmp, "b.txt"), "w") as fh:
                fh.write("x: int = 'three'\n")
            rc, out, _err = run_cli([tmp])
        self.assertEqual(rc, 1)
        self.assertIn("1 file(s)", out)

    def test_missing_path_exit_two(self):
        rc, _out, err = run_cli(["/nonexistent/nope.py"])
        self.assertEqual(rc, 2)
        self.assertIn("no such file", err)

    def test_no_paths_is_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli([])
        self.assertEqual(ctx.exception.code, 2)

    def test_version(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("typing-traps", out.getvalue())

    def test_scan_file_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.py")
            with open(path, "w") as fh:
                fh.write("x: int = 'three'\n")
            findings = scan_file(path)
        self.assertEqual([f.code for f in findings],
                         ["TY002"])
        self.assertEqual(findings[0].file, path)

    def test_rules_and_severities_agree(self):
        self.assertEqual(set(RULES), set(SEVERITIES))
        self.assertEqual(len(RULES), 42)
        for code in RULES:
            self.assertRegex(code, r"^TY\d{3}$")

    def test_finding_str_and_dict(self):
        finding = scan_text("x: int = 'three'\n")[0]
        self.assertIn("TY002 literal-type-mismatch",
                      str(finding))
        as_dict = finding.as_dict()
        self.assertEqual(as_dict["severity"], "warning")
        self.assertEqual(as_dict["line"], 1)


if __name__ == "__main__":
    unittest.main()
