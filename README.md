# typing-traps

Annotations look like documentation with a compiler attached,
which is why the failures are so quiet. Somebody wrote
`def fetch(retries: int = None)`, and every caller who omitted
the argument got `None` where the signature promised an int.
Nothing objected; the `TypeError` showed up later, inside
arithmetic three calls away. Somebody else wrote
`isinstance(tags, list[str])`, which reads like the natural
spelling and raises `TypeError` the first time that branch
runs, because generics are erased at runtime. A `Protocol`
worked beautifully in the editor and raised on the
`isinstance` check in the plugin loader, because nobody had
added `@runtime_checkable`. A `TypedDict` with `total=False`
was read with `invoice["number"]`, and the key the type
explicitly allowed to be absent was absent. A `Final` constant
was reassigned in the next release and nothing said a word,
because `Final` is a promise only a checker enforces, and
this project did not run one in CI.

The quieter versions are everywhere once you look.
`x: int = "three"` stores the string. `Literal[True, 1]` has
one value, not two, because `True == 1` and they hash the
same. `Optional[Optional[int]]` is `Optional[int]` wearing a
second coat, and `Union[int, bool]` suggests two cases where
bool being a subclass of int means there is one. A `TypeVar`
used exactly once ties nothing to anything. `class C: count:
int` creates no attribute at all, so `self.count` raises
`AttributeError` unless something assigns it first. An
`async def` annotated `-> Coroutine[...]` tells callers to
await twice. A `# type: ignore` with no error code silences
the error it was added for and every future error on that
line. `get_type_hints` on a class defined inside a function
resolves names against the module globals and raises
`NameError` for the local names the annotation was written
next to.

typing-traps parses Python source with the standard library
`ast` module and flags the shapes that produce those bugs,
explaining in plain English what Python, the `typing`
machinery, or the next reader actually does with the code and
what to write instead: `Optional[int]` for a `None` default,
`isinstance(x, list)` plus a separate element check,
`@runtime_checkable` on a protocol meant for `isinstance`,
`.get()` for a key that may be absent, a `type: ignore[code]`
that names the error it silences. Point it at files, a
directory, or stdin. Standard-library Python 3.9+, no
dependencies, and it never imports or executes the code it
scans, which matters here: several of these traps raise at
class creation or first call, so importing the file to
inspect it would be the bug, not the check.

This complements mypy and pyright; it does not replace them.
A checker knows the types of expressions across files, and
this tool deliberately does not. What it gives you that a
checker does not is a pass over code with no checker
configuration, no stubs and no imports resolved, that also
flags the runtime traps (subscripted `isinstance`,
uncheckable protocols, `get_type_hints` on a local class) in
the same run as the annotation smells. Detection is name- and
shape-based: a base class called `Protocol` or `TypedDict`, a
call called `cast` or `TypeVar`, a literal sitting next to
the annotation it contradicts. The alternative, resolving the
whole environment, would mean importing the code being
scanned. An `Optional[int] = None` default, a
`@runtime_checkable` method-only protocol checked with
`isinstance`, a `TypeVar` used in both the parameter and the
return, and a `Final` set once in `__init__` are all left
alone, because all of those are fine.

It's not on PyPI. Install it from GitHub:

```bash
pip install git+https://github.com/Doooo4love/typing-traps
typing-traps billing_service.py
```

Or clone it and run from the checkout:

```bash
git clone https://github.com/Doooo4love/typing-traps
cd typing-traps
python3 -m typing_traps billing_service.py
```

## What it looks like

There's a deliberately trap-laden billing service in
`examples/`. Checking it (output trimmed) gives:

