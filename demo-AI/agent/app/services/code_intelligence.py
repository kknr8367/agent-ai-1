"""Code intelligence for product indexing.

Replaces a 30-directory-name scan with a real inventory of the registered
checkout — language mix, build manifests, a top-level module map, and nested
repository detection — and surfaces whether a CodeGraph index (`.codegraph/`)
is available for deep, call-graph-aware queries by the developer role.

The returned dict stays backward compatible: it always contains the original
``top_dirs``, ``readme_excerpt`` and ``file_count_est`` keys that
CompanyOrchestrator already consumes, and adds richer fields alongside them.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

# Directories that never contribute to understanding the product and would make
# a walk slow or misleading.
SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env",
        "__pycache__", ".next", ".nuxt", "dist", "build", "out", ".turbo",
        ".pytest_cache", ".mypy_cache", ".ruff_cache", ".gradle", "target",
        "coverage", ".idea", ".vscode", ".codegraph", "vendor",
    }
)

LANG_BY_EXT: dict[str, str] = {
    ".ts": "TypeScript", ".tsx": "TypeScript",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript",
    ".py": "Python", ".go": "Go", ".rs": "Rust", ".java": "Java",
    ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".cpp": "C++", ".cc": "C++",
    ".c": "C", ".h": "C/C++ header", ".swift": "Swift", ".kt": "Kotlin",
    ".scala": "Scala", ".sh": "Shell", ".tf": "Terraform", ".sql": "SQL",
    ".yaml": "YAML", ".yml": "YAML", ".md": "Markdown",
}

MANIFESTS: frozenset[str] = frozenset(
    {
        "package.json", "requirements.txt", "requirements-postgres.txt",
        "pyproject.toml", "setup.py", "go.mod", "Cargo.toml", "pom.xml",
        "build.gradle", "Gemfile", "composer.json", "Dockerfile",
        "docker-compose.yml", "docker-compose.yaml",
    }
)

MAX_FILES = 20000


def codegraph_available(root: Path) -> bool:
    """True when a CodeGraph index exists at the checkout root."""
    return (root / ".codegraph").is_dir()


def _read_readme(root: Path) -> str:
    for candidate in ("README.md", "readme.md", "README", "PRD.md"):
        f = root / candidate
        if f.exists():
            return f.read_text(encoding="utf-8", errors="ignore")[:3000]
    return ""


def index_codebase(root: Path, *, max_files: int = MAX_FILES) -> dict[str, Any]:
    """Build a structured inventory of ``root``.

    Returns a dict that is a superset of the legacy shape. Never raises for an
    unreadable tree; it returns whatever it managed to gather.
    """
    root = Path(root)

    top_dirs: list[str] = []
    try:
        top_dirs = sorted(
            p.name
            for p in root.iterdir()
            if p.is_dir() and not p.name.startswith(".") and p.name not in SKIP_DIRS
        )[:30]
    except OSError:
        pass

    languages: dict[str, int] = {}
    manifests: set[str] = set()
    module_files: dict[str, int] = {name: 0 for name in top_dirs}
    repo_count = 0
    total_files = 0
    truncated = False

    for current, dirnames, filenames in os.walk(root):
        # Prune noisy directories in place so os.walk does not descend into them.
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]

        cur_path = Path(current)
        try:
            rel_parts = cur_path.relative_to(root).parts
        except ValueError:
            rel_parts = ()
        top = rel_parts[0] if rel_parts else ""

        if ".git" in filenames or any(m in filenames for m in MANIFESTS):
            # A directory holding a manifest or a git dir is a repo/package root.
            repo_count += 1

        for name in filenames:
            if total_files >= max_files:
                truncated = True
                break
            total_files += 1
            if name in MANIFESTS:
                manifests.add(name)
            lang = LANG_BY_EXT.get(Path(name).suffix.lower())
            if lang:
                languages[lang] = languages.get(lang, 0) + 1
            if top and top in module_files:
                module_files[top] += 1
        if truncated:
            break

    modules = [
        {"name": name, "files": count}
        for name, count in sorted(module_files.items(), key=lambda kv: kv[1], reverse=True)
    ]
    languages_sorted = dict(
        sorted(languages.items(), key=lambda kv: kv[1], reverse=True)
    )

    return {
        # --- legacy keys (kept for backward compatibility) ---
        "top_dirs": top_dirs,
        "readme_excerpt": _read_readme(root),
        "file_count_est": total_files,
        # --- enriched code intelligence ---
        "languages": languages_sorted,
        "manifests": sorted(manifests),
        "modules": modules,
        "repo_count": repo_count,
        "files_truncated": truncated,
        "codegraph": {
            "indexed": codegraph_available(root),
            "note": (
                "A CodeGraph index is present; the developer role should prefer "
                "`codegraph explore` for call-graph-aware code reading."
                if codegraph_available(root)
                else "No CodeGraph index found; consider indexing for deeper code intelligence."
            ),
        },
    }
