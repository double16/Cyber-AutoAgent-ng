"""Tests for deterministic static shell execution provenance."""

import pytest

from modules.tools.shell_provenance import shell_execution_provenance


def test_provenance_extracts_wrapped_command_and_operation_outputs(tmp_path):
    provenance = shell_execution_provenance(
        f"cd {tmp_path}\ntimeout 60 katana -u http://target.test/ -o crawl.txt 2> crawl.log",
        str(tmp_path.parent),
    )

    assert provenance.parsed is True
    assert provenance.executables == ("cd", "timeout", "katana")
    assert provenance.output_paths == (str(tmp_path / "crawl.txt"), str(tmp_path / "crawl.log"))


def test_provenance_discovers_chained_wrappers_and_pipeline_commands(tmp_path):
    provenance = shell_execution_provenance(
        "env MODE=test nice -n 5 httpx -u http://target.test/ -o result.txt | grep status",
        str(tmp_path),
    )

    assert provenance.parsed is True
    assert provenance.executables == ("env", "nice", "httpx", "grep")
    assert provenance.output_paths == (str(tmp_path / "result.txt"),)


def test_provenance_rejects_malformed_or_dynamic_output_paths(tmp_path):
    malformed = shell_execution_provenance("katana -u 'unterminated", str(tmp_path))
    dynamic = shell_execution_provenance("katana -u http://target.test/ -o $OUTPUT", str(tmp_path))

    assert malformed == type(malformed)((), (), False)
    assert dynamic.parsed is True
    assert dynamic.output_paths == ()


def test_provenance_expands_static_loop_url_collection():
    provenance = shell_execution_provenance(
        'for path in /api /login /admin; do curl -sS "http://target.test${path}"; done'
    )

    assert provenance.urls == ()
    assert provenance.collection_urls == (
        "http://target.test/api",
        "http://target.test/login",
        "http://target.test/admin",
    )


def test_provenance_handles_empty_and_wrapper_only_commands():
    assert shell_execution_provenance("").parsed is False
    provenance = shell_execution_provenance("timeout --foreground 30")
    assert provenance.parsed is True
    assert provenance.executables == ("timeout",)


def test_provenance_extracts_literal_urls_but_rejects_dynamic_values():
    provenance = shell_execution_provenance(
        "curl https://target.test/api, ftp://files.test/archive; curl https://target.test/$PATH"
    )

    assert provenance.urls == ("https://target.test/api", "ftp://files.test/archive")


def test_provenance_rejects_dynamic_loop_collections_and_unrelated_templates():
    dynamic = shell_execution_provenance('for path in $PATHS; do curl "http://target.test/${path}"; done')
    unrelated = shell_execution_provenance('for path in /api; do curl "http://target.test/static"; done')

    assert dynamic.collection_urls == ()
    assert unrelated.collection_urls == ()


def test_provenance_handles_wrapper_options_and_absolute_output_path(tmp_path):
    output = tmp_path / "result.json"
    provenance = shell_execution_provenance(
        f"sudo -u root env MODE=test command curl https://target.test -o {output}"
    )

    assert provenance.executables == ("sudo", "env", "command", "curl")
    assert provenance.output_paths == (str(output),)


@pytest.mark.parametrize("command,expected", [
    ("crawler --headers '/private/header file'", (("crawler", "--headers", "/private/header file"),)),
    ("echo ok && crawler -H headers | tail -5", (("echo", "ok"), ("crawler", "-H", "headers"), ("tail", "-5"))),
    ("crawler -H $HEADERS", ()),
    ("crawler -H $(cat path)", (("cat", "path"),)),
    ("crawler 'unclosed", ()),
    ("", ()),
])
def test_literal_shell_commands_bind_arguments_to_individual_commands(command, expected):
    from modules.tools.shell_provenance import literal_shell_commands

    assert literal_shell_commands(command) == expected


def test_provenance_extracts_equals_output_forms(tmp_path):
    provenance = shell_execution_provenance(
        "katana -u http://target.test/ -o=artifacts/a.jsonl --output=artifacts/b.jsonl",
        str(tmp_path),
    )

    assert provenance.output_paths == (str(tmp_path / "artifacts" / "a.jsonl"),
                                       str(tmp_path / "artifacts" / "b.jsonl"))


