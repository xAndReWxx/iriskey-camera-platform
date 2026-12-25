"""Unit tests for the sprint gate checks (P0-T5). Evidence type: synthetic."""

from __future__ import annotations

import importlib.util
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

GATE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "sprint_gate.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sprint_gate", GATE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sprint_gate"] = module
    spec.loader.exec_module(module)
    return module


gate = _load()
ROOT = Path(__file__).resolve().parents[2]


# --- S4: biometric / recorded files tracked by git ---------------------------


@pytest.mark.parametrize(
    "path",
    [
        "data/x.npy",
        "data/subject01/readme.txt",
        "recordings/run1.h264",
        "src/iriskey/eye.png",
        "tests/fixtures/frame.pgm",
        "notes/capture.JPG",
        "out/raw.yuv",
    ],
)
def test_forbidden_tracked_paths_are_flagged(path: str) -> None:
    assert gate.forbidden_tracked([path]) == [path]


@pytest.mark.parametrize(
    "path",
    ["src/iriskey/envcheck.py", "docs/figures/architecture.png", "requirements.lock", "README.md"],
)
def test_ordinary_tracked_paths_are_allowed(path: str) -> None:
    assert gate.forbidden_tracked([path]) == []


# --- S8: unsafe calls ---------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "import pickle\n",
        "from marshal import loads\n",
        "eval(x)\n",
        "exec(code)\n",
        "import subprocess\nsubprocess.run(cmd, shell=True)\n",
        "import yaml\nyaml.load(text)\n",
        "import yaml\nyaml.unsafe_load(text)\n",
    ],
)
def test_unsafe_code_is_flagged(source: str) -> None:
    assert gate.unsafe_calls(source, "x.py")


@pytest.mark.parametrize(
    "source",
    [
        "import yaml\nyaml.safe_load(text)\n",
        "import subprocess\nsubprocess.run(['ls'], shell=False)\n",
        "text = 'eval(x) and import pickle'\n",
        "model.eval()\n",
        "import json\njson.loads(s)\n",
    ],
)
def test_safe_code_is_not_flagged(source: str) -> None:
    assert gate.unsafe_calls(source, "x.py") == []


# --- S6: listening ports -------------------------------------------------------

SS_OUTPUT = """\
LISTEN 0      128    0.0.0.0:22  0.0.0.0:*
LISTEN 0      4096   0.0.0.0:111 0.0.0.0:*
LISTEN 0      128       [::]:22     [::]:*
LISTEN 0      4096      [::]:111    [::]:*
LISTEN 0      10     127.0.0.1:631 0.0.0.0:*
"""


ANY_V4 = "0.0.0.0"  # noqa: S104 - parsed test data, nothing binds to it


def test_listening_ports_are_parsed() -> None:
    assert gate.parse_listening(SS_OUTPUT) == {
        (ANY_V4, 22),
        (ANY_V4, 111),
        ("::", 22),
        ("::", 111),
        ("127.0.0.1", 631),
    }


def test_unexpected_ports_exclude_allowed_and_loopback() -> None:
    assert gate.unexpected_ports(gate.parse_listening(SS_OUTPUT), allowed={22}) == [
        "0.0.0.0:111",
        "[::]:111",
    ]


# --- S5: permissions ----------------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_bad_permissions_are_flagged(tmp_path: Path) -> None:
    good_dir = tmp_path / "keys"
    good_dir.mkdir(mode=0o700)
    good = good_dir / "k.bin"
    good.write_bytes(b"x")
    good.chmod(0o600)
    loose = good_dir / "loose.bin"
    loose.write_bytes(b"x")
    loose.chmod(0o644)
    tmp_path.chmod(0o700)
    assert gate.bad_permissions(tmp_path) == [f"{loose} mode 644 (want 600)"]


# --- S3: secrets ----------------------------------------------------------------


def _fake_aws_key() -> str:
    # Built at runtime so this source file itself holds no secret-looking literal.
    return "AKIA" + "Z7Q2" * 4


def test_secret_in_file_is_found(tmp_path: Path) -> None:
    leaky = tmp_path / "settings.py"
    leaky.write_text(f'AWS_KEY = "{_fake_aws_key()}"\n', encoding="utf-8")
    assert gate.find_secrets([leaky])


