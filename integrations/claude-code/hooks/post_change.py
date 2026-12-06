"""Report new wheel gaps after dependency changes. Never execute or block the agent's tool."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pre_install as shared

TIME_LIMIT = 3
WATCHED = ("uv.lock", "pyproject.toml", ".python-version", "uv.toml", "Dockerfile")
MAX_FILE = 4 * 1024 * 1024
MAX_STATE = 64 * 1024
GAPS = {"source", "missing"}
PYPI = "https://pypi.org/simple"


def git(root: Path, deadline: float, *args: str, optional: bool = False) -> bytes | None:
    left = deadline - time.monotonic()
    if left <= 0:
        raise subprocess.TimeoutExpired("git", TIME_LIMIT)
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, check=False, timeout=left)
    if done.returncode:
        if optional:
            return None
        raise ValueError("git failed")
    return done.stdout


def old_files(root: Path, head: str, deadline: float) -> dict[str, bytes | None]:
    """Read only regular, size-bounded blobs tracked at the immutable baseline."""
    listing = git(root, deadline, "ls-tree", "-l", "-z", head, "--", *WATCHED)
    result: dict[str, bytes | None] = dict.fromkeys(WATCHED)
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        mode, kind, oid, size = metadata.split()
        name = raw_name.decode("utf-8")
        if name not in result or mode not in (b"100644", b"100755") or kind != b"blob" or int(size) > MAX_FILE:
            raise ValueError("unsupported baseline input")
        result[name] = git(root, deadline, "cat-file", "blob", oid.decode("ascii"))
    return result


def current_file(root: Path, name: str) -> bytes | None:
    path = root / name
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("outside project")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > MAX_FILE:
        raise ValueError("unsupported input")
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("large input")
    return data


def toml(data: bytes | None) -> dict:
    return shared.tomllib.loads(data.decode("utf-8-sig")) if data is not None else {}


def public_lock(data: bytes | None) -> bool:
    """Only known PyPI registry entries and the virtual/editable project itself.

    A private or ambiguous source on either side must not trigger index lookups.
    """
    packages = toml(data).get("package")
    if not isinstance(packages, list) or not packages:
        return False
    for package in packages:
        source = shared.table(package).get("source")
        if source in ({"virtual": "."}, {"editable": "."}):
            continue
        if not isinstance(source, dict) or set(source) != {"registry"}:
            return False
        if not isinstance(source["registry"], str) or source["registry"].rstrip("/") != PYPI:
            return False
    return True


def safe_config(pyproject: bytes | None, uv: bytes | None) -> bool:
    tools = shared.table(toml(pyproject).get("tool", {}))
    if shared.index_settings(toml(uv)):
        return False
    if any(shared.index_settings(shared.table(tools.get(name, {}))) for name in ("uv", "poetry", "pdm")):
        return False
    settings = shared.table(tools.get("wheelgap", {}))
    return not any(
        key in settings
        for key in (
            "index-url",
            "offline",
            "online",
            "no-cache",
            "pyodide-lock",
            "notes",
            "conda-forge",
            "piwheels",
            "build-info",
            "fix",
        )
    )


def state_path(root: Path, session: str) -> Path:
    # Store hashes and gap identities, never the project's files, in the user's cache.
    key = hashlib.sha256((str(root) + "\0" + session).encode("utf-8")).hexdigest()
    return Path.home() / ".cache" / "wheelgap" / "post-tool-use" / f"{key}.json"


def load_state(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_STATE:
            return {}
        with path.open(encoding="utf-8") as stream:
            return shared.table(json.loads(stream.read(MAX_STATE + 1)))
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    data = json.dumps(state)
    if len(data) > MAX_STATE:
        return
    temporary = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.parent.is_symlink():
            return
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(path)
    except OSError:
        pass  # caching is optional; never interfere with the edit
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def fingerprint(head: str, files: dict[str, bytes | None]) -> str:
    values = {name: None if data is None else hashlib.sha256(data).hexdigest() for name, data in files.items()}
    return hashlib.sha256(json.dumps([head, values], sort_keys=True).encode()).hexdigest()


def python_values(data: bytes | None) -> list[str]:
    return shared.strings(data.decode("utf-8").splitlines(), shared.PYTHON) if data else []


def target_options(
    root: Path, config: dict, old: dict[str, bytes | None], new: dict[str, bytes | None], deadline: float
) -> list[str] | None:
    explicit_python = shared.strings(config.get("python"), shared.PYTHON)
    explicit_platforms = shared.strings(config.get("targets"), shared.PLATFORM)
    if ("python" in config and not explicit_python) or ("targets" in config and not explicit_platforms):
        return None
    local_python = python_values(new[".python-version"])
    if not explicit_python or not explicit_platforms:
        discovered = shared.query(["--suggest-targets", str(root), "--json"], root, deadline)
        if discovered.get("unreadable"):
            return None
        config = shared.table(discovered.get("config", {})) | config
        if not explicit_python and local_python and old["Dockerfile"] == new["Dockerfile"]:
            config["python"] = local_python
    args = shared.target_args(config)
    if not args:
        return None

    # The diff can compare old and new Python versions itself; passing -p would flatten the move.
    old_config = shared.table(shared.table(toml(old["pyproject.toml"]).get("tool", {})).get("wheelgap", {}))
    old_python = shared.strings(old_config.get("python"), shared.PYTHON)
    if "python" in old_config and not old_python:
        return None
    old_python = old_python or python_values(old[".python-version"])
    new_python = explicit_python or local_python
    docker_changed = old["Dockerfile"] != new["Dockerfile"]
    if docker_changed:
        if old["Dockerfile"] is None or new["Dockerfile"] is None:
            return None
        # Explicit project settings take precedence. If the image supplies the platform,
        # don't silently compare a guessed matrix or mask an Alpine/Debian move.
        if not explicit_platforms and len(shared.strings(config.get("targets"), shared.PLATFORM)) != 1:
            return None
        if not explicit_python and len(shared.strings(config.get("python"), shared.PYTHON)) != 1:
            return None
        omit = set()
        if not explicit_python:
            omit.add("-p")
        if not explicit_platforms:
            omit.add("-t")
        args = [
            part
            for flag, value in zip(args[::2], args[1::2], strict=True)
            if flag not in omit
            for part in (flag, value)
        ]
        return [*args, "--dockerfile", "Dockerfile"]

    if old_python and new_python and old_python != new_python:
        args = [
            part for flag, value in zip(args[::2], args[1::2], strict=True) if flag != "-p" for part in (flag, value)
        ]
    elif old[".python-version"] != new[".python-version"] and not explicit_python:
        return None  # neither a runtime default nor a one-sided guess is a baseline
    return args


def gap_cells(report: dict) -> dict[tuple[str, str, str, str], str]:
    """Read only proven new/source regressions, never raw output or suggested shell commands."""
    targets = {}
    for target in report["targets"]:
        python, platform = target["python"], target["platform"]
        if (
            isinstance(python, str)
            and shared.PYTHON.fullmatch(python)
            and isinstance(platform, str)
            and shared.PLATFORM.fullmatch(platform)
        ):
            targets[target["label"]] = f"Python {python} on {platform}"
    cells = {}
    for kind in ("new", "worse"):
        for entry in report[kind]:
            name = entry["name"]
            versions = entry["versions" if kind == "new" else "new_versions"]
            if not isinstance(name, str) or len(name) > 100 or not shared.NAME.fullmatch(name):
                continue
            if (
                not isinstance(versions, list)
                or not versions
                or not all(isinstance(v, str) and len(v) <= 80 and shared.VERSION.fullmatch(v) for v in versions)
            ):
                continue
            version = ", ".join(versions)
            for label, cell in shared.table(entry["targets"]).items():
                status = cell.get("status" if kind == "new" else "new_status")
                if status not in GAPS or label not in targets:
                    continue
                if kind == "worse" and cell.get("old_status") not in ("wheel", "bundled", "n/a", "source"):
                    continue
                target = targets[label]
                line = f"{name} {version}: {status} on {target}"
                fix = cell.get("fix")
                if isinstance(fix, dict):
                    upgrade = fix.get("version")
                    if (
                        fix.get("kind") == "upgrade"
                        and isinstance(upgrade, str)
                        and len(upgrade) <= 80
                        and shared.VERSION.fullmatch(upgrade)
                        and not fix.get("prerelease")
                        and not fix.get("exclude_newer")
                        and not fix.get("constraint")
                        and not fix.get("edits")
                    ):
                        line += f"; upgrade to {upgrade} (has a wheel)"
                cells[name, version, target, status] = line
    return cells


def check(event: dict) -> list[str]:
    deadline = time.monotonic() + TIME_LIMIT
    if os.environ.get("WHEELGAP_POST_TOOL_USE") == "0" or shared.tomllib is None:
        return []
    tool = event.get("tool_name")
    cwd, session = event.get("cwd"), event.get("session_id")
    if tool not in ("Edit", "Write", "Bash") or not isinstance(cwd, str) or not isinstance(session, str):
        return []
    if not session or len(session) > 200 or not Path(cwd).is_dir():
        return []
    if any(
        os.environ.get(key)
        for key in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        )
    ):
        return []
    directory = Path(cwd).resolve()
    if tool in ("Edit", "Write"):
        path = shared.table(event.get("tool_input", {})).get("file_path")
        if not isinstance(path, str) or Path(path).name not in WATCHED:
            return []
        edited = (directory / path).resolve()
        if not edited.is_relative_to(directory):
            return []
        directory = edited.parent
    found = shared.project(directory)
    if found is None:
        return []
    root, config = found
    # Initial scope: one root uv.lock, not an arbitrary workspace or a requirements-only project.
    if not (root / "uv.lock").is_file() or git(root, deadline, "rev-parse", "--show-prefix").strip():
        return []
    if tool in ("Edit", "Write") and edited.parent != root:
        return []
    head = git(root, deadline, "rev-parse", "--verify", "HEAD").decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        return []
    new = {name: current_file(root, name) for name in WATCHED}
    path = state_path(root, session)
    mark = fingerprint(head, new)
    previous = load_state(path)
    if previous.get("fingerprint") == mark:
        return []
    old = old_files(root, head, deadline)
    if old == new:
        save_state(path, {"head": head, "fingerprint": mark, "gaps": []})
        return []
    if not public_lock(old["uv.lock"]) or not public_lock(new["uv.lock"]):
        return []
    if not safe_config(old["pyproject.toml"], old["uv.toml"]) or not safe_config(new["pyproject.toml"], new["uv.toml"]):
        return []
    options = target_options(root, config, old, new, deadline)
    if options is None:
        return []
    args = ["diff", f"{head}:uv.lock", "uv.lock", *options, "--json"]
    report = shared.query(args, root, deadline)
    if report.get("running_python"):
        return []
    cells = gap_cells(report)
    if cells:
        try:
            enriched = gap_cells(shared.query([*args, "--fix"], root, deadline))
            cells.update({key: enriched[key] for key in cells.keys() & enriched.keys()})
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            pass  # a confirmed gap is still worth reporting without an upgrade hint
    # If inputs changed during the check, do not cache or describe a stale result.
    if any(current_file(root, name) != data for name, data in new.items()):
        return []
    try:
        if git(root, deadline, "rev-parse", "--verify", "HEAD").decode().strip() != head:
            return []
        timed_out = False
    except subprocess.TimeoutExpired:
        # The optional fix lookup may have consumed the budget. The comparison
        # is still evidence against its immutable baseline, not against a later HEAD.
        timed_out = True
    prior = previous.get("gaps", []) if previous.get("head") == head else []
    seen = (
        {
            tuple(item)
            for item in prior
            if isinstance(item, list) and len(item) == 4 and all(isinstance(part, str) for part in item)
        }
        if isinstance(prior, list)
        else set()
    )
    fresh = [line for key, line in cells.items() if key not in seen]
    incomplete = timed_out or report.get("unchecked") or report.get("not_compared")
    save_state(path, {"head": head, "fingerprint": None if incomplete else mark, "gaps": list(cells)})
    if not fresh:
        return []
    return ["wheelgap: new or worsened wheel gaps compared with the checked HEAD:", *fresh[:12]] + (
        [f"{len(fresh) - 12} more gap cells; run wheelgap diff for details."] if len(fresh) > 12 else []
    )


def main() -> int:
    try:
        lines = check(shared.table(json.load(sys.stdin)))
    except Exception:
        # This is advisory; do not expose untrusted filenames, commands or private data on failure.
        lines = []
    if lines:
        print(
            json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "\n".join(lines)}})
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
