"""IrisKey sprint gate: baseline security test S1-S9, sprint extras, full test suite.

Usage (from the repo root, inside the dev venv; or via scripts/sprint_gate.sh):
    python scripts/sprint_gate.py [--sprint N] [--markdown FILE] [--skip-tests]

Exit code 0 when no check FAILs, 1 otherwise. Checks that do not apply on this
machine or at this stage report N/A with the reason; INFO lines are recorded only.
See docs/PLAN.md ("Baseline security test").
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = "~/iriskey-data"  # D15: SD card, no HDD

FORBIDDEN_DIRS = ("data/", "recordings/")
FORBIDDEN_EXT = {
    ".npy", ".npz", ".h264", ".mp4", ".mkv", ".dng", ".raw", ".yuv",
    ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".pgm",
}  # fmt: skip
DOC_IMAGE_EXT = {".png", ".jpg"}  # diagrams under docs/ are allowed

UNSAFE_MODULES = {"pickle", "cPickle", "marshal", "shelve", "dill"}
UNSAFE_BUILTINS = {"eval", "exec"}
UNSAFE_YAML = {"load", "load_all", "unsafe_load", "unsafe_load_all", "full_load", "full_load_all"}
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
KILL_FUNCS = {("os", "kill"), ("os", "killpg"), ("signal", "pthread_kill")}
KILL_METHODS = {"send_signal", "terminate", "kill"}
KILL_PROGRAMS = {"kill", "pkill", "killall"}
LOG_NAMES = {"logging", "log", "logger", "_log", "_logger"}
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
LOG_EXEMPT = {
    "src/iriskey/envcheck.py",  # CLI environment report, no camera data
    "src/iriskey/cli.py",  # CLI: info JSON and usage errors only; events go via EventWriter
}
SKIP_DIRS = {".venv", "venv", ".cache", ".git", "node_modules", "__pycache__"}


@dataclass(frozen=True)
class Result:
    check: str
    status: str  # PASS | FAIL | N/A | INFO
    detail: str


# --- helpers -----------------------------------------------------------------


def _tool(name: str) -> str | None:
    """Find a tool next to the running interpreter (venv) first, then on PATH."""
    bindir = Path(sys.executable).parent
    for candidate in (bindir / name, bindir / f"{name}.exe"):
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


def _run(args: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    # Executables are resolved by _tool/shutil.which; arguments are fixed by this script.
    return subprocess.run(  # noqa: S603
        args, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
    )


def _git_files(root: Path, *extra: str) -> list[str]:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git not found")
    out = _run([git, "ls-files", *extra], root)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return [line for line in out.stdout.splitlines() if line]


def _is_raspberry_pi() -> bool:
    try:
        model = Path("/proc/device-tree/model").read_text(encoding="utf-8")
    except OSError:
        return False
    return model.startswith("Raspberry Pi")


def redact_home(text: str) -> str:
    """Replace the home directory with ~ (reports go into a public repo)."""
    home = str(Path.home())
    if not home:
        return text
    flags = re.IGNORECASE if os.name == "nt" else 0
    return re.sub(re.escape(home), "~", text, flags=flags)


def _short(text: str, limit: int = 400) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


# --- pure checks (unit tested) ---------------------------------------------------


def forbidden_tracked(paths: Iterable[str]) -> list[str]:
    """Return tracked paths that may hold biometric or recorded data."""
    bad = []
    for path in paths:
        norm = path.replace("\\", "/")
        ext = Path(norm).suffix.lower()
        if norm.startswith(FORBIDDEN_DIRS):
            bad.append(path)
        elif ext in FORBIDDEN_EXT and not (norm.startswith("docs/") and ext in DOC_IMAGE_EXT):
            bad.append(path)
    return bad


def unsafe_calls(source: str, filename: str) -> list[str]:
    """Return pickle/marshal imports, eval/exec, shell=True and unsafe yaml loads."""
    found = []
    for node in ast.walk(ast.parse(source, filename)):
        where = f"{filename}:{getattr(node, 'lineno', '?')}"
        if isinstance(node, ast.Import):
            found += [
                f"{where} import {a.name}"
                for a in node.names
                if a.name.split(".")[0] in UNSAFE_MODULES
            ]
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in UNSAFE_MODULES:
                found.append(f"{where} from {node.module} import")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in UNSAFE_BUILTINS:
                found.append(f"{where} {func.id}()")
            if (
                isinstance(func, ast.Attribute)
                and func.attr in UNSAFE_YAML
                and isinstance(func.value, ast.Name)
                and func.value.id == "yaml"
            ):
                found.append(f"{where} yaml.{func.attr}()")
            for kw in node.keywords:
                if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value:
                    found.append(f"{where} shell=True")
    return found


def process_kills(source: str, filename: str) -> list[str]:
    """Calls that could stop another process: os.kill, .send_signal/.terminate/.kill,
    or running kill/pkill/killall (Sprint 1 extra: ownership only reports others)."""
    found = []
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.Call):
            continue
        where = f"{filename}:{node.lineno}"
        func = node.func
        if isinstance(func, ast.Attribute):
            base = func.value.id if isinstance(func.value, ast.Name) else None
            if (base, func.attr) in KILL_FUNCS:
                found.append(f"{where} {base}.{func.attr}()")
            elif func.attr in KILL_METHODS:
                found.append(f"{where} .{func.attr}()")
        for arg in node.args:
            items = arg.elts if isinstance(arg, ast.List | ast.Tuple) else [arg]
            first = items[0] if items else None
            if isinstance(first, ast.Constant) and str(first.value) in KILL_PROGRAMS:
                found.append(f"{where} runs {first.value}")
    return found


def log_calls(source: str, filename: str) -> list[str]:
    """print() and logging calls (S9: each one must be reviewed for biometric data)."""
    found = []
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "print":
            found.append(f"{filename}:{node.lineno} print()")
        elif (
            isinstance(func, ast.Attribute)
            and func.attr in LOG_METHODS
            and isinstance(func.value, ast.Name)
            and func.value.id in LOG_NAMES
        ):
            found.append(f"{filename}:{node.lineno} {func.value.id}.{func.attr}()")
        elif (
            isinstance(func, ast.Attribute)
            and func.attr == "write"
            and isinstance(func.value, ast.Attribute)
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id == "sys"
            and func.value.attr in {"stdout", "stderr"}
        ):
            found.append(f"{filename}:{node.lineno} sys.{func.value.attr}.write()")
    return found


def _runtime_sources(root: Path) -> list[tuple[str, str]]:
    files = [f for f in _git_files(root, "-co", "--exclude-standard") if f.endswith(".py")]
    return [
        (rel, (root / rel).read_text(encoding="utf-8"))
        for rel in files
        if rel.startswith("src/") and (root / rel).is_file()
    ]


def parse_listening(ss_output: str) -> set[tuple[str, int]]:
    """Parse `ss -tlnH` output into (address, port) pairs."""
    pairs = set()
    for line in ss_output.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        host, _, port = fields[3].rpartition(":")
        host = host.strip("[]").split("%")[0]
        if port.isdigit():
            pairs.add((host, int(port)))
    return pairs


def unexpected_ports(listening: set[tuple[str, int]], allowed: set[int]) -> list[str]:
    """Return non-loopback listeners whose port is not allow-listed."""
    bad = []
    for host, port in listening:
        if host in LOOPBACK or host.startswith("127.") or port in allowed:
            continue
        bad.append(f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
    return sorted(bad)


def bad_permissions(root: Path) -> list[str]:
    """Return dirs not 0700 and files not 0600 under root (root included)."""
    bad: list[str] = []

    def unreadable(err: OSError) -> None:  # report, never skip silently (ISSUE-013)
        bad.append(f"{err.filename} cannot read ({err.strerror})")

    for dirpath, dirnames, filenames in os.walk(root, onerror=unreadable):
        here = Path(dirpath)
        for name in list(dirnames):
            if (here / name).is_symlink():
                bad.append(f"{here / name} is a symlink")
                dirnames.remove(name)
        for path, want in [(here, 0o700)] + [(here / f, 0o600) for f in filenames]:
            if path.is_symlink():
                bad.append(f"{path} is a symlink")
                continue
            mode = path.stat().st_mode & 0o777
            if mode != want:
                bad.append(f"{path} mode {mode:o} (want {want:o})")
        dirnames.sort()
    return bad


def find_secrets(
    files: Iterable[Path], base: Path | None = None, allowed: frozenset[str] = frozenset()
) -> list[str]:
    """Scan files with detect-secrets; return "relative/name:line type" entries.

    ``allowed``: SHA-1 ``hashed_secret`` values reviewed as false positives
    (``[tool.iriskey.gate] allowed_secret_hashes`` in pyproject.toml, each with a comment
    saying what it is). Hashes, not file lines, so they hold in the history too.

    detect-secrets opens files with the locale encoding and silently skips files it
    cannot decode (ISSUE-012). So every file is decoded here (UTF-8, invalid bytes
    replaced), copied into a temp dir, and scanned there in a UTF-8 mode subprocess.
    Raises RuntimeError if the scan itself fails, so the caller can fail closed.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        for index, path in enumerate(files):
            try:
                rel = path.resolve().relative_to(base.resolve()) if base else None
            except ValueError:
                rel = None
            dest = tmpdir / (rel or Path(f"_{index}") / path.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            text = path.read_bytes().decode("utf-8", errors="replace")
            dest.write_text(text, encoding="utf-8", newline="")
        out = _run(
            [sys.executable, "-X", "utf8", "-m", "detect_secrets", "scan", "--all-files", "."],
            tmpdir,
        )
        if out.returncode != 0:
            raise RuntimeError(f"detect-secrets failed: {_short(out.stderr)}")
        results = json.loads(out.stdout)["results"]
    return sorted(
        f"{name.replace(os.sep, '/')}:{item['line_number']} {item['type']}"
        for name, items in results.items()
        for item in items
        if item.get("hashed_secret") not in allowed
    )


def overall(results: Iterable[Result]) -> str:
    return "FAIL" if any(r.status == "FAIL" for r in results) else "PASS"


def to_markdown(results: Iterable[Result]) -> str:
    rows = ["| Check | Status | Detail |", "|---|---|---|"]
    for r in results:
        detail = redact_home(r.detail).replace("|", "\\|").replace("\n", "<br>")
        rows.append(f"| {r.check} | {r.status} | {detail} |")
    return "\n".join(rows) + "\n"


# --- gate checks -------------------------------------------------------------------


def check_s1(root: Path) -> Result:
    ruff = _tool("ruff")
    if ruff is None:
        return Result("S1", "FAIL", "ruff not installed (pip install -e .[dev])")
    lint = _run([ruff, "check", "--no-cache", "."], root)
    fmt = _run([ruff, "format", "--check", "--no-cache", "."], root)
    if lint.returncode or fmt.returncode:
        return Result("S1", "FAIL", _short(lint.stdout + fmt.stdout + fmt.stderr))
    return Result("S1", "PASS", "ruff check (incl. S rules) and format check clean")


def check_s2(root: Path) -> Result:
    lock = root / "requirements.lock"
    audit = _tool("pip-audit")
    if audit is None:
        return Result("S2", "FAIL", "pip-audit not installed")
    if not lock.is_file():
        return Result("S2", "FAIL", "requirements.lock missing")
    out = _run(
        [audit, "-r", str(lock), "--no-deps", "--disable-pip", "--progress-spinner", "off"], root
    )
    if out.returncode != 0:
        return Result("S2", "FAIL", _short(out.stdout + out.stderr))
    return Result(
        "S2",
        "PASS",
        "pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); "
        "apt packages not covered (ISSUE-013)",
    )


def check_s3(root: Path) -> Result:
    try:
        files = [root / f for f in _git_files(root, "-co", "--exclude-standard")]
    except RuntimeError as exc:
        return Result("S3", "FAIL", f"git error: {exc}")
    git = str(shutil.which("git"))
    # Bytes, not text: history may hold invalid UTF-8 (ISSUE-012).
    log = subprocess.run(  # noqa: S603 - git resolved via shutil.which, fixed arguments
        [git, "log", "--all", "-p", "--diff-merges=first-parent", "--no-color", "--no-ext-diff"],
        cwd=root,
        capture_output=True,
        timeout=600,
        check=False,
    )
    if log.returncode != 0:
        return Result("S3", "FAIL", f"cannot read git history: {_short(log.stderr.decode())}")
    try:
        allowed = frozenset(_gate_config(root).get("allowed_secret_hashes", []))
        tree = find_secrets((p for p in files if p.is_file()), base=root, allowed=allowed)
        history: list[str] = []
        if log.stdout:
            with tempfile.TemporaryDirectory() as tmp:
                dump = Path(tmp) / "git-history.diff"
                dump.write_bytes(log.stdout)
                history = find_secrets([dump], base=Path(tmp), allowed=allowed)
    except RuntimeError as exc:
        return Result("S3", "FAIL", str(exc))
    pragmas = [
        rel
        for rel in (p.relative_to(root).as_posix() for p in files if p.is_file())
        if rel != "pyproject.toml"
        and "pragma: allowlist secret" in (root / rel).read_bytes().decode("utf-8", "replace")
        and rel != "scripts/sprint_gate.py"
    ]
    if pragmas:  # Sprint 8 review: the inline pragma silences S3; only the gate's own list
        return Result(
            "S3", "FAIL", "allowlist pragma outside pyproject.toml: " + ", ".join(pragmas)
        )
    if tree or history:
        parts = []
        if tree:
            parts.append("working tree: " + ", ".join(tree))
        if history:
            parts.append(f"history: {len(history)} finding(s) in `git log -p`")
        return Result("S3", "FAIL", "; ".join(parts))
    return Result("S3", "PASS", f"detect-secrets: {len(files)} files + git history clean")


def check_s4(root: Path) -> Result:
    try:
        bad = forbidden_tracked(_git_files(root))
    except RuntimeError as exc:
        return Result("S4", "FAIL", f"git error: {exc}")
    git = str(shutil.which("git"))
    probe = "data/gate-probe/frame.bin"
    ignored = _run([git, "check-ignore", "-q", "--no-index", probe], root).returncode == 0
    problems = []
    if bad:
        problems.append("tracked biometric/recorded files: " + ", ".join(bad))
    if not ignored:
        problems.append("data/ is not gitignored")
    if problems:
        return Result("S4", "FAIL", "; ".join(problems))
    return Result("S4", "PASS", "no biometric files tracked; data/ ignored")


def check_s5(data_dir: Path, on_pi: bool | None = None) -> Result:
    if on_pi is None:
        on_pi = _is_raspberry_pi()
    if not on_pi or os.name != "posix":
        return Result("S5", "N/A", "data directory permissions: Pi only")
    if not data_dir.is_dir():  # fail closed on the Pi (ISSUE-013)
        return Result(
            "S5",
            "FAIL",
            f"{redact_home(str(data_dir))} missing (create it, see docs/setup-pi.md)",
        )
    bad = bad_permissions(data_dir)
    if bad:
        return Result("S5", "FAIL", _short(redact_home("; ".join(bad))))
    return Result(
        "S5",
        "PASS",
        f"{redact_home(str(data_dir))}: dirs 0700, files 0600 (modes only; owner not checked)",
    )


def check_s6(allowed: set[int]) -> Result:
    if not _is_raspberry_pi():
        return Result("S6", "N/A", "listening ports: Pi only")
    ss = shutil.which("ss")
    if ss is None:
        return Result("S6", "FAIL", "ss not found")
    out = _run([ss, "-tlnH"], Path("/"))
    return evaluate_ports(out.returncode, out.stdout, allowed)


def evaluate_ports(returncode: int, output: str, allowed: set[int]) -> Result:
    """Judge `ss -tlnH` output; fail closed if the probe failed (ISSUE-013)."""
    if returncode != 0:
        return Result("S6", "FAIL", f"ss failed (exit {returncode})")
    listening = parse_listening(output)
    if not listening:
        return Result("S6", "FAIL", "ss reported no listeners at all (SSH should be one)")
    bad = unexpected_ports(listening, allowed)
    if bad:
        return Result(
            "S6", "FAIL", f"unexpected listeners: {', '.join(bad)} (allowed {sorted(allowed)})"
        )
    return Result("S6", "PASS", f"only allowed TCP ports listening: {sorted(allowed)}")


def check_s7(root: Path) -> Result:
    """Config validation: every shipped profile loads; the hostile-config tests pass."""
    profiles = sorted((root / "config" / "profiles").glob("*.yaml"))
    if not profiles:
        return Result("S7", "FAIL", "no profiles in config/profiles/")
    names = [p.stem for p in profiles]
    code = (
        "import sys\nfrom iriskey.camera.profiles import load_profile\n"
        "from pathlib import Path\nfrom iriskey.app.config import load_config\n"
        "for n in sys.argv[1:]:\n    load_profile(n)\n"
        "load_config(Path('config/iriskey.yaml'))\n"  # explicit: a missing file fails
    )
    loaded = _run([sys.executable, "-c", code, *names], root, 120)
    if loaded.returncode != 0:
        last = (loaded.stderr.strip().splitlines() or ["?"])[-1]
        return Result("S7", "FAIL", _short(f"shipped profile rejected: {last}"))
    tests = _run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests/unit/test_profiles.py",
            "tests/unit/test_app.py",
            "-k",
            "profile or config or data_dir or yaml",
        ],
        root,
        300,
    )
    if tests.returncode != 0:
        return Result("S7", "FAIL", "hostile/malformed config tests failed")
    return Result(
        "S7",
        "PASS",
        f"{len(names)} profiles + config/iriskey.yaml valid; malformed, hostile and "
        "traversal input rejected",
    )


