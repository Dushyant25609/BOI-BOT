from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "personal_assistant" / "modules"
DOMAIN_MODULES = {"assistant", "conversations", "gmail", "reminders", "tasks", "discord_bot"}
ALLOWED_DEPENDENCIES = {
    "conversations": set(),
    "gmail": set(),
    "reminders": set(),
    "tasks": {"reminders"},
    "assistant": {"conversations", "gmail", "reminders", "tasks"},
    "discord_bot": {"assistant", "gmail", "reminders", "tasks"},
}
PUBLIC_SUBMODULES = {"", "service", "schemas"}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module)
    return imported


def test_module_dependency_boundaries() -> None:
    violations: list[str] = []

    for module in DOMAIN_MODULES:
        for path in (SRC / module).rglob("*.py"):
            for imported in _imported_modules(path):
                parts = imported.split(".")
                if len(parts) < 3 or parts[:2] != ["personal_assistant", "modules"]:
                    continue
                target = parts[2]
                if target not in DOMAIN_MODULES or target == module:
                    continue

                if target not in ALLOWED_DEPENDENCIES[module]:
                    violations.append(f"{path.relative_to(SRC)} ({module}) imports {imported}")

                submodule = parts[3] if len(parts) > 3 else ""
                if submodule not in PUBLIC_SUBMODULES:
                    violations.append(
                        f"{path.relative_to(SRC)} imports internal {imported}; "
                        "use the module's public exports"
                    )

    assert not violations, "\n".join(violations)
