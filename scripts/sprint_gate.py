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
import getpass
import json
import os
import queue
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections import Counter
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = "~/iriskey-data"  # D15: SD card, no HDD

FORBIDDEN_DIRS = ("data/", "recordings/")
FORBIDDEN_EXT = {
    ".npy", ".npz", ".h264", ".mp4", ".mkv", ".dng", ".raw", ".yuv",
    ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".pgm",
    ".y", ".ts", ".iktpl", ".note",  # our own recordings, notes and templates (sealed or not)
    ".key", ".token", ".pem",
}  # fmt: skip
FORBIDDEN_NAMES = {"frames.jsonl"}  # the index of a raw burst
# Every spelling detect-secrets accepts to skip a line (ISSUE-073).
SECRET_PRAGMA = re.compile(r"pragma:\s*(?:allow|white)list[ -](?:nextline[ -])?secret", re.I)
DOC_IMAGE_EXT = {".png", ".jpg"}  # diagrams under docs/ are allowed

UNSAFE_MODULES = {"pickle", "cPickle", "marshal", "shelve", "dill"}
UNSAFE_BUILTINS = {"eval", "exec"}
UNSAFE_OS = {"system", "popen"}
UNSAFE_YAML = {"load", "load_all", "unsafe_load", "unsafe_load_all", "full_load", "full_load_all"}
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
KILL_FUNCS = {("os", "kill"), ("os", "killpg"), ("signal", "pthread_kill")}
KILL_METHODS = {"send_signal", "terminate", "kill"}
KILL_PROGRAMS = {"kill", "pkill", "killall"}
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
LOG_EXEMPT = {
    "src/iriskey/envcheck.py",  # CLI environment report, no camera data
    "src/iriskey/cli.py",  # CLI: info JSON and usage errors only; events go via EventWriter
}
SKIP_DIRS = {".venv", "venv", ".cache", ".git", "node_modules", "__pycache__"}


@dataclass(frozen=True)
class Result:
    check: str
    status: str  # PASS | FAIL | N/A | INFO | PARTIAL (passed, but some tests were skipped)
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
    try:
        return subprocess.run(  # noqa: S603
            args, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:  # one slow check fails; the others still run
        return subprocess.CompletedProcess(args, 124, "", f"did not finish within {timeout} s")


def _git_files(root: Path, *extra: str) -> list[str]:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git not found")
    # -z and bytes: without it git quotes names like "d\\303\\251.npy", which then match no
    # rule and no file (ISSUE-073).
    out = subprocess.run(  # noqa: S603 - git resolved via shutil.which, fixed arguments
        [git, "ls-files", "-z", *extra], cwd=root, capture_output=True, timeout=600, check=False
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.decode("utf-8", "replace").strip())
    return [os.fsdecode(name) for name in out.stdout.split(b"\0") if name]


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
        if norm.startswith(FORBIDDEN_DIRS) or Path(norm).name in FORBIDDEN_NAMES:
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
            names = {a.name for a in node.names}
            if node.module == "yaml" and names & UNSAFE_YAML:
                found.append(f"{where} from yaml import {', '.join(sorted(names & UNSAFE_YAML))}")
            if node.module == "os" and names & UNSAFE_OS:
                found.append(f"{where} from os import {', '.join(sorted(names & UNSAFE_OS))}")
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
            if (
                isinstance(func, ast.Attribute)
                and func.attr in UNSAFE_OS
                and isinstance(func.value, ast.Name)
                and func.value.id == "os"
            ):
                found.append(f"{where} os.{func.attr}()")
            for kw in node.keywords:
                if isinstance(kw.value, ast.Constant) and kw.value.value:
                    if kw.arg in ("shell", "allow_pickle"):
                        found.append(f"{where} {kw.arg}=True")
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


def _is_logger(node: ast.expr) -> bool:
    """``logging``, ``log``, ``LOG``, ``self._logger``, ``logging.getLogger(...)``, ..."""
    if isinstance(node, ast.Call):
        return isinstance(node.func, ast.Attribute) and node.func.attr == "getLogger"
    name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")
    return name.strip("_").lower() in {"logging", "log", "logger"}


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
            isinstance(func, ast.Attribute) and func.attr in LOG_METHODS and _is_logger(func.value)
        ):
            found.append(f"{filename}:{node.lineno} {ast.unparse(func)}()")
        elif (
            isinstance(func, ast.Attribute)
            and func.attr == "write"
            and re.fullmatch(r"sys\.(__)?(stdout|stderr)(__)?(\.buffer)?", ast.unparse(func.value))
        ):
            found.append(f"{filename}:{node.lineno} {ast.unparse(func)}()")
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
    """Dirs not 0700, files not 0600, or another owner, under root (root included)."""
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
            info = path.stat()
            mode = info.st_mode & 0o777
            if mode != want:
                bad.append(f"{path} mode {mode:o} (want {want:o})")
            if hasattr(os, "getuid") and info.st_uid != os.getuid():
                bad.append(f"{path} belongs to another user")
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