@pytest.mark.parametrize("command,expected", [
    ('katana -u "http://x/" > artifacts/a.jsonl', ((("katana", "-u", "http://x/"), ("artifacts/a.jsonl",)),)),
    (("curl -s http://x/ > artifacts/a.jsonl; katana -u http://x/"),
     ((("curl", "-s", "http://x/"), ("artifacts/a.jsonl",)), (("katana", "-u", "http://x/"), ()))),
    (("timeout 240 katana -u http://x/ -v 2>&1 | tee artifacts/log"),
     ((("timeout", "240", "katana", "-u", "http://x/", "-v"), ()), (("tee", "artifacts/log"), ()))),
    ("katana -u http://x/ >> artifacts/a.jsonl 2> artifacts/err.log",
     ((("katana", "-u", "http://x/"), ("artifacts/a.jsonl",)),)),
    ("katana -u http://x/ > $OUT", ((("katana", "-u", "http://x/"), ()),)),
])
def test_literal_shell_commands_with_redirects_attributes_per_command(command, expected):
    from modules.tools.shell_provenance import literal_shell_commands_with_redirects

    assert literal_shell_commands_with_redirects(command) == expected


@pytest.mark.parametrize("command", [
    "timeout -s KILL 240 katana -u http://target.test/",
    "timeout --signal=KILL 240 katana -u http://target.test/",
    "timeout -p 240 katana -u http://target.test/",
    "sudo -n katana -u http://target.test/",
    "sudo -p prompt katana -u http://target.test/",
    "stdbuf -i 0 katana -u http://target.test/",
    "stdbuf -e 0 -o 0 katana -u http://target.test/",
    "nice -n 5 katana -u http://target.test/",
])
def test_provenance_unwraps_wrapper_value_and_flag_options(command):
    assert "katana" in shell_execution_provenance(command).executables


@pytest.mark.parametrize("command,expected", [
    ('bash -c \'katana -u http://target.test/ -o artifacts/a.jsonl\'',
     (("katana", "-u", "http://target.test/", "-o", "artifacts/a.jsonl"),)),
    ('bash -c \'timeout 240 katana -u http://target.test/ -o artifacts/a.jsonl\'',
     (("timeout", "240", "katana", "-u", "http://target.test/", "-o", "artifacts/a.jsonl"),)),
    ('eval \'katana -u http://target.test/ -o artifacts/a.jsonl\'',
     (("katana", "-u", "http://target.test/", "-o", "artifacts/a.jsonl"),)),
    ('echo http://target.test/ | xargs -I{} katana -u {} -o artifacts/a.jsonl',
     (("echo", "http://target.test/"), ("katana", "-u", "{}", "-o", "artifacts/a.jsonl"))),
    (('python3 -c \'import subprocess; subprocess.run(["katana", "-u", "http://target.test/", '
     '"-o", "artifacts/a.jsonl"])\''),
     (("katana", "-u", "http://target.test/", "-o", "artifacts/a.jsonl"),)),
    ('python3 -c \'import os; os.system("katana -u http://target.test/ -o artifacts/a.jsonl")\'',
     (("katana", "-u", "http://target.test/", "-o", "artifacts/a.jsonl"),)),
    ('python3 -c \'print("katana -u http://target.test/")\'',
     (("python3", "-c", 'print("katana -u http://target.test/")'),)),
    ('echo "katana -u http://target.test/"', (("echo", "katana -u http://target.test/"),)),
    ('bash -c \'katana -u "http://target.test/ -o artifacts/a.jsonl',
     ()),
])
def test_expanded_shell_commands_unwrap_nested_executors(command, expected):
    from modules.tools.shell_provenance import expanded_shell_commands

    assert expanded_shell_commands(command) == expected


@pytest.mark.parametrize("code", [
    'print(["katana", "-u", "http://target.test/", "-d", "3", "-j", "-o", "artifacts/katana_crawl.jsonl"])',
    'cmd=["katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"]; print(cmd)',
    'print(("katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"))',
    '["katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"]',
])
def test_expanded_shell_commands_rejects_python_list_and_tuple_mentions(code):
    # A crawl argv merely listed/printed in Python code is not an execution:
    # only list/tuple arguments of recognised execution calls expand.
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code,expected", [
    (('cmd=["katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"]; '
      'import subprocess; subprocess.run(cmd)'),
     (("katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"),)),
    (('cmd=("katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"); '
      'import subprocess; subprocess.run(cmd)'),
     (("katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"),)),
    (('cmd=["curl", "-s", "http://target.test/"]; '
      'cmd=["katana", "-u", "http://target.test/"]; import subprocess; subprocess.run(cmd)'),
     (("katana", "-u", "http://target.test/"),)),
])
def test_expanded_shell_commands_expands_variable_list_execution_calls(code, expected):
    # A list/tuple bound before an execution call resolves in source order,
    # so rebinding takes effect and only the bound value is credited.
    from modules.tools.shell_provenance import expanded_shell_commands

    assert expanded_shell_commands(f"python3 -c '{code}'") == expected


