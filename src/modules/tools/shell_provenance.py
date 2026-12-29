"""Deterministic provenance extraction for Bash-compatible shell commands."""

import ast
import math
import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePath

import tree_sitter_bash
from tree_sitter import Language, Parser


@dataclass(frozen=True)
class ShellExecutionProvenance:
    """Static command and literal output paths observed in one shell invocation."""

    executables: tuple[str, ...]
    output_paths: tuple[str, ...]
    parsed: bool
    urls: tuple[str, ...] = ()
    collection_urls: tuple[str, ...] = ()


_PARSER = Parser(Language(tree_sitter_bash.language()))
_OUTPUT_OPTIONS = frozenset({"-o", "--output", "--output-file"})
_WRAPPER_COMMANDS = frozenset({"command", "env", "exec", "nice", "stdbuf", "sudo", "time", "timeout"})


def attributable_process_status(source: str) -> bool:
    """Whether shell success establishes success of its single executed payload."""
    tree = _PARSER.parse(source.encode())
    if tree.root_node.has_error:
        return False
    nodes = tuple(_walk(tree.root_node))
    if any(node.type in {"pipeline", "command_substitution", "subshell", "if_statement",
                         "while_statement", "for_statement", "function_definition"} for node in nodes):
        return False
    commands = literal_shell_commands(source)
    if len(commands) == 1:
        return True
    prefix, separator, remainder = source.partition("&&")
    leading = literal_shell_commands(prefix)
    return bool(separator and len(commands) == 2 and len(leading) == 1
                and len(leading[0]) == 2 and leading[0][0] == "cd"
                and Path(leading[0][1]).is_absolute() and attributable_process_status(remainder))


def shell_execution_provenance(command: str, initial_directory: str = "") -> ShellExecutionProvenance:
    """Parse a command without executing it and collect literal command/output values.

    Syntax errors deliberately produce no inferred provenance. Tree-sitter still
    exposes partial trees for invalid input, but acceptance receipts must never
    be built from partial parsing.
    """

    source = str(command or "")
    if not source.strip():
        return ShellExecutionProvenance((), (), False)
    tree = _PARSER.parse(source.encode())
    if tree.root_node.has_error:
        return ShellExecutionProvenance((), (), False)

    executables = []
    output_paths = []
    working_directory = Path(initial_directory) if initial_directory else None
    for node in _walk(tree.root_node):
        if node.type != "command":
            continue
        children = list(node.named_children)
        command_name = next((child for child in children if child.type == "command_name"), None)
        if command_name is None:
            continue
        executable = _node_text(source, command_name).strip()
        if executable:
            executables.append(PurePath(executable).name.lower())
        arguments = [child for child in children if child != command_name]
        executables.extend(
            _wrapped_executables(PurePath(executable).name.lower(), [_node_text(source, item) for item in arguments])
        )
        if PurePath(executable).name == "cd" and arguments:
            destination = _literal_path(_node_text(source, arguments[0]))
            if destination:
                candidate = Path(destination)
                working_directory = candidate if candidate.is_absolute() else (working_directory / candidate if working_directory else None)
            continue
        for output_path in _command_output_paths(source, arguments):
            candidate = Path(output_path)
            output_paths.append(str(candidate if candidate.is_absolute() else working_directory / candidate) if working_directory else output_path)

    for redirect in _walk(tree.root_node):
        if redirect.type != "file_redirect" or ">" not in _node_text(source, redirect):
            continue
        destination = redirect.child_by_field_name("destination")
        if destination is None:
            continue
        output_path = _literal_path(_node_text(source, destination))
        if not output_path:
            continue
        candidate = Path(output_path)
        output_paths.append(str(candidate if candidate.is_absolute() else working_directory / candidate) if working_directory else output_path)

    # Nested executors hide the effective executable inside a string
    # argument (``bash -c``/``eval``/``xargs``/``python -c``); expanded
    # commands expose it so capability attribution sees the real payload.
    for expanded_argv, _redirects in expanded_shell_commands_with_redirects(source):
        if expanded_argv:
            executables.append(PurePath(expanded_argv[0]).name.lower())
            executables.extend(_wrapped_executables(
                PurePath(expanded_argv[0]).name.lower(), list(expanded_argv[1:])))

    return ShellExecutionProvenance(
        tuple(dict.fromkeys(executables)),
        tuple(dict.fromkeys(output_paths)),
        True,
        tuple(dict.fromkeys(_literal_urls(source))),
        tuple(dict.fromkeys(_loop_collection_urls(source))),
    )


