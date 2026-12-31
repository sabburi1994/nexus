"""Nexus Brownfield: Full-stack (Python + TypeScript/JS) AST dependency mapping and blast radius analysis."""

from __future__ import annotations

import ast
import logging
import posixpath
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger("nexus.brownfield.analyzer")

_SKIP_DIR_NAMES = frozenset(
    {
        "__pycache__",
        "venv",
        ".venv",
        "node_modules",
        "dist",
        "build",
        ".next",
        ".turbo",
        "coverage",
    }
)
_FRONTEND_EXTENSIONS = frozenset({".ts", ".tsx", ".js", ".jsx"})

# Static ES/CommonJS import/export patterns
_TS_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?['"]([^'"]+)['"]|require\(\s*['"]([^'"]+)['"]\s*\)"""
)
# Exported symbols in TS/JS
_TS_EXPORT_DECL_RE = re.compile(
    r"""^\s*export\s+(?:default\s+)?(?:async\s+)?(function|class|const)\s+([A-Za-z_$][A-Za-z0-9_$]*)""",
    re.MULTILINE,
)
# Frontend API endpoint calls (fetch("/api/..."), `/api/...`, axios.get('/api/...'), etc.)
_TS_API_CALL_RE = re.compile(r"""['"`](/api/[A-Za-z0-9_/${}.\-]+)['"`]""")
_PATH_PARAM_RE = re.compile(r"""(\$\{[^}]+\}|\{[^}]+\})""")


def _normalize_api_route(path: str) -> str:
    """Normalize FastAPI `{id}` and JS template `${id}` path parameters to a common pattern."""
    clean = path.split("?", 1)[0].rstrip("/")
    return _PATH_PARAM_RE.sub("{param}", clean) or "/"


def _strip_source_ext(rel_path: str) -> str:
    for ext in (".py", ".tsx", ".ts", ".jsx", ".js"):
        if rel_path.endswith(ext):
            return rel_path[: -len(ext)]
    return rel_path


def _resolve_ts_import(file_rel: str, specifier: str) -> str:
    """Resolve a relative TS/JS specifier into a normalized repo-relative module key."""
    if specifier.startswith("."):
        base_dir = posixpath.dirname(file_rel)
        joined = posixpath.normpath(posixpath.join(base_dir, specifier))
        joined = _strip_source_ext(joined)
        if joined.endswith("/index"):
            joined = joined[: -len("/index")]
        return joined.lstrip("/")
    return specifier


class SymbolDefinition(BaseModel):
    """A declared class, function, component, or endpoint route."""

    name: str
    kind: str  # "class", "function", "route", "component"
    file_path: str
    line_number: int
    route_path: str | None = None
    http_method: str | None = None


class BlastRadiusResult(BaseModel):
    """Calculated impact radius when a file or symbol is modified."""

    target: str
    risk_tier: str = Field(description="LOW, MEDIUM, or HIGH risk")
    direct_dependents: list[str] = Field(default_factory=list)
    indirect_dependents: list[str] = Field(default_factory=list)
    affected_routes: list[str] = Field(default_factory=list)
    affected_tests: list[str] = Field(default_factory=list)
    affected_frontend_files: list[str] = Field(default_factory=list)
    total_affected_files: int = 0