def test_secret_next_to_non_ascii_text_is_found(tmp_path: Path) -> None:
    # Regression for ISSUE-012: emoji (outside cp1252) made the file silently skipped.
    leaky = tmp_path / "plan.md"
    leaky.write_text(f'HW key \U0001f4bb\n\nKEY = "{_fake_aws_key()}"\n', encoding="utf-8")
    found = gate.find_secrets([leaky], base=tmp_path)
    assert found == ["plan.md:3 AWS Access Key"]


def test_secret_in_invalid_utf8_file_is_found(tmp_path: Path) -> None:
    leaky = tmp_path / "blob.txt"
    leaky.write_bytes(b"\x93\xff junk\nKEY = '" + _fake_aws_key().encode() + b"'\n")
    assert gate.find_secrets([leaky], base=tmp_path) == ["blob.txt:2 AWS Access Key"]


def test_clean_file_has_no_secrets(tmp_path: Path) -> None:
    clean = tmp_path / "clean.py"
    clean.write_text('"""Nothing here."""\n\nVALUE = 1\n', encoding="utf-8")
    assert gate.find_secrets([clean]) == []


# --- Sprint 0 extras ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("stderr", "methods"),
    [
        ("someone@localhost: Permission denied (publickey,password).", ["publickey", "password"]),
        ("someone@localhost: Permission denied (publickey).", ["publickey"]),
        ("ssh: connect to host localhost port 22: Connection refused", []),
    ],
)
def test_ssh_methods_are_parsed_without_user_or_host(stderr: str, methods: list[str]) -> None:
    assert gate.ssh_auth_methods(stderr) == methods


# --- Result handling ---------------------------------------------------------------


def test_overall_fails_if_any_check_fails() -> None:
    results = [gate.Result("S1", "PASS", ""), gate.Result("S5", "N/A", "no HDD")]
    assert gate.overall(results) == "PASS"
    results.append(gate.Result("S3", "FAIL", "secret"))
    assert gate.overall(results) == "FAIL"


def test_markdown_table_lists_every_check() -> None:
    table = gate.to_markdown([gate.Result("S1", "PASS", "ruff clean")])
    assert "| S1 | PASS | ruff clean |" in table


def test_data_dir_comes_from_pyproject_and_expands_home() -> None:
    # D15: no HDD; data lives in ~/iriskey-data on the SD card.
    root = GATE_PATH.parents[1]
    assert gate.configured_data_dir(root) == Path.home() / "iriskey-data"


def test_missing_data_dir_is_not_applicable_off_the_pi(tmp_path: Path) -> None:
    result = gate.check_s5(tmp_path / "absent", on_pi=False)
    assert result.status == "N/A"
    assert "HDD" not in result.detail


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_missing_data_dir_fails_on_the_pi(tmp_path: Path) -> None:
    # ISSUE-013: a missing or misnamed data dir must not pass the gate on the Pi.
    assert gate.check_s5(tmp_path / "absent", on_pi=True).status == "FAIL"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_loose_dir_and_dir_symlink_are_flagged(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    loose.chmod(0o755)
    (tmp_path / "link").symlink_to(loose, target_is_directory=True)
    bad = gate.bad_permissions(tmp_path)
    assert f"{loose} mode 755 (want 700)" in bad
    assert f"{tmp_path / 'link'} is a symlink" in bad


@pytest.mark.skipif(
    os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX permissions as non-root",
)
def test_unreadable_subdir_is_reported_not_skipped(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o700)
    (locked / "inner").mkdir()
    locked.chmod(0o000)
    try:
        bad = gate.bad_permissions(tmp_path)
    finally:
        locked.chmod(0o700)
    assert any("cannot read" in entry for entry in bad), bad


# --- S6 fail-closed (ISSUE-013) ----------------------------------------------------


def test_s6_fails_when_ss_fails() -> None:
    assert gate.evaluate_ports(1, "", {22}).status == "FAIL"


def test_s6_fails_when_nothing_listens() -> None:
    # SSH must be listening; an empty list means the probe is broken.
    assert gate.evaluate_ports(0, "", {22}).status == "FAIL"


def test_s6_passes_with_only_allowed_ports() -> None:
    clean = "\n".join(line for line in SS_OUTPUT.splitlines() if ":111" not in line)
    assert gate.evaluate_ports(0, clean, {22}).status == "PASS"


def test_s6_fails_on_unexpected_port() -> None:
    assert gate.evaluate_ports(0, SS_OUTPUT, {22}).status == "FAIL"


def test_markdown_redacts_home_in_every_detail() -> None:
    # ISSUE-013: any check's error text may contain a home path.
    home = str(Path.home())
    table = gate.to_markdown([gate.Result("Tests", "FAIL", f"error in {home}{os.sep}x.py")])
    assert home not in table
    assert "~" in table


def test_home_paths_are_redacted_in_details() -> None:
    # Public repo: gate reports must not reveal the username through home paths.
    assert gate.redact_home(str(Path.home() / "iriskey-data")) == "~" + os.sep + "iriskey-data"
    assert gate.redact_home("/srv/data") == "/srv/data"


# --- Sprint 1 extras and S9 -------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.kill(1, 15)",
        "import os\nos.killpg(1, 9)",
        "proc.send_signal(15)",
        "proc.terminate()",
        "proc.kill()",
        "import subprocess\nsubprocess.run(['pkill', 'rpicam'])",
        "import subprocess\nsubprocess.run(('kill', '-TERM', '12'))",
    ],
)
def test_process_kills_are_flagged(source: str) -> None:
    assert gate.process_kills(source, "x.py")