# Sprint 2 extras (docs/PLAN.md): each is a set of named tests that must pass.
SPRINT2_EXTRAS = {
    "X2-preview-off": (
        "preview stream off by default (code and shipped config)",
        [
            "tests/unit/test_preview_stream.py::test_preview_is_off_by_default",
            "tests/unit/test_preview_stream.py::test_start_refuses_when_disabled",
            "tests/unit/test_app.py::test_defaults_keep_the_preview_and_video_off",
        ],
    ),
    "X2-preview-bind": (
        "preview binds only the configured address; wildcard/mapped/names refused; "
        "LAN needs allow_lan",
        [
            "tests/unit/test_preview_stream.py::test_binds_only_the_configured_interface",
            "tests/unit/test_preview_stream.py::test_wildcard_names_and_multicast_hosts_are_rejected",
            "tests/unit/test_preview_stream.py::test_a_lan_address_needs_allow_lan",
        ],
    ),
    "X2-disk-full": (
        "disk full while recording: clean stop, exit 4, no restart loop",
        [
            "tests/unit/test_app.py::test_disk_full_during_recording_is_a_clean_storage_stop",
            "tests/unit/test_app.py::test_supervisor_does_not_restart_other_exits",
        ],
    ),
    "X2-data-path": (
        "recordings only inside the data root; ../ in config refused",
        [
            "tests/unit/test_app.py::test_data_dir_traversal_and_junk_are_rejected",
            "tests/unit/test_sinks.py::test_names_are_strict",
        ],
    ),
}