# Value-taking options per wrapper. Flag-only options (for example sudo's
# ``-n`` and timeout's ``-p``/``--preserve-status``) must never consume the
# next token: doing so eats the wrapped executable itself.
_WRAPPER_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
    "sudo": frozenset({
        "-u", "--user", "-g", "--group", "-U", "-p", "--prompt", "-C", "--close",
        "-D", "--chdir", "-R", "--chroot", "-r", "--role", "-t", "--type",
    }),
    "nice": frozenset({"-n", "--adjustment"}),
    "stdbuf": frozenset({"-i", "--input", "-e", "--error", "-o", "--output"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir"}),
    "exec": frozenset({"-a"}),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
}


def _wrapped_executables(executable: str, arguments: list[str]) -> list[str]:
    """Return literal executable chain behind well-known shell wrappers."""

    if executable not in _WRAPPER_COMMANDS:
        return []
    values = [value.strip() for value in arguments]
    if executable == "timeout":
        values = _skip_wrapper_options(values, executable)
        if values:
            values = values[1:]
    elif executable == "env":
        values = _skip_wrapper_options(values, executable)
        while values and "=" in values[0] and not values[0].startswith("="):
            values.pop(0)
    elif executable in _WRAPPER_VALUE_OPTIONS:
        values = _skip_wrapper_options(values, executable)
    else:
        values = _skip_options(values)
    if not values:
        return []
    candidate = _literal_path(values[0])
    if not candidate:
        return []
    nested = PurePath(candidate).name.lower()
    return [nested, *_wrapped_executables(nested, values[1:])]


def _skip_options(values: list[str]) -> list[str]:
    while values and values[0].startswith("-"):
        if values.pop(0) == "--":
            break
    return values


def _skip_wrapper_options(values: list[str], executable: str) -> list[str]:
    """Skip leading wrapper options, consuming values only for valued options.

    Supports bare (``-s KILL``), ``--option=value``, and attached short
    (``-sKILL``) forms. Everything else starting with ``-`` is flag-only.
    """

    value_options = _WRAPPER_VALUE_OPTIONS.get(executable, frozenset())
    short_value_chars = {option[1] for option in value_options if len(option) == 2 and option.startswith("-")}
    while values and values[0].startswith("-") and values[0] != "-":
        option = values.pop(0)
        if option == "--":
            break
        if option.startswith("--"):
            if "=" not in option and option in value_options and values:
                values.pop(0)
            continue
        if option in value_options:
            if values:
                values.pop(0)
            continue
        # Attached short form such as ``-sKILL`` or ``-n5``.
        if len(option) > 2 and option[1] in short_value_chars:
            continue
    return values


def _walk(node) -> Iterable:
    yield node
    for child in node.children:
        yield from _walk(child)


def _node_text(source: str, node) -> str:
    return source[node.start_byte : node.end_byte]


def _command_output_paths(source: str, children: list) -> list[str]:
    """Extract literal output targets from standard flags and shell redirects."""

    values = []
    for index, child in enumerate(children):
        text = _node_text(source, child).strip()
        if text in _OUTPUT_OPTIONS and index + 1 < len(children):
            candidate = _literal_path(_node_text(source, children[index + 1]))
            if candidate:
                values.append(candidate)
        elif text.startswith(("--output=", "--output-file=", "-o=")):
            candidate = _literal_path(text.split("=", 1)[1])
            if candidate:
                values.append(candidate)
    return values


_URL_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>`]+")
_FOR_LOOP_PATTERN = re.compile(
    r"\bfor\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\s+([^;\n]+)\s*;?\s*do\b",
    re.IGNORECASE,
)


def _literal_urls(source: str) -> list[str]:
    """Return literal URLs while rejecting shell-expanded values."""

    return [
        candidate.rstrip(".,;:!?)]}")
        for candidate in _URL_PATTERN.findall(source)
        if "$" not in candidate and "`" not in candidate
    ]


def _loop_collection_urls(source: str) -> list[str]:
    """Expand literal ``for`` collections used in URL templates.

    This intentionally supports only static shell word lists. Dynamic expansions
    are not receipt evidence because their eventual request subjects are unknown.
    """

    urls = []
    for match in _FOR_LOOP_PATTERN.finditer(source):
        variable, raw_values = match.groups()
        try:
            values = shlex.split(raw_values)
        except ValueError:
            continue
        if not values or any("$" in value or "`" in value for value in values):
            continue
        body_end = source.find("done", match.end())
        body = source[match.end() : body_end if body_end >= 0 else len(source)]
        templates = _URL_PATTERN.findall(body)
        variable_patterns = (f"${{{variable}}}", f"${variable}")
        for template in templates:
            if not any(token in template for token in variable_patterns):
                continue
            for value in values:
                expanded = template
                for token in variable_patterns:
                    expanded = expanded.replace(token, value)
                if "$" not in expanded:
                    urls.append(expanded.rstrip(".,;:!?)]}"))
    return urls


def _literal_path(value: str) -> str:
    """Return an unquoted static path, rejecting shell expansion and dynamic text."""

    candidate = value.strip().strip("'\"")
    if not candidate or any(token in candidate for token in ("$", "`", "*", "?", "[", "]")):
        return ""
    return candidate


def _argv_from_command_node(source: str, node) -> tuple[str, ...] | None:
    if any(child.type in {"command_substitution", "expansion", "simple_expansion", "process_substitution"}
           for child in _walk(node)):
        return None
    try:
        argv = tuple(shlex.split(_node_text(source, node)))
    except ValueError:
        return None
    return argv or None


def literal_shell_commands(command: str) -> tuple[tuple[str, ...], ...]:
    """Return isolated literal argv, excluding expansions and invalid shell syntax."""
    tree = _PARSER.parse(command.encode())
    if tree.root_node.has_error:
        return ()
    commands = []
    for node in _walk(tree.root_node):
        if node.type == "command" and (argv := _argv_from_command_node(command, node)) is not None:
            commands.append(argv)
    return tuple(commands)


def _stdout_redirect_paths(source: str, statement) -> tuple[str, ...]:
    """Return literal stdout redirect destinations of one redirected statement.

    Stderr redirects (``2>``), descriptor duplications (``2>&1``), input
    redirects (``<``), and non-literal destinations are excluded so a
    ``2>&1`` in a pipeline is never mistaken for an output file.
    """

    paths = []
    for child in statement.children:
        if child.type != "file_redirect":
            continue
        operators = {item.type for item in child.children if not item.is_named}
        if not operators.intersection({">", ">>", "&>", "&>>", ">&"}):
            continue
        descriptor = next((item for item in child.children if item.type == "file_descriptor"), None)
        if descriptor is not None and _node_text(source, descriptor).strip() != "1":
            continue
        destination = child.child_by_field_name("destination")
        if destination is None or destination.type not in {"word", "string", "raw_string"}:
            continue
        candidate = _literal_path(_node_text(source, destination))
        if candidate:
            paths.append(candidate)
    return tuple(dict.fromkeys(paths))


def literal_shell_commands_with_redirects(
    command: str,
) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """Return ``(argv, stdout redirect destinations)`` per literal command.

    Redirects are attributed to the command whose ``redirected_statement``
    they belong to, in the same document order as
    :func:`literal_shell_commands`, so callers can credit a redirect only to
    the executable that actually wrote it.
    """

    tree = _PARSER.parse(command.encode())
    if tree.root_node.has_error:
        return ()
    pairs = []

    def _visit(node, parent=None):
        if node.type == "command":
            argv = _argv_from_command_node(command, node)
            if argv is not None:
                redirects: tuple[str, ...] = ()
                if parent is not None and parent.type == "redirected_statement":
                    redirects = _stdout_redirect_paths(command, parent)
                pairs.append((argv, redirects))
        for child in node.children:
            _visit(child, node)

    _visit(tree.root_node)
    return tuple(pairs)