def test_expanded_shell_commands_does_not_resolve_use_before_assignment():
    from modules.tools.shell_provenance import expanded_shell_commands

    code = 'import subprocess; subprocess.run(cmd); cmd=["katana", "-u", "http://target.test/"]'
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


_KATANA_LIST = '["katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"]'
_KATANA_ARGV = ("katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl")


@pytest.mark.parametrize("code", [
    f'cmd={_KATANA_LIST}; cmd="echo hi"; import subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}; cmd=[]; import subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}; cmd=None; import subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}; cmd: list = "echo hi"; import subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}; del cmd; import subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}; cmd += "x"; import subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}; cmd[0] = "echo"; import subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}; cmd = cmd[1:]; import subprocess; subprocess.run(cmd)',
])
def test_python_c_invocations_invalidate_stale_bindings(code):
    # Reassignment to a non-sequence, deletion, or mutation must drop the
    # earlier crawl binding instead of crediting the stale argv.
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == []


@pytest.mark.parametrize("code", [
    f'def crawl():\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'async def crawl():\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if False:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'while False:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'import subprocess\nsubprocess.run({_KATANA_LIST}) if False else None',
    f'def crawl():\n    import subprocess\n    subprocess.run({_KATANA_LIST})\nif False:\n    crawl()',
])
def test_python_c_invocations_ignore_unexecuted_code(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == []


def test_python_c_invocations_expand_called_function_at_call_site():
    from modules.tools.shell_provenance import _python_c_invocations

    code = (
        f"cmd={_KATANA_LIST}\n"
        "def crawl():\n"
        "    import subprocess\n"
        "    subprocess.run(cmd)\n"
        "crawl()"
    )
    assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_python_c_invocations_expand_function_argument_binding():
    from modules.tools.shell_provenance import _python_c_invocations

    code = (
        "import subprocess\n"
        "def crawl(argv):\n"
        "    subprocess.run(argv)\n"
        f"crawl({_KATANA_LIST})"
    )
    assert _python_c_invocations(code) == [_KATANA_ARGV]


@pytest.mark.parametrize("code", [
    f'obj.run({_KATANA_LIST})',
    'foo.system("katana -u http://target.test/ -o artifacts/katana_crawl.jsonl")',
    f'run({_KATANA_LIST})',
    'system("katana -u http://target.test/")',
    'import subprocess\nsubprocess.system("katana -u http://target.test/")',
    f'import os\nos.run({_KATANA_LIST})',
])
def test_python_c_invocations_require_import_resolved_receiver(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == []


@pytest.mark.parametrize("code,expected", [
    (f'import subprocess as sp; sp.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'from subprocess import run; run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'from subprocess import Popen as spawn; spawn({_KATANA_LIST})', [_KATANA_ARGV]),
    ('from os import system; system("katana -u http://target.test/")',
     [("katana", "-u", "http://target.test/")]),
    ('import os as operating_system; operating_system.system("katana -u http://target.test/")',
     [("katana", "-u", "http://target.test/")]),
    (f'cmd: list = {_KATANA_LIST}; import subprocess; subprocess.run(cmd)', [_KATANA_ARGV]),
    (f'cmd={_KATANA_LIST}; import subprocess; subprocess.run(args=cmd)', [_KATANA_ARGV]),
    ('import shlex, subprocess; subprocess.run(shlex.split("katana -u http://target.test/"))',
     [("katana", "-u", "http://target.test/")]),
    ('import subprocess; subprocess.run("katana -u http://target.test/")',
     [("katana", "-u", "http://target.test/")]),
    (('import subprocess; subprocess.run("echo hi", '
      '["katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl"])'),
     [("echo", "hi")]),
])
def test_python_c_invocations_preserve_resolved_execution_forms(code, expected):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == expected


def test_expanded_shell_commands_rejects_stale_binding_after_rebind():
    from modules.tools.shell_provenance import expanded_shell_commands

    code = f'cmd={_KATANA_LIST}; cmd="echo hi"; import subprocess; subprocess.run(cmd)'
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code", [
    f'import subprocess; subprocess = None; subprocess.run({_KATANA_LIST})',
    f'import subprocess as sp; sp = None; sp.run({_KATANA_LIST})',
    f'from subprocess import run; run = lambda x: None; run({_KATANA_LIST})',
    f'import subprocess; del subprocess; subprocess.run({_KATANA_LIST})',
    f'import subprocess; subprocess: object = None; subprocess.run({_KATANA_LIST})',
    f'import subprocess; subprocess += 1; subprocess.run({_KATANA_LIST})',
    f'import subprocess; subprocess.run = None; subprocess.run({_KATANA_LIST})',
    f'from subprocess import run; run.x = 1; run({_KATANA_LIST})',
])
def test_python_c_invocations_invalidate_rebound_module_aliases(code):
    # Rebinding, annotating, augmenting, deleting, or mutating a module /
    # from-import alias must drop it instead of trusting a stale receiver.
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code,expected", [
    (f'import subprocess; subprocess = None; import subprocess; subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'import subprocess as sp; sp = None; import subprocess as sp; sp.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'from subprocess import run; run = None; from subprocess import run; run({_KATANA_LIST})', [_KATANA_ARGV]),
])
def test_python_c_invocations_reimport_restores_module_alias(code, expected):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == expected