def preview_listeners(ss_output: str, port: int) -> list[str]:
    """Addresses listening on the preview port, from `ss -tlnH` output."""
    return sorted(host for host, p in parse_listening(ss_output) if p == port)


def extra_preview_port(root: Path) -> Result:
    """Pi only (P1 gate): start the preview with the shipped config and check with
    `ss -tlnH` that it listens on the configured address only (loopback by default).
    Opens the camera for a few seconds; the process ends by itself (--seconds)."""
    check = "X2-preview-port"
    if not _is_raspberry_pi():
        return Result(check, "N/A", "live preview port check: Pi only")
    ss = shutil.which("ss")
    if ss is None:
        return Result(check, "FAIL", "ss not found")
    env = {k: v for k, v in os.environ.items() if not k.startswith("IRISKEY_")}  # shipped
    proc = subprocess.Popen(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "iriskey", "run", "--preview", "--seconds", "6"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    lines: queue.Queue[str] = queue.Queue()
    reader = threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout or []], daemon=True)
    reader.start()
    listening: list[str] = []
    address = None
    deadline = time.monotonic() + 30
    while address is None and time.monotonic() < deadline:
        try:
            line = lines.get(timeout=0.5)
        except queue.Empty:
            if proc.poll() is not None and lines.empty():
                break
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event_type") == "preview_listening":
            address = (event["payload"]["host"], int(event["payload"]["port"]))
            out = _run([ss, "-tlnH"], Path("/"))
            listening = preview_listeners(out.stdout, address[1])
    try:
        _out, err = proc.communicate(timeout=60)  # the run ends by itself (--seconds)
    except subprocess.TimeoutExpired:
        proc.terminate()  # the gate's own child (runtime code never signals: X1-kill)
        _out, err = proc.communicate(timeout=15)
        return Result(check, "FAIL", "preview run did not end within 60 s; stopped it")
    if address is None:
        last = (err.strip().splitlines() or ["no output"])[-1]
        return Result(
            check, "FAIL", _short(f"preview did not start (exit {proc.returncode}): {last}")
        )
    if listening != [address[0]]:
        return Result(check, "FAIL", f"port {address[1]} listens on {listening}, not {address[0]}")
    return Result(
        check,
        "PASS",
        f"preview listened only on {address[0]}:{address[1]} (shipped config); "
        f"process exit {proc.returncode}",
    )