# --- Nested-executor expansion -------------------------------------------------
#
# ``bash -c``/``eval``/``xargs``/``python -c`` embed a second command in a
# string argument, so top-level argv alone cannot attribute crawls inside
# them. The expanded views below replace such a command with the literal
# commands its payload would run, recursively, so capability, subject and
# output binding all see the effective executable. An unparseable or opaque
# payload expands to nothing (fail-closed for binding); attempt detection
# in the workflow additionally scans the raw text for such forms.

_SHELL_EXECUTORS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_PYTHON_EXECUTORS = frozenset({"python", "python2", "python3", "pythonw", "pythonw3", "pypy", "pypy3"})
_MAX_EXPANSION_DEPTH = 6
_XARGS_VALUE_SHORT = frozenset({"I", "n", "d", "L", "P", "s", "a", "E"})
_XARGS_VALUE_LONG = frozenset({
    "--replace", "--max-args", "--delimiter", "--max-lines", "--max-procs",
    "--max-chars", "--arg-file", "--eof",
})


def expanded_shell_commands(command: str) -> tuple[tuple[str, ...], ...]:
    """Return literal argv with nested executors expanded to their payload."""

    return tuple(argv for argv, _redirects in expanded_shell_commands_with_redirects(command))


def expanded_shell_commands_with_redirects(
    command: str,
) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """Return ``(argv, stdout redirect destinations)`` with nested executors expanded.

    Document order matches :func:`literal_shell_commands_with_redirects`.
    Redirects from an outer statement are inherited by expanded payloads
    only when the payload itself declared none.
    """

    return _expand_command_with_redirects(str(command or ""), 0)


def _expand_command_with_redirects(
    command: str, depth: int,
) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    if depth > _MAX_EXPANSION_DEPTH or not command.strip():
        return ()
    tree = _PARSER.parse(command.encode())
    if tree.root_node.has_error:
        return ()
    pairs: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    def _visit(node, parent=None):
        if node.type == "command":
            argv = _argv_from_command_node(command, node)
            if argv is not None:
                redirects: tuple[str, ...] = ()
                if parent is not None and parent.type == "redirected_statement":
                    redirects = _stdout_redirect_paths(command, parent)
                pairs.extend(_expand_argv(argv, redirects, depth))
        for child in node.children:
            _visit(child, node)

    _visit(tree.root_node)
    return tuple(pairs)


def _strip_simple_wrappers(argv: tuple[str, ...]) -> tuple[str, list[str]] | None:
    """Return the effective executable and arguments behind simple wrappers."""

    if not argv:
        return None
    executable = PurePath(argv[0]).name.lower()
    rest = list(argv[1:])
    while executable in _WRAPPER_COMMANDS:
        rest = _skip_wrapper_options(rest, executable)
        if executable == "env":
            while rest and "=" in rest[0] and not rest[0].startswith("="):
                rest.pop(0)
        if executable == "timeout" and rest:
            rest.pop(0)  # Duration precedes the payload.
        if not rest:
            return None
        executable = PurePath(rest.pop(0)).name.lower()
    return executable, rest


def _find_c_flag(values: list[str]) -> str | None:
    """Return the script following a ``-c``/``--command`` flag, if any."""

    for index, token in enumerate(values):
        if token == "--":
            return None
        if token in {"-c", "--command"}:
            return values[index + 1] if index + 1 < len(values) else None
        if token.startswith("--command="):
            return token.split("=", 1)[1]
        if token.startswith("-") and not token.startswith("--") and token != "-" and "c" in token[1:]:
            return values[index + 1] if index + 1 < len(values) else None
    return None


def _xargs_template(values: list[str]) -> list[str] | None:
    """Return the command template ``xargs`` would run, or ``None`` for default echo."""

    index = 0
    while index < len(values):
        token = values[index]
        if token == "--":
            index += 1
            break
        if token.startswith("--"):
            index += 2 if "=" not in token and token in _XARGS_VALUE_LONG else 1
            continue
        if token.startswith("-") and token != "-":
            index += 2 if len(token) == 2 and token[1] in _XARGS_VALUE_SHORT else 1
            continue
        break
    return values[index:] or None