@pytest.mark.parametrize("code", [
    f'import subprocess; f = lambda: subprocess.run({_KATANA_LIST})',
    f'import subprocess; cmd={_KATANA_LIST}; f = lambda: subprocess.run(cmd); cmd="echo hi"; f()',
])
def test_python_c_invocations_do_not_execute_never_called_lambdas(code):
    # A lambda body runs only at a call site, and then with bindings as of
    # the call -- not as of its definition.
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code,expected", [
    (f'import subprocess; f = lambda: subprocess.run({_KATANA_LIST}); f()', [_KATANA_ARGV]),
    (f'import subprocess; cmd="echo hi"; f = lambda: subprocess.run(cmd); cmd={_KATANA_LIST}; f()', [_KATANA_ARGV]),
    (f'import subprocess; f = lambda argv: subprocess.run(argv); f({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'import subprocess; f = lambda argv: subprocess.run(argv); f(argv={_KATANA_LIST})', [_KATANA_ARGV]),
])
def test_python_c_invocations_expand_called_lambdas_at_call_site(code, expected):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == expected


@pytest.mark.parametrize("code", [
    f'if not True:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'while not True:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'import subprocess\nsubprocess.run({_KATANA_LIST}) if not True else None',
    f'if False or False:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if True and False:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'while False or False:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if not (True and False):\n    pass\nelse:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_ignore_compound_constant_falsy_guards(code):
    # ``not``/``and``/``or`` over constants fold recursively, so compound
    # constant-false guards skip their bodies like bare ``False`` does.
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code", [
    f'if not False:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if True and True:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if not True:\n    pass\nelse:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'import subprocess\nsubprocess.run({_KATANA_LIST}) if True and not False else None',
])
def test_python_c_invocations_take_compound_constant_truthy_branches(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_python_c_invocations_keep_non_constant_guards_over_approximate():
    # Accepted limitation: a non-constant guard visits both branches.
    from modules.tools.shell_provenance import _python_c_invocations

    code = f'if cond:\n    import subprocess\n    subprocess.run({_KATANA_LIST})'
    assert _python_c_invocations(code) == [_KATANA_ARGV]


@pytest.mark.parametrize("code,expected", [
    ((f'cmd={_KATANA_LIST}\ndef f():\n    global cmd\n    cmd = "echo hi"\nf()\n'
      f'import subprocess\nsubprocess.run(cmd)'), []),
    ((f'cmd={_KATANA_LIST}\ndef f():\n    global cmd\n    del cmd\nf()\n'
      f'import subprocess\nsubprocess.run(cmd)'), []),
    ((f'cmd={_KATANA_LIST}\ndef f():\n    global subprocess\n    subprocess = None\n'
      f'import subprocess\nf()\nsubprocess.run({_KATANA_LIST})'), []),
    (('cmd="echo hi"\ndef f():\n    global cmd\n'
      f'    cmd={_KATANA_LIST}\nf()\nimport subprocess\nsubprocess.run(cmd)'), [_KATANA_ARGV]),
])
def test_python_c_invocations_global_rebinds_persist_after_expansion(code, expected):
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == expected
    if not expected:
        assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


def test_python_c_invocations_local_rebind_does_not_persist_after_expansion():
    # Without ``global`` the callee's rebind is local and the caller's
    # binding survives, in both directions.
    from modules.tools.shell_provenance import _python_c_invocations

    code = (f'cmd={_KATANA_LIST}\ndef f():\n    cmd = "echo hi"\nf()\n'
            f'import subprocess\nsubprocess.run(cmd)')
    assert _python_c_invocations(code) == [_KATANA_ARGV]


@pytest.mark.parametrize("mutation", [
    'cmd.pop(0)', 'cmd.clear()', 'cmd.insert(0, "echo")', 'cmd.remove("katana")',
    'cmd.append("x")', 'cmd.extend(["x"])', 'cmd.sort()', 'cmd.reverse()',
])
def test_python_c_invocations_invalidate_mutating_method_calls(mutation):
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    code = f'cmd={_KATANA_LIST}; {mutation}; import subprocess; subprocess.run(cmd)'
    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("read_only", ["cmd.copy()", "cmd.index('katana')", "cmd.count('katana')"])
def test_python_c_invocations_read_only_method_calls_preserve_binding(read_only):
    from modules.tools.shell_provenance import _python_c_invocations

    code = f'cmd={_KATANA_LIST}; {read_only}; import subprocess; subprocess.run(cmd)'
    assert _python_c_invocations(code) == [_KATANA_ARGV]


# --- Residual families (attempt 7) -------------------------------------------

@pytest.mark.parametrize("code", [
    f'cmd={_KATANA_LIST}\ndef f():\n    cmd.clear()\nf()\nimport subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}\ndef f():\n    cmd[0] = "echo"\nf()\nimport subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}\ndef f():\n    cmd.append("x")\nf()\nimport subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}\ndef f(argv):\n    argv.clear()\nf(cmd)\nimport subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}\ndef f(argv):\n    argv[0] = "echo"\nf(cmd)\nimport subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}\nf = lambda: cmd.clear()\nf()\nimport subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}\nf = lambda argv: argv.clear()\nf(cmd)\nimport subprocess; subprocess.run(cmd)',
    (f'cmd={_KATANA_LIST}\ndef f():\n    def inner():\n        cmd.clear()\n'
     '    inner()\nf()\nimport subprocess; subprocess.run(cmd)'),
    f'cmd={_KATANA_LIST}\ndef f():\n    cmd += ["x"]\nf()\nimport subprocess; subprocess.run(cmd)',
])
def test_python_c_invocations_mutations_inside_expansions_persist(code):
    # In-place mutation needs no ``global`` declaration: the caller's
    # binding must stay invalidated after the expansion restores locals.
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code", [
    f'cmd={_KATANA_LIST}\ndef f():\n    cmd.copy()\n    import subprocess\n    subprocess.run(cmd)\nf()',
    f'cmd={_KATANA_LIST}\nf = lambda: cmd.copy()\nf()\nimport subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}\ndef f(argv):\n    argv.copy()\n    import subprocess\n    subprocess.run(argv)\nf(cmd)',
])
def test_python_c_invocations_read_only_use_inside_expansions_preserves_binding(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_python_c_invocations_echo_default_resolves_to_echo_not_global():
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    code = (
        f'argv={_KATANA_LIST}\n'
        'def crawl(argv=["echo", "hi"]):\n'
        '    import subprocess\n'
        '    subprocess.run(argv)\n'
        'crawl()'
    )
    assert _python_c_invocations(code) == [("echo", "hi")]
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("echo", "hi"),)