@pytest.mark.parametrize(
    "source",
    [
        "import signal\nsignal.signal(signal.SIGTERM, h)",
        "signal.raise_signal(15)",
        "subprocess.run(['rpicam-hello', '--list-cameras'])",
        "raise KeyboardInterrupt",
    ],
)
def test_own_signal_handling_is_not_a_kill(source: str) -> None:
    assert gate.process_kills(source, "x.py") == []


@pytest.mark.parametrize(
    ("source", "hits"),
    [
        ("print(frame)", 1),
        ("import logging\nlogging.info('x')", 1),
        ("log.warning('x'); _log.error('y')", 2),
        ("x = frame.info\nsource.stop()", 0),
    ],
)
def test_log_calls_are_found(source: str, hits: int) -> None:
    assert len(gate.log_calls(source, "x.py")) == hits


def test_repo_runtime_code_kills_nothing_and_logs_nothing() -> None:
    root = Path(__file__).resolve().parents[2]
    assert gate.extra_no_process_kills(root).status == "PASS"
    assert gate.check_s9(root).status == "PASS"


def test_sprint2_extras_name_existing_tests() -> None:
    """Every node the Sprint 2 extras run must exist (a renamed test would pass silently
    as 'no tests ran' otherwise: pytest exits 4/5, which is a FAIL, but check early)."""
    root = Path(__file__).resolve().parents[2]
    for _what, nodes in gate.SPRINT2_EXTRAS.values():
        for node in nodes:
            path, name = node.split("::")
            assert f"def {name}(" in (root / path).read_text(encoding="utf-8"), node


def test_stdout_writes_are_found() -> None:
    src = "import sys\nsys.stdout.write('x')\nsys.stderr.write('y')\nf.write('z')\n"
    assert len(gate.log_calls(src, "x.py")) == 2


def test_preview_listeners_are_read_from_ss() -> None:
    out = (
        "LISTEN 0 4 127.0.0.1:8090 0.0.0.0:*\n"
        "LISTEN 0 128 0.0.0.0:22 0.0.0.0:*\n"
        "LISTEN 0 4 [::]:8090 [::]:*\n"
    )
    assert gate.preview_listeners(out, 8090) == ["127.0.0.1", "::"]
    assert gate.preview_listeners(out, 9999) == []


def test_reviewed_false_positives_are_allowed_by_hash(tmp_path: Path) -> None:
    """Sprint 8: a file name after the word 'secret' in a committed report was flagged
    in the tree and, for ever, in the history; reviewed hashes are skipped."""
    f = tmp_path / "r.md"
    f.write_text("| x | done (`core/secret_file.py`, `core/layout.py`; A17) |\n", "utf-8")
    found = gate.find_secrets([f], base=tmp_path)
    assert found, "the false positive must still be found without the allow-list"
    allowed = frozenset({"355ee70a06bcbeb917e4b3f466fa1bf67cefbde5"})
    assert gate.find_secrets([f], base=tmp_path, allowed=allowed) == []
    planted = tmp_path / "p.py"
    fake = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY"  # AWS docs example, split
    planted.write_text(f'aws_secret_access_key = "{fake}"\n')
    assert gate.find_secrets([planted], base=tmp_path, allowed=allowed)  # others still found