def _python_c_invocations(code: str) -> list[tuple[str, ...]]:
    """Extract command invocations embedded in ``python -c`` code via its AST.

    String lists (``subprocess.run(["katana", ...])``, including lists bound
    to a variable) and string constants passed to calls
    (``os.system("katana ...")``) are recovered; unparseable code yields
    nothing so binding fails closed.

    Only executed code is credited: statements are processed in source
    order, function bodies are expanded only at a call site, and
    constant-false guards are skipped. Execution receivers must resolve
    through ``import``/``from`` aliases to ``subprocess`` or ``os``.
    """

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return []
    invocations: list[tuple[str, ...]] = []
    # List/tuple and string values bound by name, in source order: only a
    # name bound before an execution call resolves to that call's argument.
    bindings: dict[str, tuple[str, ...]] = {}
    string_bindings: dict[str, str] = {}
    # Local name -> real module (``import subprocess as sp``) and
    # local name -> (module, original name) (``from os import system``).
    module_aliases: dict[str, str] = {}
    from_imports: dict[str, tuple[str, str]] = {}
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    lambdas: dict[str, ast.Lambda] = {}
    function_defaults: dict[str, dict[str, tuple[str, object]]] = {}
    lambda_defaults: dict[str, dict[str, tuple[str, object]]] = {}
    active_functions: set[str] = set()
    active_lambdas: set[str] = set()
    active_lambda_ids: set[int] = set()
    # Stack of ``ast.Global`` name sets for in-progress expansions; a child
    # expansion unions its preserved globals into its parent on return so a
    # nested ``global`` mutation is not rolled back by the parent's restore.
    global_preserve_stack: list[set[str]] = []
    # Stack of names in-place mutated during an expansion. Unlike rebinds,
    # mutations of a shared mutable object persist after the call, so the
    # restore step drops these names instead of rolling the mutation back.
    mutation_preserve_stack: list[set[str]] = []
    # Stack of parameter -> caller-name alias frames, one per expansion, so a
    # mutation through a parameter (``def f(argv): argv.clear()``) also
    # invalidates the caller's binding for the aliased object.
    parameter_alias_stack: list[dict[str, set[str]]] = []
    _MISSING = object()
    _MUTATING_METHODS = frozenset({
        "pop", "clear", "insert", "remove", "append", "extend", "sort", "reverse",
        "update", "setdefault", "popitem", "add", "discard", "intersection_update",
        "difference_update", "symmetric_difference_update", "__setitem__",
        "__delitem__", "__ior__",
    })
    _SUBPROCESS_ATTRS = frozenset({"run", "Popen", "call", "check_call", "check_output"})
    _OS_ATTRS = frozenset({
        "system", "popen", "getoutput", "getstatusoutput", "spawnl", "spawnlp",
        "execl", "execv", "execve",
    })

    def _add(candidate: tuple[str, ...]):
        if candidate and candidate[0] and not candidate[0].startswith("-") and candidate not in invocations:
            invocations.append(candidate)

    def _string_sequence(node) -> tuple[str, ...] | None:
        if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
            return None
        values = []
        for element in node.elts:
            if not (isinstance(element, ast.Constant) and isinstance(element.value, str)):
                return None
            values.append(element.value)
        if any(char.isspace() for char in values[0]):
            return None
        return tuple(values)

    def _split_string(value: str) -> tuple[str, ...] | None:
        try:
            return tuple(shlex.split(value))
        except ValueError:
            return None

    def _target_names(target) -> list[str]:
        """Names assigned by a plain/unpacking target (not subscript roots)."""
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, ast.Starred):
            return _target_names(target.value)
        if isinstance(target, (ast.Tuple, ast.List)):
            names: list[str] = []
            for element in target.elts:
                names.extend(_target_names(element))
            return names
        return []

    def _root_name(target) -> str | None:
        while isinstance(target, (ast.Subscript, ast.Attribute)):
            target = target.value
        return target.id if isinstance(target, ast.Name) else None

    def _drop_name(name: str):
        """Drop every tracked kind of binding for ``name``.

        Rebinding, deleting, or mutating a name must also invalidate stale
        import aliases and callable registrations: otherwise
        ``subprocess = None`` or ``del run`` would leave ``_is_execution_call``
        trusting an alias that no longer refers to the real module/function.
        """

        bindings.pop(name, None)
        string_bindings.pop(name, None)
        module_aliases.pop(name, None)
        from_imports.pop(name, None)
        functions.pop(name, None)
        lambdas.pop(name, None)
        function_defaults.pop(name, None)
        lambda_defaults.pop(name, None)

    def _record_mutation(name: str):
        """Record an in-place mutation for the innermost expansion, if any.

        The name is expanded through every parameter-alias frame so a
        mutation through a parameter also invalidates the caller binding
        that supplied the aliased object.
        """

        if not mutation_preserve_stack:
            return
        expanded = {name}
        queue = [name]
        while queue:
            current = queue.pop()
            for frame in parameter_alias_stack:
                for source in frame.get(current, ()):
                    if source not in expanded:
                        expanded.add(source)
                        queue.append(source)
        mutation_preserve_stack[-1].update(expanded)

    def _invalidate(target):
        for name in _target_names(target):
            _drop_name(name)
        # Attribute/subscript assignment mutates the root object, so drop
        # any binding/alias for the root wherever it appears in the target.
        for child in ast.walk(target):
            if isinstance(child, (ast.Subscript, ast.Attribute)):
                root = _root_name(child)
                if root:
                    _record_mutation(root)
                    _drop_name(root)

    def _all_states():
        return (bindings, string_bindings, module_aliases, from_imports,
                functions, lambdas, function_defaults, lambda_defaults)

    def _snapshot_state():
        return tuple(dict(state) for state in _all_states())

    def _restore_state(snapshot, preserve_names=frozenset(), invalidate_names=frozenset()):
        """Restore ``snapshot`` while keeping ``preserve_names`` as expanded.

        Used for ``global`` names in an expanded function: mutations to them
        are module-level and must survive the call, unlike local rebinds.
        ``invalidate_names`` are names in-place mutated during expansion;
        they are dropped from the restored state (unless preserved, where
        the preserved final state already reflects the mutation).
        """

        captured = {}
        for name in preserve_names:
            captured[name] = tuple(
                (state.get(name, _MISSING), name in state) for state in _all_states()
            )
        for state, saved in zip(_all_states(), snapshot, strict=True):
            state.clear()
            state.update(saved)
        for name, entries in captured.items():
            for state, (value, present) in zip(_all_states(), entries, strict=True):
                if present:
                    state[name] = value
                else:
                    state.pop(name, None)
        for name in invalidate_names:
            if name in preserve_names:
                continue
            for state in _all_states():
                state.pop(name, None)

    def _bind_parameters(definition_args, call_node: ast.Call, *, captured_defaults=None,
                           alias_frame=None):
        """Bind supplied arguments, then defaults, then invalidate the rest.

        Parameters are local: an unbound parameter never falls through to
        the caller's binding. ``*args`` becomes the tuple of extra
        positional string values (invalid if any is not a single string);
        ``**kwargs`` is always a dict, never a string sequence, so it is
        invalidated. Defaults are the values captured at definition time.
        """

        if captured_defaults is None:
            captured_defaults = {}
        positionals = [*definition_args.posonlyargs, *definition_args.args]
        bound: set[str] = set()
        # Resolve every supplied argument against the caller state first, then
        # drop every registry for every parameter name before applying the
        # plan. Resolving first keeps a call-site ``Name`` that shares a
        # parameter's name (``def f(cmd): ...; f(cmd)``) bound to the caller
        # value; dropping first would make a parameter shadow imports,
        # from-imports, functions and lambdas only in the value registries
        # while ``_is_execution_call`` and dispatch kept trusting the stale
        # global registrations. Captured defaults were already resolved at
        # definition time, so they need no caller lookup.
        plan: dict[str, tuple[str, object]] = {}

        def _plan_value(parameter_name: str, value_node):
            if isinstance(value_node, ast.Name) and alias_frame is not None:
                alias_frame.setdefault(parameter_name, set()).add(value_node.id)
            sequence = _resolve_argument(value_node)
            if sequence is not None:
                plan[parameter_name] = ("seq", sequence)
            elif isinstance(value_node, ast.Constant) and isinstance(value_node.value, str):
                plan[parameter_name] = ("str", value_node.value)
            else:
                plan[parameter_name] = ("unknown", None)
            bound.add(parameter_name)

        def _plan_captured(parameter_name: str):
            captured = captured_defaults.get(parameter_name)
            if captured is None:
                plan[parameter_name] = ("unknown", None)
            else:
                plan[parameter_name] = captured

        for parameter, argument in zip(positionals, call_node.args, strict=False):
            _plan_value(parameter.arg, argument)
        for keyword in call_node.keywords:
            if keyword.arg is None:
                continue
            posonly = next((param for param in definition_args.posonlyargs if param.arg == keyword.arg), None)
            if posonly is not None:
                # Positional-only parameters cannot be bound by keyword.
                plan[posonly.arg] = ("unknown", None)
                bound.add(posonly.arg)
                continue
            target = next((param for param in [*definition_args.args, *definition_args.kwonlyargs]
                           if param.arg == keyword.arg), None)
            if target is not None:
                _plan_value(target.arg, keyword.value)
        for parameter in positionals:
            if parameter.arg not in bound:
                _plan_captured(parameter.arg)
        for parameter in definition_args.kwonlyargs:
            if parameter.arg not in bound:
                _plan_captured(parameter.arg)
        if definition_args.vararg is not None:
            extra_args = call_node.args[len(positionals):]
            values: list[str] = []
            valid = bool(extra_args)
            for argument in extra_args:
                single = None
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    single = argument.value
                elif isinstance(argument, ast.Name) and argument.id in string_bindings:
                    single = string_bindings[argument.id]
                if single is None:
                    valid = False
                    break
                values.append(single)
            if valid:
                plan[definition_args.vararg.arg] = ("seq", tuple(values))
            else:
                plan[definition_args.vararg.arg] = ("unknown", None)
        if definition_args.kwarg is not None:
            plan[definition_args.kwarg.arg] = ("unknown", None)

        parameter_names = [parameter.arg for parameter in positionals]
        parameter_names.extend(parameter.arg for parameter in definition_args.kwonlyargs)
        if definition_args.vararg is not None:
            parameter_names.append(definition_args.vararg.arg)
        if definition_args.kwarg is not None:
            parameter_names.append(definition_args.kwarg.arg)
        for parameter_name in dict.fromkeys(parameter_names):
            _drop_name(parameter_name)
        for parameter_name, (kind, value) in plan.items():
            if kind == "seq":
                bindings[parameter_name] = value
            elif kind == "str":
                string_bindings[parameter_name] = value

    # Folded constants are capped by magnitude, not just by per-operation
    # operand limits: nested folds (``((2**1024)**1024)**1024``) otherwise
    # compound past any single-operation bound. Estimates are checked
    # before computing and results are re-checked after, so an over-cap
    # fold becomes unknown (``_MISSING``) instead of unbounded data.
    _MAX_CONSTANT_INT_BITS = 1024
    _MAX_CONSTANT_SEQUENCE_LENGTH = 1024

    def _magnitude_exceeds_cap(value) -> bool:
        if isinstance(value, int):
            return value.bit_length() > _MAX_CONSTANT_INT_BITS
        return isinstance(value, (str, bytes)) and len(value) > _MAX_CONSTANT_SEQUENCE_LENGTH

    def _bounded_constant(value):
        return _MISSING if _magnitude_exceeds_cap(value) else value

    def _int_log2_estimate(value: int) -> float:
        bits = abs(value).bit_length()
        if bits <= 53:
            return math.log2(abs(value))
        return (bits - 53) + math.log2(abs(value) >> (bits - 53))

    def _binop_estimate_exceeds(op, left, right) -> bool:
        """Whether ``left <op> right`` is estimated to exceed the cap.

        Integer estimates are safe upper bounds; the power estimate uses
        ``log2`` with a small slack and the post-computation bound check
        enforces the cap exactly, so computing a value that passes the
        estimate can never build more than a few bits over the cap.
        """

        if isinstance(op, ast.Pow):
            if isinstance(left, int) and isinstance(right, int) and right and left not in (-1, 0, 1):
                return abs(right) * _int_log2_estimate(left) > _MAX_CONSTANT_INT_BITS + 2
            return False
        if isinstance(op, ast.LShift) and isinstance(left, int) and isinstance(right, int):
            return left.bit_length() + right > _MAX_CONSTANT_INT_BITS
        if isinstance(op, ast.Mult):
            if isinstance(left, (str, bytes)) and isinstance(right, int):
                return len(left) * abs(right) > _MAX_CONSTANT_SEQUENCE_LENGTH
            if isinstance(right, (str, bytes)) and isinstance(left, int):
                return len(right) * abs(left) > _MAX_CONSTANT_SEQUENCE_LENGTH
            if isinstance(left, int) and isinstance(right, int):
                return left.bit_length() + right.bit_length() > _MAX_CONSTANT_INT_BITS
        if isinstance(op, (ast.Add, ast.Sub)):
            if isinstance(left, int) and isinstance(right, int):
                return max(left.bit_length(), right.bit_length()) + 1 > _MAX_CONSTANT_INT_BITS
            if isinstance(left, (str, bytes)) and isinstance(right, (str, bytes)):
                return len(left) + len(right) > _MAX_CONSTANT_SEQUENCE_LENGTH
        return False

    def _constant_value(node):
        """Return the constant value of ``node``, or ``_MISSING`` if unknown.

        Handles constants, ``not``/numeric unary ops, binary arithmetic,
        ``and``/``or`` and chained comparisons recursively; any non-constant
        operand makes the whole expression unknown.
        """

        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = _constant_value(node.operand)
            return _MISSING if inner is _MISSING else not bool(inner)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd, ast.Invert)):
            inner = _constant_value(node.operand)
            if inner is _MISSING or not isinstance(inner, (int, float, complex)) \
                    or isinstance(inner, bool):
                return _MISSING
            try:
                if isinstance(node.op, ast.USub):
                    result = -inner
                elif isinstance(node.op, ast.UAdd):
                    result = +inner
                else:
                    result = ~inner
            except TypeError:
                return _MISSING
            return _bounded_constant(result)
        if isinstance(node, ast.BinOp):
            left = _constant_value(node.left)
            if left is _MISSING:
                return _MISSING
            right = _constant_value(node.right)
            if right is _MISSING:
                return _MISSING
            if isinstance(left, bool) or isinstance(right, bool):
                return _MISSING
            # Bound potentially explosive folds (huge powers, shifts and
            # repetitions) so a constant guard cannot build unbounded data.
            if isinstance(node.op, ast.Pow) and isinstance(right, int) and abs(right) > 1024:
                return _MISSING
            if isinstance(node.op, ast.LShift) and (not isinstance(right, int) or right < 0 or right > 1024):
                return _MISSING
            if isinstance(node.op, ast.Mult) and isinstance(left, (str, bytes)) \
                    and isinstance(right, int) and abs(right) > 1024:
                return _MISSING
            if isinstance(node.op, ast.Mult) and isinstance(right, (str, bytes)) \
                    and isinstance(left, int) and abs(left) > 1024:
                return _MISSING
            # Magnitude cap: reject oversized operands and estimated
            # results before computing, then re-check the actual result,
            # so nested folds cannot compound past the cap.
            if _magnitude_exceeds_cap(left) or _magnitude_exceeds_cap(right):
                return _MISSING
            if _binop_estimate_exceeds(node.op, left, right):
                return _MISSING
            try:
                if isinstance(node.op, ast.Add):
                    result = left + right
                elif isinstance(node.op, ast.Sub):
                    result = left - right
                elif isinstance(node.op, ast.Mult):
                    result = left * right
                elif isinstance(node.op, ast.Div):
                    result = left / right
                elif isinstance(node.op, ast.FloorDiv):
                    result = left // right
                elif isinstance(node.op, ast.Mod):
                    result = left % right
                elif isinstance(node.op, ast.Pow):
                    result = left ** right
                elif isinstance(node.op, ast.LShift):
                    result = left << right
                elif isinstance(node.op, ast.RShift):
                    result = left >> right
                elif isinstance(node.op, ast.BitOr):
                    result = left | right
                elif isinstance(node.op, ast.BitAnd):
                    result = left & right
                elif isinstance(node.op, ast.BitXor):
                    result = left ^ right
                else:
                    return _MISSING
            except Exception:
                return _MISSING
            return _bounded_constant(result)
        if isinstance(node, ast.BoolOp) and node.values:
            if isinstance(node.op, ast.And):
                for value_node in node.values:
                    value = _constant_value(value_node)
                    if value is _MISSING:
                        return _MISSING
                    if not bool(value):
                        return value
                return value
            for value_node in node.values:
                value = _constant_value(value_node)
                if value is _MISSING:
                    return _MISSING
                if bool(value):
                    return value
            return value
        if isinstance(node, ast.Compare):
            left = _constant_value(node.left)
            if left is _MISSING:
                return _MISSING
            current = left
            for op, comparator in zip(node.ops, node.comparators, strict=True):
                right = _constant_value(comparator)
                if right is _MISSING:
                    return _MISSING
                try:
                    if isinstance(op, ast.Eq):
                        result = current == right
                    elif isinstance(op, ast.NotEq):
                        result = current != right
                    elif isinstance(op, ast.Lt):
                        result = current < right
                    elif isinstance(op, ast.LtE):
                        result = current <= right
                    elif isinstance(op, ast.Gt):
                        result = current > right
                    elif isinstance(op, ast.GtE):
                        result = current >= right
                    elif isinstance(op, ast.In):
                        result = current in right
                    elif isinstance(op, ast.NotIn):
                        result = current not in right
                    elif isinstance(op, ast.Is):
                        result = current is right
                    elif isinstance(op, ast.IsNot):
                        result = current is not right
                    else:
                        return _MISSING
                except Exception:
                    return _MISSING
                if not result:
                    return False
                current = right
            return True
        return _MISSING

    def _constant_truthiness(node) -> bool | None:
        if isinstance(node, ast.Compare):
            value = _constant_value(node)
            return None if value is _MISSING else bool(value)
        if isinstance(node, ast.Constant):
            value = node.value
            if value is True or (isinstance(value, (int, float, complex)) and value != 0) \
                    or (isinstance(value, (str, bytes)) and value):
                return True
            if value is False or value is None or (isinstance(value, (int, float, complex)) and value == 0) \
                    or (isinstance(value, (str, bytes)) and not value):
                return False
            return None
        if isinstance(node, ast.UnaryOp):
            # Delegate through the recursive folder so ``not``/``-``/``+``/``~``
            # over any foldable operand (BinOp, BoolOp, Compare, ...) resolve
            # like bare BinOps do; ``_MISSING`` stays unknown.
            value = _constant_value(node)
            return None if value is _MISSING else bool(value)
        if isinstance(node, ast.BoolOp):
            values = [_constant_truthiness(value) for value in node.values]
            if isinstance(node.op, ast.And):
                if any(value is False for value in values):
                    return False
                return None if any(value is None for value in values) else True
            if any(value is True for value in values):
                return True
            return None if any(value is None for value in values) else False
        if isinstance(node, ast.BinOp):
            value = _constant_value(node)
            return None if value is _MISSING else bool(value)
        return None

    def _is_execution_call(node) -> bool:
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            module = module_aliases.get(node.func.value.id)
            if module == "subprocess":
                return node.func.attr in _SUBPROCESS_ATTRS
            if module == "os":
                return node.func.attr in _OS_ATTRS
            return False
        if isinstance(node.func, ast.Name):
            imported = from_imports.get(node.func.id)
            if imported is None:
                return False
            module, original = imported
            return (module, original) in {
                ("subprocess", attr) for attr in _SUBPROCESS_ATTRS
            } | {("os", attr) for attr in _OS_ATTRS}
        return False

    def _is_shlex_split(node) -> bool:
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            return module_aliases.get(node.func.value.id) == "shlex" and node.func.attr == "split"
        return isinstance(node.func, ast.Name) and from_imports.get(node.func.id) == ("shlex", "split")

    def _resolve_argument(argument) -> tuple[str, ...] | None:
        sequence = _string_sequence(argument)
        if sequence is not None:
            return sequence
        if isinstance(argument, ast.Name):
            # Only sequence bindings resolve directly; a name rebound to a
            # plain string is invalidated, not resolved as a command.
            return bindings.get(argument.id)
        if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
            return _split_string(argument.value)
        if isinstance(argument, ast.Call) and _is_shlex_split(argument) and argument.args:
            source = argument.args[0]
            if isinstance(source, ast.Constant) and isinstance(source.value, str):
                return _split_string(source.value)
            if isinstance(source, ast.Name) and source.id in string_bindings:
                return _split_string(string_bindings[source.id])
        return None

    def _capture_default_value(node) -> tuple[str, object]:
        """Resolve a default at definition time as ("seq"|"str"|"unknown", v)."""

        sequence = _resolve_argument(node)
        if sequence is not None:
            return ("seq", sequence)
        if isinstance(node, ast.Name) and node.id in string_bindings:
            return ("str", string_bindings[node.id])
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return ("str", node.value)
        return ("unknown", None)

    def _capture_defaults(definition_args) -> dict[str, tuple[str, object]]:
        """Capture every declared default, aligned with its parameter."""

        captured: dict[str, tuple[str, object]] = {}
        positionals = [*definition_args.posonlyargs, *definition_args.args]
        if definition_args.defaults:
            for parameter, default in zip(
                    positionals[-len(definition_args.defaults):], definition_args.defaults, strict=True):
                captured[parameter.arg] = _capture_default_value(default)
        for parameter, default in zip(definition_args.kwonlyargs, definition_args.kw_defaults, strict=True):
            if default is not None:
                captured[parameter.arg] = _capture_default_value(default)
        return captured

    def _own_declared_globals(definition) -> set[str]:
        """``ast.Global`` names declared by the function's own executed code.

        Nested scopes are not descended into, and constant-falsy ``if`` /
        ``while`` branches do not declare globals, mirroring ``_visit``.
        """

        declared: set[str] = set()

        def _collect(node):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                return
            if isinstance(node, ast.Global):
                declared.update(node.names)
                return
            if isinstance(node, ast.If):
                truthiness = _constant_truthiness(node.test)
                if truthiness is False:
                    targets = node.orelse
                elif truthiness is True:
                    targets = node.body
                else:
                    targets = [*node.body, *node.orelse]
                for statement in targets:
                    _collect(statement)
                return
            if isinstance(node, ast.While):
                if _constant_truthiness(node.test) is not False:
                    for statement in [*node.body, *node.orelse]:
                        _collect(statement)
                return
            for child in ast.iter_child_nodes(node):
                _collect(child)

        for statement in definition.body:
            _collect(statement)
        return declared

    def _expand_function(name: str, node: ast.Call):
        definition = functions[name]
        snapshot = _snapshot_state()
        global_preserve_stack.append(_own_declared_globals(definition))
        mutation_preserve_stack.append(set())
        parameter_alias_stack.append({})
        active_functions.add(name)
        try:
            _bind_parameters(definition.args, node,
                               captured_defaults=function_defaults.get(name, {}),
                               alias_frame=parameter_alias_stack[-1])
            for statement in definition.body:
                _visit(statement)
        finally:
            active_functions.discard(name)
            parameter_alias_stack.pop()
            mutations = mutation_preserve_stack.pop()
            if mutation_preserve_stack:
                mutation_preserve_stack[-1].update(mutations)
            preserve = global_preserve_stack.pop()
            if global_preserve_stack:
                global_preserve_stack[-1].update(preserve)
            _restore_state(snapshot, preserve, mutations)

    def _expand_lambda_node(lambda_node: ast.Lambda, node: ast.Call, *, key=None):
        snapshot = _snapshot_state()
        if key is not None:
            captured = lambda_defaults.get(key, {})
        else:
            # Inline lambdas are defined at their call site.
            captured = _capture_defaults(lambda_node.args)
        global_preserve_stack.append(set())
        mutation_preserve_stack.append(set())
        parameter_alias_stack.append({})
        if key is not None:
            active_lambdas.add(key)
        else:
            active_lambda_ids.add(id(lambda_node))
        try:
            _bind_parameters(lambda_node.args, node, captured_defaults=captured,
                               alias_frame=parameter_alias_stack[-1])
            _visit(lambda_node.body)
        finally:
            if key is not None:
                active_lambdas.discard(key)
            else:
                active_lambda_ids.discard(id(lambda_node))
            parameter_alias_stack.pop()
            mutations = mutation_preserve_stack.pop()
            if mutation_preserve_stack:
                mutation_preserve_stack[-1].update(mutations)
            preserve = global_preserve_stack.pop()
            if global_preserve_stack:
                global_preserve_stack[-1].update(preserve)
            _restore_state(snapshot, preserve, mutations)

    def _register_lambda(name: str, lambda_node: ast.Lambda):
        for default in [*lambda_node.args.defaults,
                       *[d for d in lambda_node.args.kw_defaults if d is not None]]:
            _visit(default)
        captured = _capture_defaults(lambda_node.args)
        _drop_name(name)
        lambdas[name] = lambda_node
        lambda_defaults[name] = captured

    def _visit(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                _visit(decorator)
            for default in [*node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]]:
                _visit(default)
            captured = _capture_defaults(node.args)
            _drop_name(node.name)
            functions[node.name] = node
            function_defaults[node.name] = captured
            return
        if isinstance(node, ast.Lambda):
            # Never executed at definition time: register only through a
            # binding assignment, and expand only at a call site.
            for default in [*node.args.defaults,
                           *[d for d in node.args.kw_defaults if d is not None]]:
                _visit(default)
            return
        if isinstance(node, ast.Assign):
            if isinstance(node.value, ast.Lambda):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        _register_lambda(target.id, node.value)
                    else:
                        _invalidate(target)
                        _visit(target)
                return
            _visit(node.value)
            sequence = _string_sequence(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    _drop_name(target.id)
                    if sequence is not None:
                        bindings[target.id] = sequence
                    elif isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        string_bindings[target.id] = node.value.value
                else:
                    _invalidate(target)
                    _visit(target)
            return
        if isinstance(node, ast.AnnAssign):
            if node.value is None:
                return
            if isinstance(node.value, ast.Lambda) and isinstance(node.target, ast.Name):
                _register_lambda(node.target.id, node.value)
                return
            _visit(node.value)
            if isinstance(node.target, ast.Name):
                _drop_name(node.target.id)
                sequence = _string_sequence(node.value)
                if sequence is not None:
                    bindings[node.target.id] = sequence
                elif isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    string_bindings[node.target.id] = node.value.value
            else:
                _invalidate(node.target)
                _visit(node.target)
            return
        if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            if isinstance(node.value, ast.Lambda):
                _register_lambda(node.target.id, node.value)
            else:
                _visit(node.value)
                _drop_name(node.target.id)
                sequence = _string_sequence(node.value)
                if sequence is not None:
                    bindings[node.target.id] = sequence
                elif isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    string_bindings[node.target.id] = node.value.value
            return
        if isinstance(node, ast.AugAssign):
            _visit(node.target)
            _visit(node.value)
            _invalidate(node.target)
            if isinstance(node.target, ast.Name):
                # ``name += ...`` on a mutable (list/dict/set) is in place;
                # record it so expansion does not roll the change back.
                _record_mutation(node.target.id)
            return
        if isinstance(node, ast.Delete):
            for target in node.targets:
                _visit(target)
                _invalidate(target)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                _drop_name(local)
                module_aliases[local] = alias.name
            return
        if isinstance(node, ast.ImportFrom):
            if node.module:
                for alias in node.names:
                    local = alias.asname or alias.name
                    _drop_name(local)
                    from_imports[local] = (node.module, alias.name)
            return
        if isinstance(node, ast.If):
            truthiness = _constant_truthiness(node.test)
            if truthiness is False:
                for statement in node.orelse:
                    _visit(statement)
            elif truthiness is True:
                for statement in node.body:
                    _visit(statement)
            else:
                _visit(node.test)
                for statement in [*node.body, *node.orelse]:
                    _visit(statement)
            return
        if isinstance(node, ast.While):
            if _constant_truthiness(node.test) is False:
                return
            _visit(node.test)
            for statement in [*node.body, *node.orelse]:
                _visit(statement)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            _visit(node.iter)
            _invalidate(node.target)
            for statement in [*node.body, *node.orelse]:
                _visit(statement)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                _visit(item.context_expr)
                if item.optional_vars is not None:
                    _invalidate(item.optional_vars)
            for statement in node.body:
                _visit(statement)
            return
        if isinstance(node, ast.IfExp):
            truthiness = _constant_truthiness(node.test)
            if truthiness is False:
                _visit(node.orelse)
            elif truthiness is True:
                _visit(node.body)
            else:
                _visit(node.test)
                _visit(node.body)
                _visit(node.orelse)
            return
        if isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Name) and node.func.id in functions
                    and node.func.id not in active_functions and len(active_functions) < 8):
                for argument in node.args:
                    _visit(argument)
                for keyword in node.keywords:
                    _visit(keyword.value)
                _expand_function(node.func.id, node)
                return
            if (isinstance(node.func, ast.Name) and node.func.id in lambdas
                    and node.func.id not in active_lambdas and len(active_lambdas) < 8):
                for argument in node.args:
                    _visit(argument)
                for keyword in node.keywords:
                    _visit(keyword.value)
                _expand_lambda_node(lambdas[node.func.id], node, key=node.func.id)
                return
            if isinstance(node.func, ast.Lambda) and id(node.func) not in active_lambda_ids:
                for argument in node.args:
                    _visit(argument)
                for keyword in node.keywords:
                    _visit(keyword.value)
                _expand_lambda_node(node.func, node)
                return
            if _is_execution_call(node):
                # Only the first positional (or ``args=``) is the command;
                # later positionals are bufsize and friends, not commands.
                candidates = [node.args[0]] if node.args else [
                    keyword.value for keyword in node.keywords if keyword.arg == "args"
                ][:1]
                for candidate in candidates:
                    resolved = _resolve_argument(candidate)
                    if resolved is not None:
                        _add(resolved)
            for child in ast.iter_child_nodes(node):
                _visit(child)
            # A mutating method call changes the bound sequence in place, so
            # the earlier binding no longer describes what a later call sees.
            # Read-only methods (copy/index/count/...) do not invalidate.
            if isinstance(node.func, ast.Attribute) and node.func.attr in _MUTATING_METHODS:
                receiver_root = _root_name(node.func.value)
                if receiver_root:
                    _record_mutation(receiver_root)
                    bindings.pop(receiver_root, None)
            return
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    return invocations