def swap_problems(swaps: str, backing: Mapping[str, str]) -> list[str]:
    """Swap that can put memory (frames, keys) on the card in plain text (ISSUE-075).
    ``swaps``: /proc/swaps; ``backing``: zram name -> its ``backing_dev``."""
    problems = []
    for line in swaps.splitlines()[1:]:
        device = line.split()[0] if line.split() else ""
        name = device.rpartition("/")[2]
        if not device:
            continue
        if not name.startswith("zram"):
            problems.append(f"{device} is swap on a disk")
        elif backing.get(name, "none") != "none":
            problems.append(f"{name} writes pages back to {backing[name]}")
    return problems


COMMON_NAMES = {"pi", "root", "user", "admin", "localhost", "runner", "raspberrypi"}
HOME_PATH = re.compile(r"(?:/home/|[A-Za-z]:[\\/]+Users[\\/]+)(?!someone\b)\w")


def machine_names(text: str, filename: str, names: Iterable[str]) -> list[str]:
    """``file:line`` of every home path and every use of a name (never the name itself)."""
    words = [re.escape(n) for n in names if len(n) >= 3]
    own = re.compile(rf"(?<![\w-])(?:{'|'.join(words)})(?![\w-])", re.I) if words else None
    return [
        f"{filename}:{number}"
        for number, line in enumerate(text.splitlines(), 1)
        if HOME_PATH.search(line) or (own is not None and own.search(line))
    ]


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
        if rel not in ("pyproject.toml", "scripts/sprint_gate.py")
        and SECRET_PRAGMA.search((root / rel).read_bytes().decode("utf-8", "replace"))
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


def check_names(root: Path) -> Result:
    """The repo is public: no user name, host name or home path of this machine."""
    host = socket.gethostname()
    names = {getpass.getuser(), host, host.split(".")[0]}
    names = {n for n in names if n.lower() not in COMMON_NAMES}
    try:
        files = _git_files(root, "-co", "--exclude-standard")
    except RuntimeError as exc:
        return Result("S3-names", "FAIL", f"git error: {exc}")
    found: list[str] = []
    for rel in files:
        if (root / rel).is_file():
            text = (root / rel).read_bytes().decode("utf-8", "replace")
            found += machine_names(text, rel, names)
    if found:
        return Result(
            "S3-names", "FAIL", "machine names or home paths: " + _short(", ".join(found))
        )
    return Result("S3-names", "PASS", f"{len(files)} files: no home path, no name of this machine")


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