```console
$ typing-traps examples/billing_service.py
...
examples/billing_service.py:49:42: warning TY003 none-default-non-optional: parameter 'retries' is annotated int but defaults to None: callers who omit it get None where the annotation promises int, and nothing checks at runtime. Annotate Optional[int] / int | None, or give it a real default
...
examples/billing_service.py:53:24: error TY012 subscripted-generic-runtime-check: isinstance() with a subscripted generic (list[...]): generics are erased at runtime, so this raises TypeError ('Subscripted generics cannot be used with class and instance checks') the first time the branch runs -- a checker accepts the annotation spelling and says nothing. Check the bare class (isinstance(x, list)) and validate the elements separately if they matter
...
examples/billing_service.py:104:27: error TY013 protocol-not-runtime-checkable: isinstance() against protocol Sink, which is not decorated with @runtime_checkable: protocols are a checker-only concept by default, so this raises TypeError ('Instance and class checks can only be used with @runtime_checkable protocols') when the branch runs. Add @runtime_checkable if the runtime check is intended -- knowing it only checks that the methods exist, not their signatures -- or drop the check and trust the annotation
...
typing-traps: 1 file(s), 7 error(s), 36 warning(s), 24 info
```

## Usage

```bash
typing-traps billing_service.py            # one file
typing-traps a.py b.py                     # several
typing-traps src/                          # a directory: *.py, recursively
typing-traps - < billing_service.py        # stdin
typing-traps --json billing_service.py     # machine-readable findings
typing-traps --format json billing_service.py  # same thing
typing-traps --min-severity warning src/   # drop the info findings
typing-traps --min-severity error src/     # only the runtime landmines
```

