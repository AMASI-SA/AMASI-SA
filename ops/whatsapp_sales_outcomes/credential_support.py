"""Private operator I/O; adapted from reviewed #2335 credential helpers.

Only the known integration settings enter this process. No live service,
process environment or database is modified by credential preparation.
"""
import io
import os
from pathlib import Path
import stat

PREFIX = "AMASI_WHATSAPP_"
KEY_SCOPES = ("STAGE", "COMMERCIAL", "OFFER_ECONOMICS", "PRODUCT_COMMERCIAL", "OUTCOME", "SALES_HANDOFF")
SCOPE_FLAGS = {
    "STAGE": ("ORDER_STAGE_ENABLED", "CATALOG_ENABLED", "ORDER_STAGE_ATTESTED_ENABLED", "SENDER_ORDERS_ENABLED"),
    "COMMERCIAL": ("COMMERCIAL_ENABLED",), "OFFER_ECONOMICS": ("OFFER_ECONOMICS_ENABLED",),
    "PRODUCT_COMMERCIAL": ("PRODUCT_COMMERCIAL_ENABLED",),
    "OUTCOME": ("OUTCOME_OBSERVATION_ENABLED",), "SALES_HANDOFF": ("SALES_HANDOFF_ENABLED",),
}
MAX_ENV_BYTES = 1048576
KNOWN_FIELDS = frozenset(
    ["MONGO_URL", "DB_NAME", "MEZAN_ASSISTED_SALLA_OWNER_ID", "MEZAN_MANUAL_SALLA_ORDER_PILOT_ENABLED"]
    + [PREFIX + scope + "_" + field for scope in KEY_SCOPES
       for field in ("KEY_ID", "KEY_HEX", "OWNER_ID")]
    + [PREFIX + flag for flags in SCOPE_FLAGS.values() for flag in flags]
)

class SafeProblem(Exception):
    """Fixed diagnostic code; never arbitrary exception content."""

def load_environment(environ, env_file=None):
    """Return relevant settings, preserving dotenv's override=False semantics.

No process-environment mutation occurs. Expansion matches python-dotenv:
previous file assignments are visible, but existing process values win. Only
known integration settings survive into the returned mapping. File parsing
errors and paths are never written to output.
    """
    selected = {name: environ[name] for name in KNOWN_FIELDS if name in environ}
    disabled = environ.get("PYTHON_DOTENV_DISABLED", "")
    if env_file is None or (type(disabled) is str and disabled.casefold() in {"1", "true", "t", "yes", "y"}):
        return selected, False
    try:
        from dotenv.parser import parse_stream
        from dotenv.variables import parse_variables
    except ImportError:
        raise SafeProblem("env_file_requires_python_dotenv") from None
    fd = None
    try:
        fd = os.open(env_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or info.st_size > MAX_ENV_BYTES:
            raise SafeProblem("env_file_not_safe_regular_file")
        with os.fdopen(fd, "rb") as source:
            fd = None
            content = source.read(MAX_ENV_BYTES + 1)
        if len(content) > MAX_ENV_BYTES:
            raise SafeProblem("env_file_too_large")
        resolved = {}
        for binding in parse_stream(io.StringIO(content.decode("utf-8"))):
            if binding.error:
                raise SafeProblem("env_file_parse_failed")
            if binding.key is None:
                continue
            value = binding.value
            if value is not None:
                expansion = dict(resolved)
                expansion.update(environ)
                value = "".join(atom.resolve(expansion) for atom in parse_variables(value))
            resolved[binding.key] = value
        conflict = any(name in environ and value is not None and environ[name] != value
                       for name, value in resolved.items() if name in KNOWN_FIELDS)
        for name, value in resolved.items():
            if name in KNOWN_FIELDS and name not in selected and value is not None:
                selected[name] = value
        return selected, conflict
    except SafeProblem:
        raise
    except (OSError, UnicodeError, ValueError, TypeError):
        raise SafeProblem("env_file_unreadable_or_invalid") from None
    finally:
        if fd is not None:
            os.close(fd)


def _open_private_parent(destination):
    """Validate a private, operator-owned parent; reject Git and symlink paths."""
    path = Path(destination)
    if not path.is_absolute() or path.name in ("", ".", ".."):
        raise SafeProblem("private_bundle_absolute_path_required")
    parent = path.parent
    fd = None
    try:
        if parent.resolve(strict=True) != parent:
            raise SafeProblem("private_bundle_symlink_path_rejected")
        if any((part / ".git").exists() or part.name == ".git"
               for part in (parent, *parent.parents)):
            raise SafeProblem("private_bundle_git_checkout_rejected")
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise SafeProblem("private_bundle_parent_not_private")
        return fd, path.name
    except SafeProblem:
        if fd is not None:
            os.close(fd)
        raise
    except (OSError, ValueError):
        if fd is not None:
            os.close(fd)
        raise SafeProblem("private_bundle_parent_unavailable") from None


def _write_private_file(directory_fd, name, data, created):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                 dir_fd=directory_fd)
    created.append(name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=False) as target:
            target.write(data)
            target.flush()
            os.fsync(fd)
    finally:
        os.close(fd)