@pytest.mark.parametrize("code", [
    f'args={_KATANA_LIST}\ndef f(*args):\n    import subprocess\n    subprocess.run(args)\nf(1, 2)',
    f'args={_KATANA_LIST}\ndef f(**args):\n    import subprocess\n    subprocess.run(args)\nf(x=1)',
    f'argv={_KATANA_LIST}\ndef f(*, argv):\n    import subprocess\n    subprocess.run(argv)\nf()',
    f'argv={_KATANA_LIST}\ndef f(argv):\n    import subprocess\n    subprocess.run(argv)\nf()',
    'def f(*args):\n    import subprocess\n    subprocess.run(args)\nf()',
])
def test_python_c_invocations_unbound_and_variadic_parameters_do_not_leak_global(code):
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code", [
    f'def f(argv={_KATANA_LIST}):\n    import subprocess\n    subprocess.run(argv)\nf()',
    f'def f(argv={_KATANA_LIST}, /):\n    import subprocess\n    subprocess.run(argv)\nf()',
    f'def f(*, argv={_KATANA_LIST}):\n    import subprocess\n    subprocess.run(argv)\nf()',
    (f'cmd={_KATANA_LIST}\ndef f(argv=cmd):\n    import subprocess\n    subprocess.run(argv)\n'
     f'cmd=["echo", "hi"]\nf()'),
    ('def f(*args):\n    import subprocess\n    subprocess.run(args)\n'
     'f("katana", "-u", "http://target.test/", "-o", "artifacts/katana_crawl.jsonl")'),
    f'f = lambda argv={_KATANA_LIST}: subprocess.run(argv)\nimport subprocess\nf()',
])
def test_python_c_invocations_parameter_defaults_and_varargs_resolve(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_python_c_invocations_varargs_use_string_variable_values():
    from modules.tools.shell_provenance import _python_c_invocations

    code = (
        'name = "katana"\n'
        'def f(*args):\n    import subprocess\n    subprocess.run(args)\n'
        'f(name, "-u", "http://target.test/")'
    )
    assert _python_c_invocations(code) == [("katana", "-u", "http://target.test/")]


@pytest.mark.parametrize("code", [
    (f'cmd="echo hi"\ndef f():\n    cmd={_KATANA_LIST}\n    if False:\n        global cmd\n'
     f'f()\nimport subprocess; subprocess.run(cmd)'),
    (f'cmd="echo hi"\ndef f():\n    cmd={_KATANA_LIST}\n    if 1 == 2:\n        global cmd\n'
     f'f()\nimport subprocess; subprocess.run(cmd)'),
    (f'cmd="echo hi"\ndef f():\n    cmd={_KATANA_LIST}\n    while False:\n        global cmd\n'
     f'f()\nimport subprocess; subprocess.run(cmd)'),
    (f'cmd="echo hi"\ndef f():\n    cmd={_KATANA_LIST}\n    def inner():\n        global cmd\n'
     f'f()\nimport subprocess; subprocess.run(cmd)'),
])
def test_python_c_invocations_dead_and_nested_globals_do_not_persist(code):
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code", [
    (f'cmd="echo hi"\ndef f():\n    if True:\n        global cmd\n        cmd={_KATANA_LIST}\n'
     f'f()\nimport subprocess; subprocess.run(cmd)'),
    (f'cmd="echo hi"\ndef f():\n    def inner():\n        global cmd\n        cmd={_KATANA_LIST}\n'
     '    inner()\nf()\nimport subprocess; subprocess.run(cmd)'),
])
def test_python_c_invocations_executed_globals_still_persist(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


@pytest.mark.parametrize("code", [
    f'import subprocess; *subprocess, = [None]; subprocess.run({_KATANA_LIST})',
    f'cmd={_KATANA_LIST}; *cmd, = ["echo"]; import subprocess; subprocess.run(cmd)',
    f'cmd={_KATANA_LIST}; first, *cmd = ["echo", "x"]; import subprocess; subprocess.run(cmd)',
])
def test_python_c_invocations_starred_unpacking_invalidates(code):
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code", [
    f'if 1 == 2:\n    import subprocess\n    subprocess.run({_KATANA_LIST})\nelse:\n    pass',
    f'if 2 < 1 < 3:\n    import subprocess\n    subprocess.run({_KATANA_LIST})\nelse:\n    pass',
    f'if "a" not in "abc":\n    import subprocess\n    subprocess.run({_KATANA_LIST})\nelse:\n    pass',
    f'while 1 == 2:\n    import subprocess\n    subprocess.run({_KATANA_LIST})\nelse:\n    pass',
    f'import subprocess\nsubprocess.run({_KATANA_LIST}) if 1 == 2 else None',
    f'if (1 == 2) or False:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_ignore_constant_compare_falsy_guards(code):
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code,expected", [
    ((f'if 1 == 1:\n    import subprocess\n    subprocess.run({_KATANA_LIST})\nelse:\n'
      f'    import subprocess\n    subprocess.run(["echo", "hi"])'), [_KATANA_ARGV]),
    (f'if 1 < 2 < 3:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if "a" in "abc":\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if -1 < 0:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if not (1 == 2):\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if None is None:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
])
def test_python_c_invocations_take_constant_compare_truthy_branches(code, expected):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == expected


