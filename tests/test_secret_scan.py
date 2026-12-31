from __future__ import annotations

from pathlib import Path
from typing import Any

from nexus.brownfield.auditor import CodebaseAuditor

SECRET = "sk-" + "a1b2c3d4" * 4
AI_CALL = "client = GeminiClient()\n"


def _audit(root: Any, files: Any) -> Any:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    report = CodebaseAuditor(root).run_audit()
    return report, sorted((f.category, f.file_path, f.line_number) for f in report.findings)


def test_secrets_below_an_ai_call_are_found(tmp_path: Path) -> None:
    text = f"import x\n{AI_CALL}a = 1\nK = '{SECRET}'\n{AI_CALL}L = '{SECRET}'\n"
    report, found = _audit(tmp_path, {"app.py": text})
    assert found == [
        ("MISSING_GUARDRAIL", "app.py", 2),
        ("SECRET_LEAK", "app.py", 4),
        ("SECRET_LEAK", "app.py", 6),
    ]
    assert report.health_score == 100 - 2 * 25 - 10
    leak = next(f for f in report.findings if f.category == "SECRET_LEAK")
    assert (leak.severity, leak.description, leak.remediation) == (
        "CRITICAL",
        "Exposed credential or private API token detected.",
        "Move secret to environment variable or Secret Manager.",
    )


def test_one_guardrail_finding_per_file(tmp_path: Path) -> None:
    report, found = _audit(tmp_path, {"a.py": AI_CALL * 3, "b.py": AI_CALL * 2, "c.py": AI_CALL + "guardrail = 1\n"})
    assert found == [("MISSING_GUARDRAIL", "a.py", 1), ("MISSING_GUARDRAIL", "b.py", 1)]


def test_env_files_are_scanned_and_counted(tmp_path: Path) -> None:
    env = f"DEBUG=1\nAPI_KEY={SECRET}\n"
    names = [".env", ".env.local", "services/api/.env", "services/api/.env.production"]
    report, found = _audit(tmp_path, {name: env for name in names})
    assert found == sorted(("SECRET_LEAK", name, 2) for name in names)
    assert report.total_files == 4 and report.health_score == 0


def test_clean_env_file_gives_no_finding(tmp_path: Path) -> None:
    report, found = _audit(tmp_path, {".env": "DEBUG=1\n", "main.py": "x = 1\n"})
    assert found == [] and report.total_files == 2 and report.health_score == 100


def test_other_hidden_files_and_folders_stay_skipped(tmp_path: Path) -> None:
    env = f"API_KEY={SECRET}\n"
    skipped = [
        ".envrc", ".secrets.json", ".settings.py", ".git/.env", ".hidden/sub/.env.local", ".env.d/config.py",
        "node_modules/pkg/.env", "venv/.env", ".venv/.env", "dist/.env.local", "web/node_modules/.env", "__pycache__/.env",
    ]  # fmt: skip
    report, found = _audit(tmp_path, {**{name: env for name in skipped}, "main.py": "x = 1\n"})
    assert found == [] and report.total_files == 1 and report.health_score == 100