def check_s5(data_dir: Path, on_pi: bool | None = None, keys_dir: Path | None = None) -> Result:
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
    if keys_dir is not None:
        if not keys_dir.is_dir():
            return Result("S5", "FAIL", f"{redact_home(str(keys_dir))} missing (run init-keys)")
        bad += bad_permissions(keys_dir)
    if bad:
        return Result("S5", "FAIL", _short(redact_home("; ".join(bad))))
    checked = " + ".join(redact_home(str(d)) for d in (data_dir, keys_dir) if d is not None)
    return Result("S5", "PASS", f"{checked}: dirs 0700, files 0600, owned by this user")


def check_swap() -> Result:
    if not _is_raspberry_pi():
        return Result("S5-swap", "N/A", "swap: Pi only")
    try:
        swaps = Path("/proc/swaps").read_text(encoding="utf-8")
        backing = {
            p.parent.name: p.read_text(encoding="utf-8").strip()
            for p in Path("/sys/block").glob("zram*/backing_dev")
        }
    except OSError as exc:
        return Result("S5-swap", "FAIL", f"cannot read the swap state: {exc}")
    problems = swap_problems(swaps, backing)
    if problems:
        return Result(
            "S5-swap",
            "FAIL",
            "memory with eye frames can reach the SD card unencrypted: "
            + "; ".join(problems)
            + " (fix: docs/todo-for-user.md, ISSUE-075)",
        )
    return Result("S5-swap", "PASS", "no swap, or compressed RAM only: nothing reaches the card")


def check_s6(allowed: set[int]) -> Result:
    if not _is_raspberry_pi():
        return Result("S6", "N/A", "listening ports: Pi only")
    ss = shutil.which("ss")
    if ss is None:
        return Result("S6", "FAIL", "ss not found")
    out = _run([ss, "-tlnH"], Path("/"))
    result = evaluate_ports(out.returncode, out.stdout, allowed)
    # UDP is reported, not judged: mDNS and DHCP of the system listen there (ISSUE-073).
    udp = _run([ss, "-ulnH"], Path("/"))
    ports = sorted({p for h, p in parse_listening(udp.stdout) if h not in LOOPBACK})
    text = str(ports) if udp.returncode == 0 else "unknown (ss failed)"
    return Result(result.check, result.status, f"{result.detail}; UDP, not judged: {text}")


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
    if proc.returncode != 0:
        return Result(check, "FAIL", f"preview run ended with exit {proc.returncode}")
    if listening != [address[0]]:
        return Result(check, "FAIL", f"port {address[1]} listens on {listening}, not {address[0]}")
    return Result(
        check,
        "PASS",
        f"preview listened only on {address[0]}:{address[1]} (shipped config); process exit 0",
    )


def extra_tests(root: Path, check: str, what: str, nodes: list[str]) -> Result:
    out = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *nodes], root, 600)
    summary = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr
    # Sprint 9 review: all tests skipped (e.g. cv2 missing) exits 0 but checks nothing.
    passed = re.search(r"\b(\d+) passed\b", summary)
    status = "PASS" if out.returncode == 0 and passed and int(passed.group(1)) > 0 else "FAIL"
    if status == "PASS" and re.search(r"\b[1-9]\d* skipped\b", summary):
        status = "PARTIAL"  # a skipped test shows nothing (e.g. SIGTERM on Windows)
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
        return Result("S9", "FAIL", "output outside the event schema: " + ", ".join(found))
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


def failed_tests(stdout: str) -> str:
    """ ": name, name" of the tests that failed, or "" (names only: no values, no paths)."""
    names = []
    for where, values in re.findall(
        r"^(?:FAILED|ERROR) ([^\s\[]+)(\[.*?\](?= - |$))?", stdout, re.M
    ):
        path, *tests = where.split("::")
        plain = values if re.fullmatch(r"\[[\w.-]+\]", values) else "[...]" if values else ""
        names.append("::".join([re.split(r"[\\/]", path)[-1], *tests]) + plain)
    return ": " + ", ".join(names) if names else ""


TESTS_LIMIT_S = 3600  # one process on the Pi needs about 27 minutes (2026-12-25)
NAMES_LIMIT = 4000  # every failed test must be named, or nobody can look for the reason
FAILED_OUTPUT = "gate-failed-tests.txt"