def extra_tests(root: Path, check: str, what: str, nodes: list[str]) -> Result:
    out = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *nodes], root, 600)
    summary = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr
    # Sprint 9 review: all tests skipped (e.g. cv2 missing) exits 0 but checks nothing.
    passed = re.search(r"\b(\d+) passed\b", summary)
    status = "PASS" if out.returncode == 0 and passed and int(passed.group(1)) > 0 else "FAIL"
    return Result(check, status, _short(f"{what}: {summary}"))


def check_s8(root: Path) -> Result:
    try:
        files = [f for f in _git_files(root, "-co", "--exclude-standard") if f.endswith(".py")]
    except RuntimeError as exc:
        return Result("S8", "FAIL", f"git error: {exc}")
    found = []
    for rel in files:
        path = root / rel
        if path.is_file():
            found += unsafe_calls(path.read_text(encoding="utf-8"), rel)
    if found:
        return Result("S8", "FAIL", ", ".join(found))
    return Result(
        "S8", "PASS", f"{len(files)} Python files: no pickle/eval/exec/shell=True/yaml.load"
    )


def check_s9(root: Path) -> Result:
    try:
        sources = _runtime_sources(root)
    except RuntimeError as exc:
        return Result("S9", "FAIL", f"git error: {exc}")
    found = []
    for rel, text in sources:
        if rel not in LOG_EXEMPT:
            found += log_calls(text, rel)
    if found:
        return Result("S9", "INFO", "review for images/templates/names: " + ", ".join(found))
    return Result(
        "S9",
        "PASS",
        f"{len(sources)} runtime files: no log, print or stdout output; events only via "
        "core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt",
    )