def test_an_extra_whose_tests_are_all_skipped_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sprint 9 review: skipped tests (cv2 missing) gave PASS for a gate extra."""

    class Out:
        def __init__(self, text: str) -> None:
            self.stdout, self.stderr, self.returncode = text, "", 0

    monkeypatch.setattr(gate, "_run", lambda *a, **k: Out("3 skipped in 0.1s\n"))
    assert gate.extra_tests(Path("."), "X", "what", ["t"]).status == "FAIL"
    # ISSUE-073: this said PASS; a skipped test proves nothing, so it is only PARTIAL.
    monkeypatch.setattr(gate, "_run", lambda *a, **k: Out("2 passed, 1 skipped in 0.1s\n"))
    assert gate.extra_tests(Path("."), "X", "what", ["t"]).status == "PARTIAL"
    monkeypatch.setattr(gate, "_run", lambda *a, **k: Out("2 passed in 0.1s\n"))
    assert gate.extra_tests(Path("."), "X", "what", ["t"]).status == "PASS"


# --- ISSUE-073: holes in the gate found by the full audit --------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "docs/tpl-1.iktpl", "burst/frames.y", "burst/frames.jsonl", "clip.ts", "tests/data.key",
        "x/preview.token", "a.pem", "docs/still.pgm",
    ],
)  # fmt: skip
def test_our_own_recording_template_and_key_files_are_forbidden(path: str) -> None:
    assert gate.forbidden_tracked([path]) == [path]


@pytest.mark.parametrize(
    "source",
    [
        "from yaml import load\nload(x)\n",
        "from yaml import unsafe_load as u\n",
        "import os\nos.system('ls')\n",
        "import os\nos.popen('ls')\n",
        "import numpy as np\nnp.load(p, allow_pickle=True)\n",
    ],
)
def test_more_unsafe_calls_are_flagged(source: str) -> None:
    assert gate.unsafe_calls(source, "x.py")


@pytest.mark.parametrize(
    "source",
    [
        "LOG.info(x)",
        "self._logger.warning(x)",
        "logging.getLogger(__name__).error(x)",
        "sys.stdout.buffer.write(x)",
    ],
)
def test_more_log_calls_are_found(source: str) -> None:
    assert len(gate.log_calls(source, "x.py")) == 1


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX named pipes")
def test_the_key_search_does_not_wait_for_a_named_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """lgpio leaves ``.lgd-nfy0`` (a named pipe) behind: opening it blocks for ever."""
    monkeypatch.setattr(gate, "_is_raspberry_pi", lambda: True)
    os.mkfifo(tmp_path / ".lgd-nfy0")
    assert gate.extra_stray_keys(tmp_path).status == "PASS"


def test_only_regular_files_are_searched_for_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, "_is_raspberry_pi", lambda: True)
    (tmp_path / "id_old").write_text("-----BEGIN OPENSSH " + "PRIVATE KEY-----\n", "utf-8")
    assert gate.extra_stray_keys(tmp_path).status == "FAIL"
    monkeypatch.setattr(gate.stat, "S_ISREG", lambda mode: False)
    assert gate.extra_stray_keys(tmp_path).status == "PASS"  # never opened


@pytest.mark.parametrize("space", ["", " ", "  "])
@pytest.mark.parametrize(
    "words",
    ["allowlist secret", "whitelist secret", "allowlist nextline secret", "Whitelist-secret"],
)
def test_every_spelling_of_the_silencing_comment_is_found(space: str, words: str) -> None:
    assert gate.SECRET_PRAGMA.search("x = 1  # pragma" + ":" + space + words)
    assert not gate.SECRET_PRAGMA.search("# pragma: no cover")


SWAPS = "Filename\tType\tSize\tUsed\tPriority\n"


@pytest.mark.parametrize(
    ("swaps", "backing", "problem"),
    [
        (SWAPS, {}, ""),
        (SWAPS + "/dev/zram0 partition 2097148 0 100\n", {"zram0": "none"}, ""),
        (SWAPS + "/dev/zram0 partition 2097148 0 100\n", {"zram0": "/dev/loop0"}, "zram0"),
        (SWAPS + "/var/swap file 102396 0 -2\n", {}, "/var/swap"),
    ],
)
def test_swap_that_can_reach_the_card_is_found(swaps: str, backing: dict, problem: str) -> None:
    found = gate.swap_problems(swaps, backing)
    assert bool(found) == bool(problem) and problem in " ".join(found)


def test_machine_names_are_found_and_not_repeated() -> None:
    home = "/" + "home/"  # built at run time: this file is checked too
    text = f"ok\nssh someuser@box-7.local\npath {home}someuser/x\nC:" + "\\Users\\other\\y\n"
    hits = gate.machine_names(text, "a.md", {"someuser", "box-7"})
    assert hits == ["a.md:2", "a.md:3", "a.md:4"]
    assert gate.machine_names(f"{home}<user>/x, ~/data, someuserx", "a.md", {"someuser"}) == []


def test_the_final_gate_repeats_the_extras_of_every_sprint(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []

    def fake(root: Path, check: str, what: str, nodes: list[str]) -> object:
        ran.append(check)
        return gate.Result(check, "PASS", what)

    monkeypatch.setattr(gate, "extra_tests", fake)
    results = gate.sprint_extras(ROOT, 13)
    names = {r.check for r in results}
    for sprint in range(13):
        assert {r.check for r in gate.sprint_extras(ROOT, sprint)} <= names, sprint
    assert {"X5-modules", "X7-encrypted", "X7-network", "X9-print-screen", "X12-abuse-hw"} <= names


def test_every_extra_names_existing_tests() -> None:
    import ast

    for extras in gate.EXTRAS.values():
        for check, (_what, nodes) in extras.items():
            for node in nodes:
                path, _, name = node.partition("::")
                tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
                functions = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
                assert not name or name in functions, f"{check}: {node}"


def test_a_check_that_takes_too_long_fails_and_does_not_stop_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = gate._run([sys.executable, "-c", "import time; time.sleep(20)"], tmp_path, timeout=1)
    assert out.returncode != 0 and "did not finish within 1 s" in out.stderr
    monkeypatch.setattr(gate, "_run", lambda *a, **k: out)
    result = gate.extra_tests(tmp_path, "X", "what", ["t"])
    assert result.status == "FAIL" and "did not finish" in result.detail


def test_tests_in_several_processes_count_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    for i in range(5):
        (tmp_path / "tests" / "unit" / f"test_{i}.py").write_text("x" * i, encoding="utf-8")
    seen: list[str] = []

    def fake(cmd: list[str], root: Path, timeout: int) -> object:
        files = [c for c in cmd if c.endswith(".py")]
        seen.extend(Path(f).name for f in files)
        bad = any("test_3" in f for f in files) and broken
        text = "1 failed, 2 passed in 1s" if bad else f"{len(files)} passed, 1 skipped in 1s"
        return gate.subprocess.CompletedProcess(cmd, int(bad), text, "")

    monkeypatch.setattr(gate, "_run", fake)
    broken = False
    good = gate.check_tests(tmp_path, jobs=2)
    assert good.status == "PASS" and "5 passed" in good.detail and "2 skipped" in good.detail
    assert sorted(seen) == [f"test_{i}.py" for i in range(5)]
    broken = True
    assert gate.check_tests(tmp_path, jobs=2).status == "FAIL"
    monkeypatch.setattr(
        gate, "_run", lambda c, r, t: gate.subprocess.CompletedProcess(c, 1, "", "killed")
    )
    assert gate.check_tests(tmp_path, jobs=2).status == "FAIL"


@pytest.mark.parametrize("jobs", [1, 2])
def test_the_gate_names_the_tests_that_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: int
) -> None:
    """ISSUE-088: "2 failed" alone does not say where to look."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("")
    out = (
        "FAILED tests/unit/test_a.py::test_x[line3-foreign] - assert 'secret' == 1\n"
        "ERROR tests\\unit\\test_b.py - OSError\n1 failed, 1 error in 3s\n"
    )
    monkeypatch.setattr(
        gate, "_run", lambda c, r, t: gate.subprocess.CompletedProcess(c, 1, out, "")
    )
    result = gate.check_tests(tmp_path, jobs=jobs)
    assert result.status == "FAIL"
    assert result.detail.endswith(": test_a.py::test_x[line3-foreign], test_b.py")