def hear_signals() -> None:
    """A shell starts its background jobs with SIGINT ignored (ISSUE-017) and ``nohup`` ignores
    SIGHUP. Every test process would inherit that, and tests that send these signals would fail
    though the program is right (ISSUE-103). A signal with a handler is normal again in a child."""
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    hangup = getattr(signal, "SIGHUP", None)  # not on Windows
    if hangup is not None and signal.getsignal(hangup) is signal.SIG_IGN:
        signal.signal(hangup, lambda *_: None)  # the gate itself still goes on, as nohup wants


def keep_output(root: Path, outs: Iterable[subprocess.CompletedProcess[str]]) -> None:
    """What the tests said, for the person who looks for the reason. Only in ``data/``: never in git
    and never in the report, because it can hold values and paths (ISSUE-105)."""
    path = root / "data" / FAILED_OUTPUT
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        for part in outs:
            out.write((part.stdout + "\n" + part.stderr + "\n").encode("utf-8", "replace"))


def check_tests(root: Path, jobs: int = 1) -> Result:
    """Every test. ``jobs`` > 1: the test files are shared out over that many processes."""
    pytest = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    if jobs == 1:
        out = _run(pytest, root, TESTS_LIMIT_S)
        summary = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr
        summary += failed_tests(out.stdout)
        status = "PASS" if out.returncode == 0 else "FAIL"
        if status == "FAIL":
            keep_output(root, [out])
        return Result("Tests", status, _short(summary, NAMES_LIMIT))
    files = sorted((root / "tests").rglob("test_*.py"), key=lambda p: -p.stat().st_size)
    parts = [[str(f) for f in files[i::jobs]] for i in range(jobs)]
    with tempfile.TemporaryDirectory(prefix="gate") as tmp, ThreadPoolExecutor(jobs) as pool:
        runs = [
            pool.submit(
                _run, [*pytest, "--basetemp", str(Path(tmp) / str(i)), *part], root, TESTS_LIMIT_S
            )
            for i, part in enumerate(parts)
            if part
        ]
        outs = [r.result() for r in runs]
    if any(out.returncode for out in outs):
        keep_output(root, outs)
    counts: Counter[str] = Counter()
    for out in outs:
        last = (out.stdout.strip().splitlines() or [""])[-1]
        found = re.findall(r"(\d+) (passed|failed|errors?|skipped)", last)
        if not found:  # the process did not finish
            return Result("Tests", "FAIL", _short(last or out.stderr))
        counts.update({name.rstrip("s") if "error" in name else name: int(n) for n, name in found})
    ok = all(out.returncode == 0 for out in outs) and counts["passed"] > 0
    summary = ", ".join(f"{n} {name}" for name, n in sorted(counts.items()))
    summary += f" ({len(outs)} processes)" + failed_tests("\n".join(out.stdout for out in outs))
    return Result("Tests", "PASS" if ok else "FAIL", _short(summary, NAMES_LIMIT))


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
                info = path.lstat()  # regular files only: opening a named pipe waits for ever
                if not stat.S_ISREG(info.st_mode) or info.st_size > 64_000:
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


def configured_keys_dir(root: Path) -> Path:
    """Keys folder for S5 (``keys_dir`` of the shipped config)."""
    path = root / "config" / "iriskey.yaml"
    data = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
    return Path(str(data.get("keys_dir", "~/.config/iriskey"))).expanduser()