def extra_no_process_kills(root: Path) -> Result:
    try:
        sources = _runtime_sources(root)
    except RuntimeError as exc:
        return Result("X1-kill", "FAIL", f"git error: {exc}")
    found = [hit for rel, text in sources for hit in process_kills(text, rel)]
    if found:
        return Result("X1-kill", "FAIL", ", ".join(found))
    return Result(
        "X1-kill",
        "PASS",
        f"{len(sources)} runtime files never signal or kill a process (ownership only reports)",
    )


def check_tests(root: Path) -> Result:
    out = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], root, 1800)
    summary = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr
    return Result("Tests", "PASS" if out.returncode == 0 else "FAIL", _short(summary))


def extra_ssh_password() -> Result:
    if not _is_raspberry_pi():
        return Result("X0-ssh", "N/A", "Pi only")
    ssh = shutil.which("ssh")
    if ssh is None:
        return Result("X0-ssh", "INFO", "ssh client missing; status not recorded")
    out = _run(
        [
            ssh, "-o", "BatchMode=yes", "-o", "PubkeyAuthentication=no",
            "-o", "PreferredAuthentications=password,keyboard-interactive",
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR", "localhost", "true",
        ],
        Path("/"),
        60,
    )  # fmt: skip
    methods = ssh_auth_methods(out.stderr)
    if not methods:
        return Result("X0-ssh", "INFO", "sshd did not report auth methods; status not recorded")
    enabled = "password" in methods or "keyboard-interactive" in methods
    status = "password login ENABLED" if enabled else "password login disabled"
    offered = ",".join(methods)
    return Result("X0-ssh", "INFO", f"{status} (server offers: {offered}); change needs approval")


def ssh_auth_methods(stderr: str) -> list[str]:
    """Return the auth methods from "Permission denied (a,b)." without user or host."""
    match = re.search(r"Permission denied \(([^)]*)\)", stderr)
    return [m for m in match.group(1).split(",") if m] if match else []


def extra_stray_keys(home: Path) -> Result:
    if not _is_raspberry_pi():
        return Result("X0-keys", "N/A", "Pi only")
    keys = []
    for dirpath, dirnames, filenames in os.walk(home):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = Path(dirpath) / name
            try:
                if path.is_symlink() or path.stat().st_size > 64_000:
                    continue
                head = path.read_bytes()[:4096]
            except OSError:
                continue
            if b"PRIVATE KEY-----" in head:
                keys.append(redact_home(str(path)))
    if keys:
        return Result("X0-keys", "FAIL", "private keys in home: " + ", ".join(sorted(keys)))
    return Result("X0-keys", "PASS", "no private key files in the user's home directory")