Findings print as `file:line:col: severity CODE rule-id:
explanation`, followed by a one-line summary. Rule codes
(`TY001` and friends) are stable, so a CI baseline can key on
them even if a message is reworded later. Exit codes: 0 if
everything is clean (info findings don't count), 1 if any
warning or error trap was found, 2 for usage problems and
unreadable files. `--min-severity` filters findings before
counting, so filtered-out findings do not affect the exit
code either; `--min-severity error` in CI and the full run
locally is a reasonable split. A file that does not parse is
reported as a `TY001` finding rather than silently skipped.
Directory scans skip `.git`, `__pycache__`, `venv`/`.venv`
and friends.

There is also a small library API if you want findings in
your own tooling:

```python
from typing_traps import scan_text, scan_file, RULES

for finding in scan_file("billing_service.py"):
    print(finding.code, finding.severity, finding.message)
```

## What it checks

| Code | Rule | Severity | What it catches |
| --- | --- | --- | --- |
| `TY001` | `syntax-error` | error | The file does not parse, so nothing in it was scanned; reported instead of skipped |
| `TY002` | `literal-type-mismatch` | warning | `x: int = "three"`, `x: dict = []`, `-> str` returning `1`: a literal that contradicts its annotation, stored unchecked because annotations are never verified at runtime. `int` for `float` is fine (numeric tower) |
| `TY003` | `none-default-non-optional` | warning | `def f(retries: int = None)` or `name: str = None`: the annotation promises a value, the default breaks the promise. Annotate `Optional[int]` / `int \| None` |
| `TY004` | `mutable-argument-default` | warning | `def f(tags: list[str] = [])`: the default is built once at `def` time and shared by every call that omits it. The annotation does not copy it. Use a `None` sentinel |
| `TY005` | `deprecated-typing-spelling` | info | `typing.List`/`Dict`/`Callable`/... where the builtin or `collections.abc` spelling has worked since 3.9 (PEP 585). Still runs; flagged so a file picks one spelling |
| `TY006` | `bare-generic-annotation` | info | Bare `list`/`dict`/`Iterable` with no element type: it means `list[Any, ...]` to a checker, so values pulled out are unchecked. Write `list[Element]`, or `list[Any]` spelled out |
| `TY007` | `any-annotation` | info | `x: Any`, and `dict[str, Any]`-style containers whose elements leak unchecked values into everything downstream. `object` forces narrowing; a `Union` says what it is. `Coroutine[Any, Any, T]` is exempt, being the standard spelling |
| `TY008` | `cast-literal-mismatch` | warning | `cast(int, "three")`: `cast` returns its argument unchanged at runtime, so this manufactures a `str` that everyone now believes is an `int`, with the evidence suppressed. Also `cast` with the wrong number of arguments |
| `TY009` | `type-ignore-blanket` | info | `# type: ignore` with no error code: silences the error it was added for and every future error on that line. Name the code: `# type: ignore[assignment]` |
| `TY010` | `type-ignore-malformed` | warning | `# type: ignore[]`, `# type: ignore[not a code]`, an unclosed bracket: the codes are not what gets suppressed, and the comment itself can become a checker warning |
| `TY011` | `future-annotations-runtime-eval` | warning | `get_type_hints()` in a file with `from __future__ import annotations` or quoted annotations: the strings get evaluated against module globals at call time, so `TYPE_CHECKING`-only, renamed or local names raise `NameError`, often inside a framework doing this for you |
| `TY012` | `subscripted-generic-runtime-check` | error | `isinstance(x, list[int])`, `issubclass(cls, dict[str, int])`: generics are erased, so this raises `TypeError` when the branch runs. Check the bare class, validate elements separately |
| `TY013` | `protocol-not-runtime-checkable` | error | `isinstance`/`issubclass` against a `Protocol` without `@runtime_checkable` (raises `TypeError`), or `issubclass` against a runtime-checkable protocol with data members (also raises; only method presence is ever checked) |
| `TY014` | `typeddict-misuse` | warning | Reading an optional key (`total=False` / `NotRequired`) with `[]` instead of `.get()`, reading a key the `TypedDict` does not have, and `isinstance` against a `TypedDict`, which raises `TypeError` because it is a dict shape, not a class |
| `TY015` | `typeddict-field-default` | warning | `class Receipt(TypedDict): paid: bool = False`: the default is never applied at construction, so the dict simply has no `paid` key |
| `TY016` | `namedtuple-mutable-default` | warning | A `NamedTuple` field (or `namedtuple(defaults=...)`) defaulting to a list/dict/set: built once, shared by every instance, and tuple immutability does not protect the list inside |
| `TY017` | `literal-duplicate-values` | warning | `Literal["fast", "fast"]`, and the collapsing kind: `Literal[True, 1]` / `Literal[1, 1.0]` admit one value, not two, because the values compare and hash equal |
| `TY018` | `redundant-union` | info | `Optional[Optional[X]]`, `Union[X, X]`, `X \| X`, single-member `Union[X]`, `Optional[None]`, and `Union[int, bool]`, where bool being an int subclass makes the second case imaginary |
| `TY019` | `bare-callable-annotation` | info | Bare `Callable` means `Callable[..., Any]`: any callable accepted, nothing checked about calls or returns. Write `Callable[[Arg, ...], Result]` |
| `TY020` | `callable-malformed` | warning | `Callable[int, str]` (flat instead of `Callable[[int], str]`), `Callable[[int]]` with no result, arguments and result in the wrong order. Raises `TypeError` when evaluated |
| `TY021` | `typevar-bound-and-constraints` | error | `TypeVar("T", int, str, bound=object)`: bound and constraints cannot combine, and `TypeVar` raises `TypeError` when the line runs |
| `TY022` | `typevar-single-use` | info | A `TypeVar` used once (or never) in the file: it ties nothing to anything, so the signature promises a relationship that is not there. Exported-for-other-modules is the known false alarm |
| `TY023` | `typevar-variance-misuse` | warning | `T_co` without `covariant=True`, `T_contra` without `contravariant=True`, name and declaration pointing opposite ways, or both variances at once (which raises `ValueError`) |
| `TY024` | `generic-unused-typevar` | warning | `class Box(Generic[T])` where `T` never appears in a field or method annotation: `Box[int]` and `Box[str]` are the same type wearing different labels |
| `TY025` | `newtype-misuse` | error | `isinstance(x, UserId)`, subclassing a `NewType`, arithmetic on a `NewType`-annotated value: a `NewType` is a function returning its argument, not a class, and the distinct type evaporates at the first operation |
| `TY026` | `final-reassignment` | warning | A `Final` name or `self.x` attribute assigned again after declaration: `Final` is checker-only, so the second assignment simply wins and anything holding the first value keeps a stale one. Declaring without a value and setting it in `__init__` is fine |
| `TY027` | `classvar-mutable-shared` | warning | `cache: ClassVar[dict] = {}`: one mutable object shared by the class and every instance. Right for a deliberate registry, a bug for per-instance state |
| `TY028` | `annotated-attribute-no-value` | warning | `class C: count: int` with `self.count` read in a method and assigned nowhere: the annotation creates no attribute, so the read raises `AttributeError`. Dataclass/TypedDict/NamedTuple/Protocol fields are exempt, since there the annotation really declares something |
| `TY029` | `none-return-returns-value` | warning | `-> None` on a function that returns a value: readers of the annotation throw it away, readers of the body depend on it |
| `TY030` | `annotated-return-missing-value` | warning | A bare `return`, a `return None`, or no return at all in a function annotated with a non-`Optional` type: `None` travels until something uses it as the promised type. Stubs (`...`) and abstract methods are exempt |
| `TY031` | `async-coroutine-annotation` | warning | `async def f() -> Coroutine[...]` / `-> Awaitable[...]`: the annotation names what awaiting gives you, so this promises a second layer that never exists. Reserve `Coroutine[...]` for plain `def`s |
| `TY032` | `iterator-yield-mismatch` | warning | `-> list[int]` on a body that yields (callers get a generator, and the body does not run until first iteration), or `-> Iterator[int]` on a body that never yields and does not return an iterator |
| `TY033` | `version-gated-typing-import` | info | `from typing import Self` (3.11), `ParamSpec` (3.10), `override` (3.12) and friends: an `ImportError` at startup on an older interpreter. `typing_extensions` is the backport. Info, because the scanner does not know your floor version |
| `TY034` | `pipe-union-runtime-eval` | info | `int \| str` where it is evaluated at runtime (an annotation without the `__future__` import, or an alias assignment, which the future import does not postpone): `TypeError` before Python 3.10. Fine if your floor is 3.10+ |
| `TY035` | `annotated-malformed` | error | `Annotated[int]` with no metadata (raises `TypeError` when evaluated) and `Annotated` nested in `Annotated`, whose grouping flattens away at runtime |
| `TY036` | `overload-no-implementation` | warning | `@overload` definitions with no undecorated implementation after them: at runtime the last overload body is what every call executes |
| `TY037` | `undefined-annotation-name` | warning | An annotation name that is not defined, imported or a builtin anywhere in the file: usually a typo or a rename, and a `NameError` the moment anything evaluates the annotation |
| `TY038` | `unnecessary-quoted-annotation` | info | `x: "int"` (quotes around a builtin buy nothing) and `Alias = "list[int]"`, which assigns a string, not a type, since quoted forward references only resolve inside annotations |
| `TY039` | `bool-as-int` | info | `x: int = True`, `-> int` returning `True`: bool is an int subclass so checkers accept it, but `json.dumps` writes `true` and every reader expects a count |
| `TY040` | `get-type-hints-local-class` | warning | `get_type_hints()` on a class or function defined inside a function: resolution uses module globals, not the enclosing locals, so forward references to local names raise `NameError` |
| `TY041` | `special-form-misplaced` | warning | `Final`/`ClassVar`/`Required` on a parameter, `Required` outside a `TypedDict`, `Self` in a standalone function, `@override` with no base method to override, and `reveal_type()` left in running code without an import |
| `TY042` | `paramspec-args-misuse` | warning | `*args: P` / `**kwargs: P` instead of `*args: P.args, **kwargs: P.kwargs`, and `*args: Ts` for a `TypeVarTuple` instead of `*args: *Ts` |

## What it is not

It is not a type checker, a style guide, or a substitute for
running mypy or pyright on a codebase that can support one.
It will not tell you whether a parameter should be `Optional`,
whether a `Protocol` is the right abstraction, whether your
generics model the domain, or whether an `Any` at a system
boundary is justified. Dataclass field traps (mutable
defaults rejected at class creation, `default_factory` handed
a value, frozen classes with mutable fields) are a sibling
tool's territory; this one only touches dataclasses where a
typing construct is involved. It finds the places where an
annotation contradicts the literal next to it, a runtime
check cannot work as written, a special form is somewhere it
means nothing, or a signature promises something the body
does not deliver, and explains what each one costs.

## Deliberately not flagged

Some shapes look like traps and are not, and flagging them
would train people to ignore the tool:

- `Optional[int] = None`, `int | None = None`, and returning
  `None` from an `Optional[...]` function. That is the
  contract working as written.
- `x: float = 1`. `int` satisfies `float` under the numeric
  tower; only `bool` for `int` gets a note (`TY039`), and
  that one is info.
- `Coroutine[Any, Any, T]` and `Callable[..., Any]`. The
  `Any`s there are the standard spelling for "the framework
  drives this", not a leak.
- A `@runtime_checkable` protocol with only methods, checked
  with `isinstance`. Limited (presence, not signatures), but
  it works, and the limitation is documented Python behavior.
- `Final` declared without a value in the class body and
  assigned once in `__init__`, `ClassVar[int]` counters,
  `Required[...]` inside a `TypedDict`, `Self` in method
  annotations, `@override` on a method a base class in the
  file actually defines.
- Stub bodies (`...`), abstract methods, and protocol
  methods with no return, however they are annotated.
- `.get()` on an optional `TypedDict` key, and `[]` on a
  required one.
- Quoted forward references to real class names
  (`parent: "Node"`), which are sometimes load-bearing.
- Anything behind a star import, for `TY037` purposes: once
  `from somewhere import *` appears, undefined-name guessing
  stops.

## Limitations

Honest ones, so you know where the edges are:

- Detection is name- and shape-based only. It never imports
  or executes scanned code, has no types and no dataflow,
  and follows no imports into other files. A base class
  called `Protocol` or `TypedDict` and a call called `cast`
  or `TypeVar` are assumed to be the `typing` ones, so a
  same-named thing from another library will be judged as
  if it were. Cross-file versions of the class-based traps
  (a protocol defined in another module checked with
  `isinstance` here, a `TypedDict` imported and subscripted)
  are invisible, because the class body is not in the file.
- Several checks are deliberately narrow to keep false
  positives down. `TY002`/`TY008` only compare literals
  against scalar and container annotations; `x: int = y`
  where `y` holds a string is a checker's job. `TY014`
  tracks variables annotated with, or assigned from, a
  `TypedDict` defined in the same file, and only literal
  string keys. `TY026` compares assignments within one
  scope by line order, without control-flow analysis, so a
  `Final` assigned in both branches of an `if` reads as a
  reassignment. `TY030` sees bare/`None`/missing returns,
  not paths that fall off the end after a conditional
  return. `TY037` treats any name bound anywhere in the
  file as defined, so a name that only exists in an
  unrelated function will not be flagged.
- Version rules (`TY005`, `TY033`, `TY034`) do not know the
  project's Python floor. On a 3.12-only codebase they are
  noise about spellings that work; that is why they are
  info, and why `--min-severity warning` exists.
- Info rules (`TY005`–`TY007`, `TY009`, `TY018`, `TY019`,
  `TY022`, `TY033`, `TY034`, `TY038`, `TY039`) are
  heuristics about surprise, not bugs: a deliberate `Any`
  at a JSON boundary, a `TypeVar` exported for other
  modules, and a blanket `type: ignore` on generated code
  are all legitimate, and the rules cannot know. They do
  not affect the exit code.
- Only `*.py` files are picked up when scanning a directory.
  Notebooks and `.pyi` stubs have to be piped in through
  stdin. Dynamically built types (`make_dataclass`-style
  factories, `type()` calls, `typing` constructs assembled
  from variables) are not analyzed; the literal shapes are
  the ones that bite in review.

## Contributing

Issues and pull requests are welcome. A new rule needs a
positive and a negative test, a stable `TY` code (take the
next free number; codes are never reused), and a message that
explains the actual behavior -- what the runtime, the
checker, or the next reader does with this code -- plus the
fix. Rules that would fire on ordinary `Optional` defaults,
runtime-checkable protocols or deliberate `Any` boundaries
will be asked to narrow themselves by name or shape first;
keeping false positives low is the whole point.

## Development

```bash
python3 -m unittest discover -s tests -v
# or, if you have pytest:
python3 -m pytest tests/
```

MIT licensed.