SPRINT5_EXTRAS = {
    "X5-modules": (
        "modules only by name from the allow-list; crafted payloads refused; event files 0600",
        ["tests/unit/test_modules.py", "tests/unit/test_events.py"],
    ),
}
SPRINT7_EXTRAS = {
    "X7-encrypted": (
        "recordings sealed; moved, changed or cut files refused",
        ["tests/unit/test_encryption_at_rest.py", "tests/unit/test_sealed.py"],
    ),
    "X7-preview-login": ("preview viewers must log in", ["tests/unit/test_preview_auth.py"]),
    "X7-delete": ("one subject's data can be deleted", ["tests/unit/test_subject_data.py"]),
}
IR_TESTS = "tests/unit/test_ir_interlock.py"
SPRINT8_EXTRAS = {
    "X8-ir-limits": (
        "IR interlock: max on-time, duty, rest, deadline and watchdog force-off (code)",
        [
            f"{IR_TESTS}::test_a_pulse_longer_than_max_on_or_malformed_is_refused",
            f"{IR_TESTS}::test_rest_between_pulses_and_duty_cycle_are_enforced",
            f"{IR_TESTS}::test_the_session_cap_limits_the_total_on_time",
            f"{IR_TESTS}::test_rebuilding_the_interlock_does_not_reset_the_rest_time_or_the_duty",
            f"{IR_TESTS}::test_rebuilding_the_interlock_does_not_reset_the_session_time",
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
        "replay abuse: no light reflex, wrong person, print swapped for a live person, lost frames",
        [
            f"{FLOW_TESTS}::test_a_print_followed_by_another_live_eye_never_matches",
            f"{FLOW_TESTS}::test_frames_lost_by_the_sensor_invalidate_the_attempt",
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


LIVE_TESTS = "tests/replay/test_live_path.py"
FILE_TESTS = "tests/unit/test_verify_files.py"
SPRINT14_EXTRAS = {
    "X14-files": (
        "no match without the match limit and the liveness ranges; the demo limit is separate",
        [
            f"{FILE_TESTS}::test_the_files_in_the_repo_are_valid_and_hold_no_real_limit_yet",
            f"{FILE_TESTS}::test_the_demo_limit_and_the_real_limit_are_never_mixed",
            f"{LIVE_TESTS}::test_what_is_missing_is_said_before_the_camera_opens",
            f"{LIVE_TESTS}::test_without_demo_there_is_no_match_until_a_real_limit_exists",
            f"{FLOW_TESTS}::test_without_a_match_limit_there_is_no_decision",
        ],
    ),
    "X14-attacks": (
        "never a match: a swap that only bad pictures show, a print that moves, two photos",
        [
            f"{FLOW_TESTS}::test_photos_with_a_smaller_pupil_are_refused",
            f"{FLOW_TESTS}::test_a_reflex_that_only_bad_pictures_show_is_refused",
            f"{LIVE_TESTS}::test_a_print_that_moves_away_after_the_flash_is_refused",
            f"{LIVE_TESTS}::test_a_video_with_its_reflex_at_the_wrong_time_is_refused",
        ],
    ),
    "X14-tries": (
        "the limit on tries survives a restart, a clock jump and the match of somebody else",
        [
            "tests/unit/test_tries.py",
            f"{LIVE_TESTS}::test_the_commands_on_recordings",
        ],
    ),
    "X14-words": (
        "words only: no size, distance or score for the person or in the events",
        [
            f"{LIVE_TESTS}::test_the_guide_brings_the_eye_to_the_right_place",
            f"{LIVE_TESTS}::test_enrol_then_verify_on_a_running_camera",
        ],
    ),
    "X14-place": (
        "the pupil is found in the right place: brows, lashes and shadows are not a pupil",
        ["tests/unit/test_iris_ring.py"],
    ),
    "X14-led": (
        "the flash LED stays off until the wiring is confirmed; random flash time",
        [
            f"{FILE_TESTS}::test_the_flash_led_is_off_until_somebody_confirms_the_wiring",
            f"{LIVE_TESTS}::test_the_flash_comes_at_a_time_nobody_can_know",
            f"{LIVE_TESTS}::test_the_real_flash_time_uses_the_system_random_numbers",
        ],
    ),
}


SCREEN_TESTS = "tests/unit/test_screen.py"
IR_TESTS = "tests/replay/test_ir_attempt.py"
RECORD_TESTS = "tests/replay/test_record_eye.py"
SPRINT15_EXTRAS = {
    "X15-approval": (
        "no infrared without the approved document and the typed phrase; one door to the lamp",
        [
            f"{IR_TESTS}::test_infrared_is_refused_today",
            f"{IR_TESTS}::test_without_the_typed_phrase_nothing_opens",
            f"{IR_TESTS}::test_a_program_without_a_keyboard_gets_no_infrared",
            f"{IR_TESTS}::test_commands_that_do_not_drive_the_light_refuse_infrared",
            f"{RECORD_TESTS}::test_it_refuses_to_start_without_the_safety_approval",
            "tests/compat/test_layering.py::test_gpio_outputs_are_built_only_by_their_role_owners",
        ],
    ),
    "X15-light": (
        "limits unchanged; attempts and recordings stay inside them; light off at the end",
        [
            f"{IR_TESTS}::test_the_pulses_fit_the_limits_that_stay_as_they_are",
            f"{IR_TESTS}::test_attempts_one_after_the_other_stay_inside_every_limit",
            f"{IR_TESTS}::test_pictures_that_stop_leave_no_light_on",
            f"{RECORD_TESTS}::test_a_camera_that_dies_leaves_no_light_on",
            f"{RECORD_TESTS}::test_a_stop_by_the_person_switches_off_and_keeps_the_recording",
            f"{RECORD_TESTS}::test_impossible_requests_are_refused",
            f"{IR_TESTS}::test_a_lamp_that_does_not_go_off_ends_the_attempt",
            f"{RECORD_TESTS}::test_a_lamp_that_does_not_obey_ends_the_program",
        ],
    ),
    "X15-day": (
        "5 minutes a day for both eyes, over restarts and wrong clocks; day 1 and 2 never mixed",
        [
            "tests/unit/test_day_light.py",
            f"{RECORD_TESTS}::test_it_refuses_before_the_light_of_the_day_is_used_up",
            f"{RECORD_TESTS}::test_the_two_days_are_never_mixed",
        ],
    ),
}
SPRINT16_EXTRAS = {
    "X16-screen": (
        "the screen refuses forged, old, repeated and foreign answers; imports nothing from core",
        [
            f"{SCREEN_TESTS}::test_forged_and_foreign_answers_are_never_shown",
            f"{SCREEN_TESTS}::test_a_no_match_turned_into_a_match_is_refused",
            f"{SCREEN_TESTS}::test_an_old_or_repeated_answer_is_refused",
            f"{SCREEN_TESTS}::test_no_valid_answer_is_no_decision",
            f"{SCREEN_TESTS}::test_it_imports_nothing_from_iriskey_and_uses_no_shell",
        ],
    ),
    "X16-demo": (
        "no MATCH from a demo or a recording without --demo; from frames to the screen",
        [
            f"{SCREEN_TESTS}::test_a_demo_match_needs_the_demo_option",
            f"{SCREEN_TESTS}::test_only_an_exact_false_means_not_a_demo",
            "tests/replay/test_screen_demo.py",
        ],
    ),
}


EYE_TESTS, ALARM_TESTS = "tests/unit/test_eyes.py", "tests/unit/test_alarm.py"
WHICH_EYE_TESTS = "tests/replay/test_which_eye.py"
SPRINT18_EXTRAS = {
    "X18-hidden": (
        "right, left and a look cannot be told apart: event, words, hints, answer time",
        [
            f"{EYE_TESTS}::test_every_value_has_the_same_length_and_a_new_code_in_every_event",
            f"{EYE_TESTS}::test_the_code_can_be_read_only_with_the_key",
            f"{EYE_TESTS}::test_the_word_itself_can_never_leave",
            f"{WHICH_EYE_TESTS}::test_nobody_else_can_see_or_time_it",
            f"{WHICH_EYE_TESTS}::test_no_hint_is_given_while_it_watches",
            f"{WHICH_EYE_TESTS}::test_a_slow_search_changes_no_moment",
            f"{WHICH_EYE_TESTS}::test_the_infrared_light_ends_the_same_way",
            f"{WHICH_EYE_TESTS}::test_a_look_that_starts_at_the_word_is_seen",
        ],
    ),
    "X18-which-eye": (
        "both eyes are always compared; never a guess; a code under the wrong word is refused",
        [
            f"{EYE_TESTS}::test_never_a_guess",
            f"{WHICH_EYE_TESTS}::test_the_door_program_can_read_it",
            f"{WHICH_EYE_TESTS}::test_the_wrong_word_is_refused",
            f"{WHICH_EYE_TESTS}::test_the_same_eye_under_both_words_never_matches",
        ],
    ),
    "X18-door": (
        "screen, log, network bytes and timing are the same with and without an alarm",
        [
            f"{ALARM_TESTS}::test_the_door_shows_and_logs_the_same_for_an_alarm",
            f"{ALARM_TESTS}::test_the_network_shows_the_same_bytes_at_the_same_moment",
            f"{ALARM_TESTS}::test_the_window_treats_every_match_the_same",
            f"{ALARM_TESTS}::test_all_kinds_look_the_same_and_only_the_key_tells_them_apart",
        ],
    ),
    "X18-not-lost": (
        "receiver down, slow, false or back again; restart; full disk: no alarm is lost",
        [
            f"{ALARM_TESTS}::test_nothing_is_lost_when_the_receiver_is_down_and_comes_back",
            f"{ALARM_TESTS}::test_nothing_is_lost_when_the_door_program_ends_first",
            f"{ALARM_TESTS}::test_a_report_during_a_slow_delivery_is_sent_too",
            f"{ALARM_TESTS}::test_a_false_receiver_cannot_make_an_alarm_disappear",
            f"{ALARM_TESTS}::test_a_full_disk_does_not_stop_the_alarm",
            f"{ALARM_TESTS}::test_a_message_made_with_an_older_key_does_not_block_the_next_alarm",
            f"{ALARM_TESTS}::test_an_alarm_is_in_the_file_while_the_network_is_slow",
            f"{ALARM_TESTS}::test_a_strange_network_error_does_not_end_the_sending",
            f"{ALARM_TESTS}::test_an_alarm_that_could_not_be_saved_is_saved_when_the_program_ends",
            f"{ALARM_TESTS}::test_the_note_about_unreadable_messages_cannot_get_lost",
        ],
    ),
    "X18-sound": (
        "the siren sounds until somebody stops it; answered first, shown later; restart and "
        "full disk lose no alarm; one visit to the camera is one message",
        ["tests/unit/test_alarm_receiver.py", "tests/unit/test_alarm_live.py"],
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


EXTRAS: dict[int, dict[str, tuple[str, list[str]]]] = {
    2: SPRINT2_EXTRAS,
    5: SPRINT5_EXTRAS,
    7: SPRINT7_EXTRAS,
    8: SPRINT8_EXTRAS,
    9: SPRINT9_EXTRAS,
    10: SPRINT10_EXTRAS,
    11: SPRINT11_EXTRAS,
    12: SPRINT12_EXTRAS,
    13: SPRINT13_EXTRAS,
    14: SPRINT14_EXTRAS,
    15: SPRINT15_EXTRAS,
    16: SPRINT16_EXTRAS,
    18: SPRINT18_EXTRAS,
}
ALL_FROM = 13  # from this sprint on, a gate also runs the extras of every sprint before it


def extra_network(root: Path) -> Result:
    """Pi only (P5 gate): the running platform opens no socket but the preview."""
    if not _is_raspberry_pi():
        return Result("X7-network", "N/A", "sockets of the running platform: Pi only")
    script = str(root / "scripts" / "network_check.py")
    out = _run([sys.executable, script, "--seconds", "8", "--", "--preview"], root, 120)
    last = (out.stdout.strip().splitlines() or out.stderr.strip().splitlines() or ["no output"])[-1]
    status = "PASS" if out.returncode == 0 else "FAIL"
    return Result("X7-network", status, _short(last))


def sprint_extras(root: Path, sprint: int, jobs: int = 1) -> list[Result]:
    """The extras of one sprint; from the final gate (13) on, those of every sprint up to
    it. Sprints 3, 4 and 6 have none of their own that a script can run (docs/PLAN.md)."""

    def on(*sprints: int) -> bool:
        return sprint in sprints or (sprint >= ALL_FROM and min(sprints) <= sprint)

    tests = [
        (check, what, nodes)
        for number, extras in EXTRAS.items()
        if on(number)
        for check, (what, nodes) in extras.items()
    ]
    with ThreadPoolExecutor(jobs) as pool:
        results = list(pool.map(lambda t: extra_tests(root, *t), tests))
    if on(0):
        results += [extra_ssh_password(), extra_stray_keys(Path.home())]
    if on(1):
        results.append(Result("X1-config", "INFO", "config path traversal: covered by S7"))
    if on(2):
        results.append(extra_preview_port(root))  # A13: loopback only (Pi)
    if on(7):
        results.append(extra_network(root))
    if on(8):
        results.append(extra_safety_docs(root))
    if on(9):
        results.append(extra_print_and_screen_tests())
    if on(12):
        results.append(extra_abuse_hardware())
    if on(13):
        results.append(extra_hardening_docs(root))
    if on(1, 2, 8, 11, 12):
        results.append(extra_no_process_kills(root))
    return results


def remove_drawn_eyes() -> None:
    """The drawings of the tests (tests/fixtures/eye_cache.py, about 0.5 GB). On the Pi the temp
    folder is in memory, which the platform needs (ISSUE-089)."""
    shutil.rmtree(Path(tempfile.gettempdir()) / "iriskey-drawn-eyes", ignore_errors=True)


def run_gate(
    root: Path, sprint: int | None, skip_tests: bool, data_dir: Path, jobs: int = 1
) -> list[Result]:
    """``jobs``: how many test processes run at the same time. Always one on the Pi: only one
    process may own the camera, and the Pi restarted under load (ISSUE-080)."""
    jobs = 1 if _is_raspberry_pi() else jobs
    results = [
        check_s1(root),
        check_s2(root),
        check_s3(root),
        check_names(root),
        check_s4(root),
        check_s5(data_dir, keys_dir=configured_keys_dir(root)),
        check_swap(),
        check_s6(_allowed_ports(root)),
        check_s7(root),
        check_s8(root),
        check_s9(root),
    ]
    if sprint is not None:
        results += sprint_extras(root, sprint, jobs)
    if not skip_tests:
        results.append(check_tests(root, jobs))
    if _is_raspberry_pi():
        remove_drawn_eyes()
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sprint", type=int, help="add this sprint's extra checks")
    parser.add_argument("--markdown", type=Path, help="also write the result table here")
    parser.add_argument("--skip-tests", action="store_true", help="security checks only")
    parser.add_argument("--jobs", type=int, default=1, help="test processes at once (not on a Pi)")
    parser.add_argument("--data-dir", type=Path, help="override [tool.iriskey.gate] data_dir")
    args = parser.parse_args(argv)

    data_dir = args.data_dir or configured_data_dir(ROOT)
    if not 1 <= args.jobs <= 8:
        parser.error("--jobs must be 1..8")
    hear_signals()
    results = run_gate(ROOT, args.sprint, args.skip_tests, data_dir, args.jobs)
    table = to_markdown(results)
    verdict = overall(results)
    print(table + f"\nGATE: {verdict}")
    if args.markdown:
        args.markdown.write_text(table + f"\n**Gate: {verdict}**\n", encoding="utf-8")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