# --- main ------------------------------------------------------------------------------


def _gate_config(root: Path) -> dict:
    path = root / "pyproject.toml"
    if not path.is_file():  # a throwaway repo in the planted tests
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return data.get("tool", {}).get("iriskey", {}).get("gate", {})


def _allowed_ports(root: Path) -> set[int]:
    return {int(p) for p in _gate_config(root).get("allowed_tcp_ports", [22])}


def configured_data_dir(root: Path) -> Path:
    """Data directory for S5 from pyproject.toml, with ~ expanded."""
    return Path(str(_gate_config(root).get("data_dir", DEFAULT_DATA_DIR))).expanduser()


IR_TESTS = "tests/unit/test_ir_interlock.py"
SPRINT8_EXTRAS = {
    "X8-ir-limits": (
        "IR interlock: max on-time, duty, rest, deadline and watchdog force-off (code)",
        [
            f"{IR_TESTS}::test_a_pulse_longer_than_max_on_or_malformed_is_refused",
            f"{IR_TESTS}::test_rest_between_pulses_and_duty_cycle_are_enforced",
            f"{IR_TESTS}::test_the_session_cap_limits_the_total_on_time",
            f"{IR_TESTS}::test_only_the_arming_thread_may_pulse_or_keep_ir_alive",
            f"{IR_TESTS}::test_the_deadline_switches_off_without_any_call",
            f"{IR_TESTS}::test_a_missing_heartbeat_switches_off_early",
            f"{IR_TESTS}::test_limits_can_only_be_stricter_than_the_hard_limits",
        ],
    ),
    "X8-ir-forced-off": (
        "IR forced off on crash, exit, SIGTERM, GPIO error, close",
        [
            f"{IR_TESTS}::test_ir_is_forced_off_when_the_process_ends",
            f"{IR_TESTS}::test_a_gpio_error_on_off_trips_reports_a_fault_and_keeps_retrying",
            f"{IR_TESTS}::test_a_gpio_error_on_the_on_write_trips_and_ends_low",
            f"{IR_TESTS}::test_an_interrupt_right_after_the_on_write_leaves_ir_off",
            f"{IR_TESTS}::test_disarm_and_close_force_off_and_release",
        ],
    ),
    "X8-ir-not-by-config": (
        "IR not enabled by config alone (approved exposure doc + hardware flag + run-time "
        "arm); the repo's exposure doc is not approved",
        [
            f"{IR_TESTS}::test_ir_is_off_by_default_and_config_alone_never_switches_it_on",
            f"{IR_TESTS}::test_the_interlock_can_not_be_built_around_the_checks",
            f"{IR_TESTS}::test_the_document_hash_must_be_approved_in_the_code",
            "tests/compat/test_layering.py::test_gpio_outputs_are_built_only_by_their_role_owners",
            f"{IR_TESTS}::test_an_unapproved_document_is_refused",
            f"{IR_TESTS}::test_a_changed_document_or_missing_hash_is_refused",
            f"{IR_TESTS}::test_the_exposure_template_in_the_repo_is_not_approved",
            f"{IR_TESTS}::test_arm_needs_the_exact_phrase",
            f"{IR_TESTS}::test_hostile_ir_config_is_refused",
        ],
    ),
    "X8-gpio-allow-list": (
        "GPIO pins outside the allow-list refused; outputs claimed and closed low",
        [
            f"{IR_TESTS}::test_pins_outside_the_allow_list_are_refused_before_the_backend",
            f"{IR_TESTS}::test_each_role_has_its_own_pins",
            f"{IR_TESTS}::test_a_pin_is_claimed_once_per_process",
            f"{IR_TESTS}::test_output_is_claimed_low_and_closed_low",
        ],
    ),
}


IRIS_TESTS = "tests/unit/test_iris_core.py"
SPRINT9_EXTRAS = {
    "X9-malformed": (
        "malformed/adversarial images and inputs fail cleanly (no crash)",
        [
            f"{IRIS_TESTS}::test_malformed_images_are_refused_cleanly",
            f"{IRIS_TESTS}::test_bad_pupil_circles_are_refused",
            f"{IRIS_TESTS}::test_black_and_white_frames_do_not_crash",
            f"{IRIS_TESTS}::test_adversarial_noise_never_crashes",
            f"{IRIS_TESTS}::test_encode_refuses_malformed_strips",
            f"{IRIS_TESTS}::test_match_arguments_are_checked",
            f"{IRIS_TESTS}::test_too_few_common_bits_gives_no_decision",
        ],
    ),
    "X9-matcher": (
        "HD(x,x)=0, symmetry, rotation, determinism (synthetic)",
        [
            f"{IRIS_TESTS}::test_hd_of_a_code_with_itself_is_zero",
            f"{IRIS_TESTS}::test_hd_is_symmetric_with_the_opposite_shift",
            f"{IRIS_TESTS}::test_rotation_is_found_by_the_shift_search",
            f"{IRIS_TESTS}::test_code_size_and_determinism",
        ],
    ),
}