def test_values_of_a_test_never_hide_its_name() -> None:
    text = (
        "FAILED tests/unit/test_sinks.py::test_names[../x] - assert 1\n"
        "FAILED tests/unit/test_p.py::Group::test_y[/etc/passwd]\n"
        "FAILED tests\\unit\\test_q.py::test_z[a b-2] - OSError\n"
        "ERROR tests/unit/test_r.py::test_k[line3-foreign] - x[1]\n"
    )
    assert gate.failed_tests(text) == (
        ": test_sinks.py::test_names[...], test_p.py::Group::test_y[...], "
        "test_q.py::test_z[...], test_r.py::test_k[line3-foreign]"
    )


def test_the_pi_never_runs_tests_at_the_same_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs: list[int] = []
    removed: list[bool] = []
    for name in [n for n in vars(gate) if n.startswith("check_")]:
        monkeypatch.setattr(gate, name, lambda *a, **k: gate.Result("x", "PASS", ""))
    monkeypatch.setattr(gate, "check_tests", lambda _root, n: jobs.append(n))
    for on_pi in (True, False):
        monkeypatch.setattr(gate, "_is_raspberry_pi", lambda on_pi=on_pi: on_pi)
        monkeypatch.setattr(gate, "remove_drawn_eyes", lambda on_pi=on_pi: removed.append(on_pi))
        gate.run_gate(tmp_path, None, False, tmp_path, 6)
    assert jobs == [1, 6]
    assert removed == [True]  # the laptop keeps them for the next run


