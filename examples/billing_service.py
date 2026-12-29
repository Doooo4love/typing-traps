"""Billing service -- deliberately trap-laden, do not copy.

Every annotation here looks reasonable in review and several
of them bite later: a retries count that defaults to None, an
isinstance check against list[int] that raises TypeError the
first time the branch runs, a protocol nobody can isinstance
against, a TypedDict key read with [] that is allowed to be
absent, a Final that gets reassigned anyway. Run typing-traps
on this file to see each one explained. The scanner reads it
without importing it, which is just as well: a few of these
definitions raise at import time on older Pythons.
"""

from __future__ import annotations

from collections.abc import Coroutine
from typing import (Annotated, Any, Callable, ClassVar, Final,
                    Generic, Iterator, List, Literal, NamedTuple,
                    NewType, Optional, ParamSpec, Protocol, Self,
                    TypedDict, TypeVar, Union, cast,
                    get_type_hints, overload, runtime_checkable)

MAX_RETRIES: Final = 3
MAX_RETRIES = 5  # Final is checker-only; this just wins

retries_label: int = "three"          # stored as-is, unchecked
timeout: "int" = 30                   # quotes buy nothing here
payload: dict[str, Any] = {}          # everything out is Any
blob: Any = None                      # checker switched off
names: list = []                      # list of what?
legacy_names: List[str] = []          # pre-3.9 spelling
maybe_count: Optional[Optional[int]] = None
flag_or_count: Union[int, bool] = True
mode: Literal["fast", "fast", "slow"] = "fast"
switch: Literal[True, 1] = True       # one value, not two
handler: Callable = print             # Callable[..., Any]
broken_handler: Callable[int, str] = print
annotated_once: Annotated[int] = 1
Alias = int | str                     # evaluated at runtime

UserId = NewType("UserId", int)
T = TypeVar("T")
Unused = TypeVar("Unused")
Bounded = TypeVar("Bounded", int, str, bound=object)
T_co = TypeVar("T_co")                # named covariant, isn't
P = ParamSpec("P")


def fetch(user_id: UserId, retries: int = None,
          tags: list[str] = []) -> int:
    if isinstance(user_id, UserId):   # NewType is not a class
        return cast(int, "not a number")
    if isinstance(tags, list[str]):   # TypeError when reached
        tags.append("seen")
    return True                       # bool wearing int's clothes


def reset(cache: dict = {}) -> None:
    cache.clear()
    return cache                      # -> None, returns a value


def parse(text: str) -> int:
    if not text:
        return                        # bare return, promises int
    return len(text)


def never_returns_value() -> str:
    print("side effect only")         # falls off the end: None


async def fetch_remote() -> Any:
    return None


async def wrapped() -> "Coroutine[Any, Any, int]":
    return 1


def stream() -> list[int]:
    yield 1                           # generator, not a list
    yield 2


def collect() -> Iterator[int]:
    return [1, 2, 3]                  # no yield anywhere


class Sink(Protocol):
    def write(self, data: bytes) -> None:
        ...


@runtime_checkable
class Named(Protocol):
    name: str

    def label(self) -> str:
        ...


def is_sink(obj: object) -> bool:
    return isinstance(obj, Sink)      # not runtime_checkable


def is_named_subclass(cls: type) -> bool:
    return issubclass(cls, Named)     # data members: TypeError


class Invoice(TypedDict, total=False):
    number: str
    total_cents: int
    note: str


class Receipt(TypedDict):
    number: str
    paid: bool = False                # default never applied


def invoice_number(invoice: Invoice) -> str:
    return invoice["number"]          # total=False: may be absent


def receipt_number(receipt: Receipt) -> str:
    return receipt["numbr"]           # no such key


def is_invoice(obj: object) -> bool:
    return isinstance(obj, Invoice)   # TypedDict: TypeError


class Point(NamedTuple):
    x: int
    trail: list[int] = []             # shared by every Point


class Box(Generic[T]):
    # T never appears below, so Box[int] means nothing.
    def __init__(self, value: object) -> None:
        self.value = value


class Registry:
    cache: ClassVar[dict[str, int]] = {}
    count: int                        # creates no attribute

    def bump(self) -> int:
        return self.count + 1         # AttributeError, always


class Config:
    limit: Final[int] = 10

    def relax(self) -> None:
        self.limit = 100              # Final, reassigned anyway


class Service:
    def clone(self, other: Self) -> Self:
        return other

    def configure(self, limit: Final[int],
                  shared: ClassVar[int]) -> None:
        pass


def standalone(other: Self) -> None:
    pass


def decorate(func: Callable[P, int]) -> Callable[P, int]:
    def wrapper(*args: P, **kwargs: P) -> int:
        return func(*args, **kwargs)
    return wrapper


@overload
def lookup(key: str) -> int:
    ...


@overload
def lookup(key: int) -> str:
    ...
# No implementation follows, so lookup() runs an overload body.


def annotate_locally() -> None:
    class Draft:
        title: str
        parent: "Draft"

    hints = get_type_hints(Draft)     # resolves against globals
    print(hints)


def check_hints() -> None:
    hints = get_type_hints(fetch)     # postponed annotations
    print(hints)


def add_ids(first: UserId, second: UserId) -> int:
    return first + second             # plain int comes out


def mystery(value: Frobnicate) -> None:
    pass


result = fetch(UserId(1))  # type: ignore
other = parse("x")  # type: ignore[not a code]