class AstDependencyMapper:
    """
    Constructs a full-stack dependency graph across Python and TypeScript/JavaScript files:
    Tracks file imports, symbols, FastAPI routes, frontend API callers, and computes change blast radius.
    """

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).resolve()
        # file_path -> set of imported module strings (Python dotted modules or resolved TS paths)
        self.imports_map: dict[str, set[str]] = {}
        # file_path -> list of symbols defined
        self.symbols_map: dict[str, list[SymbolDefinition]] = {}
        # file_path -> normalized /api/... route strings referenced by frontend files
        self.api_calls_map: dict[str, set[str]] = {}
        # file_path -> list of test files targeting it
        self.test_coverage_map: dict[str, list[str]] = {}

    def scan_codebase(self) -> dict[str, Any]:
        """Walk all supported Python and TypeScript/JS source files and populate dependency graph."""
        if not self.root_dir.exists():
            raise FileNotFoundError(f"Directory {self.root_dir} does not exist.")

        py_count = 0
        fe_count = 0

        for src_path in self.root_dir.rglob("*"):
            if not src_path.is_file():
                continue
            rel_parts = src_path.relative_to(self.root_dir).parts
            if any(part.startswith(".") or part in _SKIP_DIR_NAMES for part in rel_parts):
                continue

            rel_str = str(src_path.relative_to(self.root_dir)).replace("\\", "/")
            if src_path.suffix == ".py":
                self._analyze_python_file(src_path, rel_str)
                py_count += 1
            elif src_path.suffix in _FRONTEND_EXTENSIONS:
                self._analyze_frontend_file(src_path, rel_str)
                fe_count += 1

        return {
            "total_files_analyzed": len(self.imports_map),
            "python_files_analyzed": py_count,
            "frontend_files_analyzed": fe_count,
            "total_symbols_indexed": sum(len(syms) for syms in self.symbols_map.values()),
        }

    def _analyze_python_file(self, file_path: Path, rel_path: str) -> None:
        try:
            content = file_path.read_text(encoding="utf-8", errors="ignore")
            tree = ast.parse(content, filename=str(file_path))
        except SyntaxError as e:
            logger.debug("Skipping unparseable syntax in %s: %s", rel_path, e)
            return

        self.imports_map[rel_path] = set()
        self.symbols_map[rel_path] = []

        for node in ast.walk(tree):
            # Imports
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.imports_map[rel_path].add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.imports_map[rel_path].add(node.module)

            # Classes
            elif isinstance(node, ast.ClassDef):
                self.symbols_map[rel_path].append(
                    SymbolDefinition(
                        name=node.name,
                        kind="class",
                        file_path=rel_path,
                        line_number=node.lineno,
                    )
                )

            # Functions & FastAPI Routes
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                route_path, http_method = self._extract_route_info(node)
                kind = "route" if route_path else "function"
                self.symbols_map[rel_path].append(
                    SymbolDefinition(
                        name=node.name,
                        kind=kind,
                        file_path=rel_path,
                        line_number=node.lineno,
                        route_path=route_path,
                        http_method=http_method,
                    )
                )

    def _analyze_frontend_file(self, file_path: Path, rel_path: str) -> None:
        try:
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError as e:
            logger.debug("Skipping unreadable frontend file %s: %s", rel_path, e)
            return

        imports: set[str] = set()
        for match in _TS_IMPORT_RE.finditer(content):
            specifier = match.group(1) or match.group(2)
            if specifier:
                imports.add(_resolve_ts_import(rel_path, specifier))
        self.imports_map[rel_path] = imports

        symbols: list[SymbolDefinition] = []
        for match in _TS_EXPORT_DECL_RE.finditer(content):
            decl_kind, sym_name = match.group(1), match.group(2)
            line_no = content.count("\n", 0, match.start()) + 1
            if decl_kind == "class":
                kind = "class"
            elif sym_name[0].isupper() and file_path.suffix in (".tsx", ".jsx"):
                kind = "component"
            else:
                kind = "function"
            symbols.append(
                SymbolDefinition(
                    name=sym_name,
                    kind=kind,
                    file_path=rel_path,
                    line_number=line_no,
                )
            )
        self.symbols_map[rel_path] = symbols

        api_calls: set[str] = set()
        for match in _TS_API_CALL_RE.finditer(content):
            api_calls.add(_normalize_api_route(match.group(1)))
        if api_calls:
            self.api_calls_map[rel_path] = api_calls

    def _extract_route_info(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str | None, str | None]:
        for deco in node.decorator_list:
            if isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute):
                method = deco.func.attr.upper()
                if method in ("GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
                    path = "/"
                    if deco.args and isinstance(deco.args[0], ast.Constant) and isinstance(deco.args[0].value, str):
                        path = deco.args[0].value
                    return path, method
        return None, None

    @staticmethod
    def _file_matches_import(target_file: str, imported_mod: str) -> bool:
        """Check whether ``imported_mod`` references ``target_file`` (Python dotted or TS path)."""
        if target_file.endswith(".py"):
            # Surrounding dots make the comparison work on whole names.
            target_mod = f".{target_file[:-3].replace('/', '.')}."
            imported = f".{imported_mod}."
            return bool(imported_mod) and (imported in target_mod or target_mod in imported)

        target_stem = _strip_source_ext(target_file)
        if target_stem.endswith("/index"):
            target_stem = target_stem[: -len("/index")]
        return imported_mod == target_stem or imported_mod.endswith(f"/{target_stem}")

    def compute_blast_radius(self, target_file_or_symbol: str) -> BlastRadiusResult:
        """Calculate direct/indirect dependents, affected routes, frontend callers, and test suites."""
        target_normalized = target_file_or_symbol.replace("\\", "/").lstrip("/")

        direct_dependents: set[str] = set()
        for file_path, imported_modules in self.imports_map.items():
            if file_path == target_normalized:
                continue
            for mod in imported_modules:
                if self._file_matches_import(target_normalized, mod):
                    direct_dependents.add(file_path)
                    break

        # Indirect dependents (one hop across imports)
        indirect_dependents: set[str] = set()
        for file_path, imported_modules in self.imports_map.items():
            if file_path in direct_dependents or file_path == target_normalized:
                continue
            for direct in direct_dependents:
                if any(self._file_matches_import(direct, mod) for mod in imported_modules):
                    indirect_dependents.add(file_path)
                    break

        # Cross-link backend FastAPI routes to TypeScript/JS frontend API callers
        impacted_backend_files = [target_normalized, *direct_dependents, *indirect_dependents]
        impacted_route_patterns: set[str] = set()
        for file_path in impacted_backend_files:
            for sym in self.symbols_map.get(file_path, []):
                if sym.kind == "route" and sym.route_path:
                    impacted_route_patterns.add(_normalize_api_route(sym.route_path))

        cross_linked_frontend: set[str] = set()
        if impacted_route_patterns:
            for fe_file, called_routes in self.api_calls_map.items():
                if fe_file == target_normalized:
                    continue
                if called_routes & impacted_route_patterns:
                    cross_linked_frontend.add(fe_file)
            # Also include TS/TSX files importing those API clients
            for file_path, imported_modules in self.imports_map.items():
                if file_path in cross_linked_frontend or file_path == target_normalized:
                    continue
                for fe_client in list(cross_linked_frontend):
                    if any(self._file_matches_import(fe_client, mod) for mod in imported_modules):
                        indirect_dependents.add(file_path)
                        break

        direct_dependents |= cross_linked_frontend - indirect_dependents
        indirect_dependents -= direct_dependents

        all_affected = direct_dependents | indirect_dependents
        affected_tests = [f for f in all_affected if "test" in f.lower() or ".spec." in f.lower()]
        affected_frontend = [f for f in all_affected if Path(f).suffix in _FRONTEND_EXTENSIONS]

        affected_routes: list[str] = []
        for file_path in [target_normalized, *all_affected]:
            for sym in self.symbols_map.get(file_path, []):
                if sym.kind == "route" and sym.route_path:
                    affected_routes.append(f"{sym.http_method} {sym.route_path} ({file_path})")

        total = len(all_affected)
        if total == 0:
            risk = "LOW"
        elif total <= 3:
            risk = "MEDIUM"
        else:
            risk = "HIGH"

        return BlastRadiusResult(
            target=target_file_or_symbol,
            risk_tier=risk,
            direct_dependents=sorted(direct_dependents),
            indirect_dependents=sorted(indirect_dependents),
            affected_routes=sorted(set(affected_routes)),
            affected_tests=sorted(affected_tests),
            affected_frontend_files=sorted(affected_frontend),
            total_affected_files=total,
        )