def test_only_the_drawings_are_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate.tempfile, "gettempdir", lambda: str(tmp_path))
    gate.remove_drawn_eyes()  # nothing there: no error
    for name in ("iriskey-drawn-eyes", "somebody-else"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.bin").write_bytes(b"x")
    gate.remove_drawn_eyes()
    assert [p.name for p in tmp_path.iterdir()] == ["somebody-else"]


def test_a_good_run_leaves_no_test_files_behind(tmp_path: Path) -> None:
    """ISSUE-089: pytest kept the files of its last three runs, which filled the memory of
    the Pi. Uses the settings of this repo."""
    test = tmp_path / "test_x.py"
    test.write_text(
        "def test_x(tmp_path, tmp_path_factory):\n"
        "    for folder in (tmp_path, tmp_path_factory.mktemp('big')):\n"
        "        (folder / 'big.bin').write_bytes(b'x')\n",
        encoding="utf-8",
    )
    temp = tmp_path / "temp"
    temp.mkdir()
    out = gate.subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
        + ["-c", str(ROOT / "pyproject.toml"), "--rootdir", str(tmp_path), str(test)],
        env={**os.environ, "PYTEST_DEBUG_TEMPROOT": str(temp)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert not list(temp.rglob("big.bin"))


@pytest.mark.parametrize("name", ["SIGINT", "SIGHUP"])
def test_the_tests_hear_signals_also_in_a_background_job(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """ISSUE-103: background jobs ignore SIGINT and nohup ignores SIGHUP; children inherit it."""
    if not hasattr(signal, name):
        pytest.skip(f"no {name} here")
    number, seen = getattr(signal, name), []

    def run_gate(*_args: object) -> list[object]:
        child = f"import signal; print(signal.getsignal(signal.{name}) is signal.SIG_IGN)"
        out = subprocess.run(  # noqa: S603 - this interpreter, a fixed text
            [sys.executable, "-c", child], capture_output=True, text=True, check=True
        )
        seen.append(out.stdout.strip() == "True")
        if name == "SIGHUP":
            signal.raise_signal(number)  # the gate itself goes on
        return [gate.Result("Tests", "PASS", "")]

    monkeypatch.setattr(gate, "run_gate", run_gate)
    before = signal.signal(number, signal.SIG_IGN)
    try:
        assert gate.main(["--skip-tests"]) == 0
    finally:
        signal.signal(number, before)
    assert seen == [False]


@pytest.mark.parametrize("jobs", [1, 2])
def test_every_failed_test_is_named(tmp_path: Path, jobs: int) -> None:
    """ISSUE-103: the list was cut after 400 letters, and one failure stayed unknown."""
    (tmp_path / "tests").mkdir()
    names = [f"test_with_quite_a_long_name_so_that_the_list_gets_long_{i:02}" for i in range(12)]
    for part in range(2):
        text = "".join(f"def {n}():\n    assert False\n\n\n" for n in names[part::2])
        (tmp_path / "tests" / f"test_part{part}.py").write_text(text, encoding="utf-8")
    result = gate.check_tests(tmp_path, jobs=jobs)
    assert result.status == "FAIL"
    assert all(name in result.detail for name in names)
    kept = tmp_path / "data" / gate.FAILED_OUTPUT  # the reasons: only here, never in the report
    assert kept.read_text(encoding="utf-8").count("assert False") >= 12
    assert "assert False" not in result.detail
    if os.name == "posix":
        assert kept.stat().st_mode & 0o777 == 0o600