@pytest.mark.parametrize("code", [
    f'if x == 1:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 1 < x < 3:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if "a" in target:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 1 < "x":\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_non_constant_compares_stay_over_approximate(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


# --- Parameter shadowing and BinOp folding (attempt 8) -----------------------

@pytest.mark.parametrize("code", [
    f'import subprocess\ndef f(subprocess):\n    subprocess.run({_KATANA_LIST})\nf()',
    f'import subprocess\ndef f(subprocess):\n    subprocess.run({_KATANA_LIST})\nf(None)',
    f'import subprocess\ndef f(subprocess):\n    subprocess.run({_KATANA_LIST})\nf(["x"])',
    f'import subprocess\ndef f(subprocess):\n    subprocess.run({_KATANA_LIST})\nf(subprocess=None)',
    f'from subprocess import run\ndef f(run):\n    run({_KATANA_LIST})\nf(["x"])',
    (f'def helper():\n    import subprocess\n    subprocess.run({_KATANA_LIST})\n'
     'def g(helper):\n    helper()\ng(["x"])'),
    ('import shlex, subprocess\ndef f(shlex):\n'
     '    subprocess.run(shlex.split("katana -u http://target.test/"))\nf(1)'),
    ('import shlex, subprocess\ndef f(*, shlex):\n'
     '    subprocess.run(shlex.split("katana -u http://target.test/"))\nf()'),
    f'import subprocess\ndef f(*subprocess):\n    subprocess.run({_KATANA_LIST})\nf("x")',
    f'import subprocess\ndef f(**subprocess):\n    subprocess.run({_KATANA_LIST})\nf(x=1)',
    f'import subprocess\nf = lambda subprocess: subprocess.run({_KATANA_LIST})\nf(None)',
    (f'import subprocess\ndef f(*, subprocess=None):\n    subprocess.run({_KATANA_LIST})\nf()'),
])
def test_python_c_invocations_parameters_shadow_imports_and_functions(code):
    # A parameter shadows the global import/function registration for the
    # whole expansion, bound or not, in every parameter position.
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


def test_python_c_invocations_shadowed_parameter_reimport_inside_expansion_resolves():
    from modules.tools.shell_provenance import _python_c_invocations

    code = (
        'import subprocess\n'
        'def f(subprocess):\n'
        '    import subprocess\n'
        f'    subprocess.run({_KATANA_LIST})\n'
        'f(None)'
    )
    assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_python_c_invocations_global_alias_restored_after_shadowed_expansion():
    from modules.tools.shell_provenance import _python_c_invocations

    code = (
        'import subprocess\n'
        'def f(subprocess):\n'
        f'    subprocess.run({_KATANA_LIST})\n'
        'f(None)\n'
        f'subprocess.run({_KATANA_LIST})'
    )
    assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_python_c_invocations_same_named_argument_still_resolves_caller_binding():
    from modules.tools.shell_provenance import _python_c_invocations

    code = (
        f'cmd={_KATANA_LIST}\n'
        'def f(cmd):\n'
        '    import subprocess\n'
        '    subprocess.run(cmd)\n'
        'f(cmd)'
    )
    assert _python_c_invocations(code) == [_KATANA_ARGV]


@pytest.mark.parametrize("code", [
    f'if 1+1 == 3:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 2*3 == 5:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if "a"+"b" == "c":\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'import subprocess\nsubprocess.run({_KATANA_LIST}) if 1+1 == 3 else None',
    f'import subprocess\nsubprocess.run({_KATANA_LIST}) if 2*3 == 5 else None',
    f'import subprocess\nsubprocess.run({_KATANA_LIST}) if "a"+"b" == "c" else None',
    f'if (1+2)*3 == 10:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 0*5:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_ignore_constant_binop_falsy_guards(code):
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code,expected", [
    (f'if 1+1 == 2:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if 2*3 == 6:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if "a"+"b" == "ab":\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'import subprocess\nsubprocess.run({_KATANA_LIST}) if 1+1 == 2 else None', [_KATANA_ARGV]),
    (f'import subprocess\nsubprocess.run({_KATANA_LIST}) if 2*3 == 6 else None', [_KATANA_ARGV]),
    (f'if (1+2)*3 == 9:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if 2**3 % 5 == 3:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if (1 << 3) & 8 == 8:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if 7 // 2 == 3 and 7 % 2 == 1:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
    (f'if 2*3:\n    import subprocess\n    subprocess.run({_KATANA_LIST})', [_KATANA_ARGV]),
])
def test_python_c_invocations_take_constant_binop_truthy_branches(code, expected):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == expected


@pytest.mark.parametrize("code", [
    f'if x+1 == 3:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 1/0 == 1:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if "a" - "b" == "":\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_non_constant_binops_stay_over_approximate(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


# --- Nested BinOp magnitude caps -------------------------------------------

@pytest.mark.parametrize("code", [
    f'if (((2**1024)**1024)**1024)**1024 == 0:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if ((2**1024)**1024)**1024 == 0:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if ((("a"*1024)*1024)*1024)*1024 == "a":\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if (("a"*1024)*1024)*1024 == "a":\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if ((1 << 1024) << 1024) == 0:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if (2**1024 * 2**1024) == 0:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_nested_binop_folds_stay_bounded_and_unknown(code):
    # Magnitude caps reject compounding before computing it, so the guard
    # stays unknown (over-approximate) instead of folding to a false
    # constant or building unbounded data. A computed fold would skip the
    # body and return []; completing quickly is part of the assertion.
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


@pytest.mark.parametrize("code", [
    f'if 2**10 == 1024:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if (2**60) ** 2 == 2**120:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if (1 << 10) == 1024:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if "a"*3 == "aaa":\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 100 * 100 == 10000:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 10 - 4 == 6:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 7 / 2 == 3.5:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if 2**1023:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_within_cap_binop_folds_still_resolve(code):
    # Within-cap folds keep resolving (including a base over 53 bits and
    # a 1024-bit power), so the magnitude cap only rejects over-cap folds.
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_python_c_invocations_bitwise_and_shift_folds_still_resolve():
    from modules.tools.shell_provenance import _python_c_invocations

    for guard in ("(8 ^ 1) == 9", "(8 | 1) == 9", "(8 >> 1) == 4"):
        code = f"if {guard}:\n    import subprocess\n    subprocess.run({_KATANA_LIST})"
        assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_python_c_invocations_oversized_literal_operand_stays_unknown():
    # A 4000-digit literal exceeds the bit-length cap before any fold,
    # so the guard stays unknown instead of folding to a false constant.
    from modules.tools.shell_provenance import _python_c_invocations

    code = f"if {'9' * 4000} + 1 == 0:\n    import subprocess\n    subprocess.run({_KATANA_LIST})"
    assert _python_c_invocations(code) == [_KATANA_ARGV]


@pytest.mark.parametrize("code", [
    f"if -x:\n    import subprocess\n    subprocess.run({_KATANA_LIST})",
    f"if ~1.5:\n    import subprocess\n    subprocess.run({_KATANA_LIST})",
])
def test_python_c_invocations_non_foldable_unary_guards_stay_over_approximate(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


@pytest.mark.parametrize("code", [
    f'if -(0*5):\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if +(0*5):\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_ignore_unary_wrapped_constant_falsy_guards(code):
    # ``-``/``+`` over a foldable BinOp resolve through ``_constant_value``,
    # so a constant-zero guard skips its body like bare ``0*5`` does.
    from modules.tools.shell_provenance import _python_c_invocations, expanded_shell_commands

    assert _python_c_invocations(code) == []
    assert expanded_shell_commands(f"python3 -c '{code}'") == (("python3", "-c", code),)


@pytest.mark.parametrize("code", [
    f'if ~(0*5):\n    pass\nelse:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if +(2*3):\n    pass\nelse:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if -(-1):\n    pass\nelse:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_unary_wrapped_truthy_guards_skip_else(code):
    # ``~0`` is ``-1`` (truthy), so the else branch is dead; an unknown
    # guard would visit both branches and credit the subprocess call.
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == []


@pytest.mark.parametrize("code", [
    f'if ~(0*5):\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if -1:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if -(0*5) == 0:\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
    f'if +(2*3):\n    import subprocess\n    subprocess.run({_KATANA_LIST})',
])
def test_python_c_invocations_take_unary_wrapped_constant_truthy_branches(code):
    from modules.tools.shell_provenance import _python_c_invocations

    assert _python_c_invocations(code) == [_KATANA_ARGV]


def test_provenance_expands_nested_executors_into_executables():
    from modules.tools.shell_provenance import shell_execution_provenance

    assert "katana" in shell_execution_provenance(
        'bash -c \'timeout 240 katana -u http://target.test/ -o artifacts/a.jsonl\'').executables
    assert "katana" in shell_execution_provenance(
        'time katana -u http://target.test/ -o artifacts/a.jsonl').executables
    assert "katana" in shell_execution_provenance(
        'python3 -c \'import subprocess; subprocess.run(["katana", "-u", "http://target.test/"])\'').executables
    assert "katana" not in shell_execution_provenance(
        'python3 -c \'print("katana -u http://target.test/")\'').executables


@pytest.mark.parametrize("command, expected", [
    ("katana -u https://site.test -o out.jsonl", True),
    ("timeout 120 katana -u https://site.test", True),
    ("cd /tmp && katana -u https://site.test", True),
    ("katana -u https://site.test | tail -20", False),
    ("katana -u https://site.test; echo done", False),
    ("katana -u https://site.test || true", False),
    ("echo $(katana -u https://site.test)", False),
    ("cd relative && katana -u https://site.test", False),
    ("", False),
])
def test_attributable_process_status(command, expected):
    from modules.tools.shell_provenance import attributable_process_status

    assert attributable_process_status(command) is expected