TPL_TESTS = "tests/unit/test_templates.py"
SPRINT10_EXTRAS = {
    "X10-templates": (
        "templates sealed (no plaintext), forged/moved/other-key refused, deleted with the subject",
        [
            f"{TPL_TESTS}::test_a_template_is_sealed_on_disk",
            f"{TPL_TESTS}::test_a_store_needs_a_key_and_a_subject_folder",
            f"{TPL_TESTS}::test_a_template_moved_to_another_subject_is_refused",
            f"{TPL_TESTS}::test_a_forged_or_damaged_template_is_refused",
            f"{TPL_TESTS}::test_another_key_can_not_open_templates",
            f"{TPL_TESTS}::test_delete_subject_removes_its_templates",
        ],
    ),
    "X10-no-score-list": (
        "results/events never expose the gallery score list",
        [f"{TPL_TESTS}::test_results_carry_no_score_list_and_pass_the_event_schema"],
    ),
    "X10-enrol-quality": (
        "enrolment requires passing quality",
        [f"{TPL_TESTS}::test_enrolment_requires_passing_quality"],
    ),
}


PLR_TESTS = "tests/unit/test_plr.py"
SPRINT11_EXTRAS = {
    "X11-limits": (
        "stimulus limits in code, not configurable; < 3 Hz; LED on its own pin",
        [
            f"{PLR_TESTS}::test_the_limits_are_not_configurable",
            f"{PLR_TESTS}::test_flashing_at_3_hz_or_faster_is_refused",
            f"{PLR_TESTS}::test_flash_length_is_limited",
            f"{PLR_TESTS}::test_session_and_on_fraction_limits",
            f"{PLR_TESTS}::test_the_stimulus_uses_only_its_own_pin",
        ],
    ),
    "X11-led-off": (
        "LED off at the end of a flash, on close, on crash and SIGTERM, on GPIO error",
        [
            f"{PLR_TESTS}::test_a_flash_switches_off_by_itself_and_returns_its_onset",
            f"{PLR_TESTS}::test_close_switches_the_led_off_and_releases_it",
            f"{PLR_TESTS}::test_the_led_is_off_when_the_process_ends",
            f"{PLR_TESTS}::test_a_gpio_error_stops_the_stimulus_for_good",
        ],
    ),
    "X11-liveness-gate": (
        "match refused if liveness skipped/failed; liveness never passes uncalibrated",
        [
            "tests/unit/test_templates.py::test_a_match_is_refused_without_quality_and_liveness",
            f"{PLR_TESTS}::test_without_a_calibration_liveness_never_passes",
        ],
    ),
    "X11-timestamps": (
        "non-monotonic timestamps invalidate the attempt",
        [f"{PLR_TESTS}::test_non_monotonic_timestamps_invalidate_the_attempt"],
    ),
}


SIG_TESTS = "tests/unit/test_signed_events.py"
FLOW_TESTS = "tests/replay/test_verify_flow.py"
SPRINT12_EXTRAS = {
    "X12-signed": (
        "events HMAC-signed; any change breaks the signature",
        [
            f"{SIG_TESTS}::test_events_are_signed_and_any_change_breaks_the_signature",
            f"{SIG_TESTS}::test_the_cli_signs_when_the_events_key_exists",
        ],
    ),
    "X12-consumer": (
        "consumer refuses forged/unsigned/duplicate/stale events; imports nothing from core; "
        "no door logic",
        [
            f"{SIG_TESTS}::test_the_consumer_accepts_signed_events_once",
            f"{SIG_TESTS}::test_the_consumer_refuses_forged_unsigned_stale_and_reordered_events",
            f"{SIG_TESTS}::test_the_consumer_imports_nothing_from_iriskey",
            f"{SIG_TESTS}::test_the_consumer_has_no_door_logic",
        ],
    ),
    "X12-abuse-replay": (
        "replay abuse: no light reflex (print/screen) refused, wrong person no match",
        [
            f"{FLOW_TESTS}::test_no_light_reflex_is_refused_even_for_the_right_iris",
            f"{FLOW_TESTS}::test_a_live_impostor_does_not_match",
            f"{FLOW_TESTS}::test_without_a_calibration_nothing_matches",
        ],
    ),
}


SPRINT13_EXTRAS = {
    "X13-service": (
        "systemd unit: A14 restarts, never SIGKILL, sandboxed, no real values",
        ["tests/unit/test_deploy_files.py"],
    ),
}


def extra_hardening_docs(root: Path) -> Result:
    needed = [
        "deploy/systemd/iriskey.service",
        "deploy/logrotate/iriskey",
        "docs/install-offline.md",
        "docs/security/threat-model.md",
    ]
    try:
        tracked = set(_git_files(root))
    except RuntimeError as exc:
        return Result("X13-docs", "FAIL", f"git error: {exc}")
    missing = [n for n in needed if n not in tracked]
    if missing:
        return Result("X13-docs", "FAIL", "not tracked: " + ", ".join(missing))
    return Result(
        "X13-docs",
        "PASS",
        "service, log rotation, offline install and threat model tracked "
        "(systemd-analyze security and the 24 h soak need the user's install)",
    )


def extra_abuse_hardware() -> Result:
    return Result(
        "X12-abuse-hw",
        "INFO",
        "print, screen and covered-camera tests on hardware not run: need IR, the LED and a "
        "PLR calibration (docs/todo-for-user.md)",
    )