def _expand_argv(
    argv: tuple[str, ...], redirects: tuple[str, ...], depth: int,
) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    if depth > _MAX_EXPANSION_DEPTH or not argv:
        return [(argv, redirects)]
    stripped = _strip_simple_wrappers(argv)
    if stripped is None:
        return [(argv, redirects)]
    executable, rest = stripped
    if executable in _SHELL_EXECUTORS:
        script = _find_c_flag(rest)
        if script is None:
            return [(argv, redirects)]
        return [(inner, inner_redirects or redirects)
                for inner, inner_redirects in _expand_command_with_redirects(script, depth + 1)]
    if executable == "eval":
        if not rest:
            return [(argv, redirects)]
        return [(inner, inner_redirects or redirects)
                for inner, inner_redirects in _expand_command_with_redirects(" ".join(rest), depth + 1)]
    if executable == "xargs":
        template = _xargs_template(rest)
        if template is None:
            return [(argv, redirects)]
        return _expand_argv(tuple(template), redirects, depth + 1)
    if executable in _PYTHON_EXECUTORS:
        script = _find_c_flag(rest)
        if script is None:
            return [(argv, redirects)]
        invocations = _python_c_invocations(script)
        if not invocations:
            return [(argv, redirects)]
        expanded: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
        for invocation in invocations:
            expanded.extend(_expand_argv(invocation, redirects, depth + 1))
        return expanded or [(argv, redirects)]
    return [(argv, redirects)]
