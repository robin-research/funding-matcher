"""Stage 2: AST-based security analysis (allowlist approach).

Default-deny: anything not in SAFE_MODULES is rejected.
DANGEROUS_MODULES is a subset of blocked modules kept for a more specific
error message — all other unknown modules are blocked with a generic message.
"""

from __future__ import annotations

import ast
import logging

from src.validation.result import ValidationResult

logger = logging.getLogger(__name__)

# Allowlist: modules from which specific names may be imported.
# Extend here when the formalizer legitimately needs a new safe module.
SAFE_MODULES: dict[str, set[str]] = {
    "datetime": {"date"},  # Only datetime.date — for deadline comparisons
}

# Modules that are explicitly known to be dangerous and get a specific message.
# Anything outside SAFE_MODULES is also blocked (default-deny), but these
# produce a clearer error explaining why.
DANGEROUS_MODULES: set[str] = {
    # System
    "os", "subprocess", "sys", "signal",
    # Network
    "socket", "urllib", "requests", "http", "ftplib", "smtplib", "httpx",
    # File system
    "shutil", "pathlib", "tempfile",
    # Serialization / persistence
    "pickle", "shelve", "marshal",
    # Databases
    "sqlite3", "psycopg2", "pymongo", "redis",
    # Code execution / introspection
    "importlib", "runpy", "code", "codeop", "compileall",
    # Builtins bypass
    "__builtin__", "__builtins__", "builtins",
}

# Direct calls to these builtins are blocked (ast.Name calls only).
# Method calls on objects are not caught here, but the module allowlist
# and the Docker sandbox provide defence in depth.
DANGEROUS_BUILTINS: set[str] = {
    # Code execution
    "eval", "exec", "compile", "__import__",
    # I/O
    "open", "input", "print",
    # Debugging
    "breakpoint", "help",
    # Introspection
    "globals", "locals", "vars",
    # Dynamic attribute access
    "getattr", "setattr", "delattr",
    # System introspection
    "dir", "id",
}


def validate_security(tree: ast.Module, result: ValidationResult) -> None:
    """Walk the AST and flag dangerous imports or builtin calls."""
    _allowed = ", ".join(sorted(SAFE_MODULES))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            # Bare `import x` is never allowed; require `from x import y`.
            for alias in node.names:
                result.add_error(
                    f"Bare import not allowed: 'import {alias.name}'. "
                    f"Use 'from module import name' syntax instead. "
                    f"Allowed modules: {_allowed}."
                )

        elif isinstance(node, ast.ImportFrom):
            if not node.module:
                continue

            root_module = node.module.split(".")[0]
            imported_names = {alias.name for alias in node.names}

            if root_module in SAFE_MODULES:
                forbidden = imported_names - SAFE_MODULES[root_module]
                if forbidden:
                    allowed_names = ", ".join(sorted(SAFE_MODULES[root_module]))
                    result.add_error(
                        f"Invalid import from '{root_module}': "
                        f"{', '.join(sorted(forbidden))} is not permitted. "
                        f"Only {allowed_names} may be imported from this module."
                    )

            elif root_module in DANGEROUS_MODULES:
                result.add_error(
                    f"Blocked module: '{node.module}' may access system resources "
                    f"or execute arbitrary code. Allowed modules: {_allowed}."
                )

            else:
                result.add_error(
                    f"Unknown module: '{node.module}' is not in the approved list. "
                    f"Allowed modules: {_allowed}."
                )

        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in DANGEROUS_BUILTINS:
                result.add_error(
                    f"Dangerous builtin blocked: '{node.func.id}()' may execute "
                    f"arbitrary code, access system internals, or cause side effects."
                )

    if result.passed:
        logger.debug("Security validation passed")