def extra_print_and_screen_tests() -> Result:
    """Plan gate extra: printed-iris and screen tests need real images (after IR)."""
    return Result(
        "X9-print-screen",
        "INFO",
        "printed-iris and screen tests not run: need NIR images of a real eye and the IR "
        "gate (Sprint 8); listed in docs/todo-for-user.md",
    )


def extra_safety_docs(root: Path) -> Result:
    """P6 gate: the safety documents are version-controlled and referenced by the config."""
    needed = ["docs/safety/ir-exposure.md", "docs/ethics/consent-template.md"]
    try:
        tracked = set(_git_files(root))
    except RuntimeError as exc:
        return Result("X8-docs", "FAIL", f"git error: {exc}")
    missing = [n for n in needed if n not in tracked]
    git = shutil.which("git")
    dirty = (
        git is None
        or _run(
            [git, "diff", "--quiet", "HEAD", "--", "docs/safety", "docs/ethics"], root
        ).returncode
        != 0
    )
    if dirty:
        return Result("X8-docs", "FAIL", "docs/safety or docs/ethics has uncommitted changes")
    config = (root / "config" / "iriskey.yaml").read_text(encoding="utf-8")
    shipped = yaml.safe_load(config) or {}
    ir = shipped.get("ir") or {}
    if missing:
        return Result("X8-docs", "FAIL", "not tracked: " + ", ".join(missing))
    if ir.get("enabled") is not False or ir.get("hardware_ready") is not False:
        return Result("X8-docs", "FAIL", "shipped config must have ir.enabled/hardware_ready false")
    return Result(
        "X8-docs",
        "PASS",
        "safety + consent documents tracked; shipped config: IR disabled, hardware not ready",
    )


def run_gate(root: Path, sprint: int | None, skip_tests: bool, data_dir: Path) -> list[Result]:
    results = [
        check_s1(root),
        check_s2(root),
        check_s3(root),
        check_s4(root),
        check_s5(data_dir),
        check_s6(_allowed_ports(root)),
        check_s7(root),
        check_s8(root),
        check_s9(root),
    ]
    if sprint == 0:
        results += [extra_ssh_password(), extra_stray_keys(Path.home())]
    if sprint == 1:
        s7 = results[6]
        results += [
            Result("X1-config", s7.status, f"config path traversal: covered by S7 ({s7.detail})"),
            extra_no_process_kills(root),
        ]
    if sprint == 2:
        results += [extra_tests(root, c, w, n) for c, (w, n) in SPRINT2_EXTRAS.items()]
        results.append(extra_preview_port(root))
        results.append(extra_no_process_kills(root))  # the supervisor signals no process
    if sprint == 8:
        results += [extra_tests(root, c, w, n) for c, (w, n) in SPRINT8_EXTRAS.items()]
        results.append(extra_safety_docs(root))
        results.append(extra_no_process_kills(root))  # the interlock signals no process
    if sprint == 13:
        # Final gate: every earlier sprint's extras run again.
        for extras in (
            SPRINT2_EXTRAS,
            SPRINT8_EXTRAS,
            SPRINT9_EXTRAS,
            SPRINT10_EXTRAS,
            SPRINT11_EXTRAS,
            SPRINT12_EXTRAS,
            SPRINT13_EXTRAS,
        ):
            results += [extra_tests(root, c, w, n) for c, (w, n) in extras.items()]
        results.append(extra_preview_port(root))  # A13: loopback only (Pi)
        results += [extra_ssh_password(), extra_stray_keys(Path.home())]
        results.append(extra_safety_docs(root))
        results.append(extra_hardening_docs(root))
        results.append(extra_no_process_kills(root))
    if sprint == 12:
        results += [extra_tests(root, c, w, n) for c, (w, n) in SPRINT12_EXTRAS.items()]
        results.append(extra_abuse_hardware())
        results.append(extra_no_process_kills(root))
    if sprint == 11:
        results += [extra_tests(root, c, w, n) for c, (w, n) in SPRINT11_EXTRAS.items()]
        results.append(extra_no_process_kills(root))
    if sprint == 10:
        results += [extra_tests(root, c, w, n) for c, (w, n) in SPRINT10_EXTRAS.items()]
    if sprint == 9:
        results += [extra_tests(root, c, w, n) for c, (w, n) in SPRINT9_EXTRAS.items()]
        results.append(extra_print_and_screen_tests())
    if not skip_tests:
        results.append(check_tests(root))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sprint", type=int, help="add this sprint's extra checks")
    parser.add_argument("--markdown", type=Path, help="also write the result table here")
    parser.add_argument("--skip-tests", action="store_true", help="security checks only")
    parser.add_argument("--data-dir", type=Path, help="override [tool.iriskey.gate] data_dir")
    args = parser.parse_args(argv)

    data_dir = args.data_dir or configured_data_dir(ROOT)
    results = run_gate(ROOT, args.sprint, args.skip_tests, data_dir)
    table = to_markdown(results)
    verdict = overall(results)
    print(table + f"\nGATE: {verdict}")
    if args.markdown:
        args.markdown.write_text(table + f"\n**Gate: {verdict}**\n", encoding="utf-8")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
