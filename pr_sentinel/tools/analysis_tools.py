"""Deterministic static analysis, secret scanning, risk & config checks."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

_PLACEHOLDER_MARKERS = (
    "your-",
    "your_",
    "changeme",
    "change-me",
    "example",
    "placeholder",
    "dummy",
    "sample",
    "replace_me",
    "todo",
    "<your",
    "xxxx",
    "****",
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Token", re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"
    )),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("Stripe Live Key", re.compile(r"\b(?:sk|rk)_live_[0-9a-zA-Z]{20,}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----")),
    (
        "Database URI with Password",
        re.compile(r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/]+:[^@\s]+@[^\s]+"),
    ),
)

_CREDENTIAL_ASSIGN_RE = re.compile(
    r"""(?i)\b(password|passwd|pwd|secret|jwt_secret|api_key|apikey|"""
    r"""access_token|private_key|auth_secret|signing_key)\b\s*[:=]\s*["']([^"'\r\n]{8,})["']"""
)
_HIGH_ENTROPY_ASSIGN_RE = re.compile(
    r"""(?i)\b(\w*(?:secret|token|key|password|credential)\w*)\b\s*[:=]\s*"""
    r"""["']([A-Za-z0-9+/=_\-]{20,})["']"""
)

_SENSITIVE_PATH_PARTS = (
    ".github/workflows",
    "dockerfile",
    "auth",
    "security",
    "crypto",
    "secret",
    "token",
    "permission",
    "migration",
    "sql",
    "pyproject.toml",
    "package.json",
    "requirements",
)

_CODE_EXTENSIONS = (
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".java", ".rs", ".rb", ".php", ".cs",
)
_TEST_MARKERS = ("test_", "_test.", ".test.", ".spec.", "/tests/", "\\tests\\", "/__tests__/")

_CODE_SMELL_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("high", "Dynamic code execution (eval/exec)", re.compile(r"\b(?:eval|exec)\s*\(")),
    ("high", "Unsafe pickle deserialization", re.compile(r"\bpickle\.loads?\s*\(")),
    ("high", "Subprocess with shell=True", re.compile(r"shell\s*=\s*True")),
    ("high", "TLS verification disabled (verify=False)", re.compile(r"verify\s*=\s*False")),
    (
        "high",
        "Potential SQL string interpolation",
        re.compile(r"""(?i)(?:f["']|["'].*%\s*|["']\s*\+).*?\b(?:SELECT|INSERT|UPDATE|DELETE)\b"""),
    ),
    ("medium", "XSS risk via dangerouslySetInnerHTML", re.compile(r"dangerouslySetInnerHTML")),
    ("medium", "Bare except clause swallows all errors", re.compile(r"^\s*except\s*:")),
    (
        "medium",
        "Mutable default argument in function definition",
        re.compile(r"def\s+\w+\([^)]*=\s*(?:\[\]|\{\})"),
    ),
    (
        "low",
        "Debug print/console statement left in code",
        re.compile(r"^\s*(?:print|console\.log)\s*\("),
    ),
)


def _shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts = Counter(text)
    length = len(text)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _redact(value: str) -> str:
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}...{value[-4:]}"


def _is_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


def _extract_added_lines(diff_text: str) -> list[tuple[str | None, str]]:
    """Extract added lines with optional [L<n>] label from raw or annotated diffs."""
    results: list[tuple[str | None, str]] = []
    for raw_line in diff_text.splitlines():
        match = re.match(r"^\[(L\d+)\]\s+\+(.*)$", raw_line)
        if match:
            results.append((match.group(1), match.group(2)))
        elif raw_line.startswith("+") and not raw_line.startswith("+++"):
            results.append((None, raw_line[1:]))
    return results


def scan_secrets(diff_text: str) -> dict[str, Any]:
    """Scan added diff lines for hardcoded secrets, API keys, private keys, and DB credentials.

    Only inspects added lines and automatically redacts matched secret values.

    Args:
        diff_text: Raw or [L<n>]-annotated unified diff text.

    Returns:
        Dictionary with 'findings_count' and redacted 'findings' list.
    """
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str | None, str]] = set()
    matched_values: set[tuple[str | None, str]] = set()

    for line_ref, code_line in _extract_added_lines(diff_text):
        for label, pattern in _SECRET_PATTERNS:
            for match in pattern.finditer(code_line):
                val = match.group(0)
                if _is_placeholder(val):
                    continue
                key = (line_ref, label)
                if key not in seen:
                    seen.add(key)
                    matched_values.add((line_ref, val))
                    findings.append(
                        {
                            "severity": "critical",
                            "type": label,
                            "line": line_ref,
                            "redacted_match": _redact(val),
                        }
                    )

        for match in _CREDENTIAL_ASSIGN_RE.finditer(code_line):
            var_name, value = match.group(1), match.group(2)
            if _is_placeholder(value) or value.startswith("$"):
                continue
            if (line_ref, value) in matched_values:
                continue
            key = (line_ref, f"Hardcoded {var_name}")
            if key not in seen:
                seen.add(key)
                matched_values.add((line_ref, value))
                findings.append(
                    {
                        "severity": "high",
                        "type": f"Hardcoded credential ({var_name})",
                        "line": line_ref,
                        "redacted_match": _redact(value),
                    }
                )

        for match in _HIGH_ENTROPY_ASSIGN_RE.finditer(code_line):
            var_name, value = match.group(1), match.group(2)
            if _is_placeholder(value) or _shannon_entropy(value) < 4.2:
                continue
            if (line_ref, value) in matched_values:
                continue
            key = (line_ref, f"High-entropy {var_name}")
            if key not in seen:
                seen.add(key)
                matched_values.add((line_ref, value))
                findings.append(
                    {
                        "severity": "high",
                        "type": f"High-entropy secret candidate ({var_name})",
                        "line": line_ref,
                        "redacted_match": _redact(value),
                    }
                )

    return {
        "status": "ok",
        "findings_count": len(findings),
        "findings": findings,
    }


def analyze_pr_risk(files: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute PR risk level, missing-test warnings, sensitive paths, and code smells.

    Args:
        files: List of file dictionaries (with 'filename', 'additions', 'deletions',
               and optional 'annotated_patch' or 'patch').

    Returns:
        Dictionary summarizing risk_level ('low'|'medium'|'high'), churn stats,
        sensitive_paths, missing_tests flag, and static smell_hits.
    """
    total_additions = 0
    total_deletions = 0
    sensitive_paths: list[str] = []
    large_files: list[str] = []
    smell_hits: list[dict[str, Any]] = []
    has_code_changes = False
    has_test_changes = False

    for file_info in files:
        filename = str(file_info.get("filename", ""))
        lowered = filename.lower().replace("\\", "/")
        additions = int(file_info.get("additions", 0) or 0)
        deletions = int(file_info.get("deletions", 0) or 0)
        total_additions += additions
        total_deletions += deletions

        if additions + deletions > 300:
            large_files.append(filename)

        if any(part in lowered for part in _SENSITIVE_PATH_PARTS):
            sensitive_paths.append(filename)

        if any(marker in lowered for marker in _TEST_MARKERS):
            has_test_changes = True
        elif lowered.endswith(_CODE_EXTENSIONS):
            has_code_changes = True

        patch_text = str(file_info.get("annotated_patch") or file_info.get("patch") or "")
        for line_ref, code_line in _extract_added_lines(patch_text):
            for severity, desc, pattern in _CODE_SMELL_PATTERNS:
                if pattern.search(code_line):
                    smell_hits.append(
                        {
                            "file": filename,
                            "line": line_ref,
                            "severity": severity,
                            "issue": desc,
                            "snippet": code_line.strip()[:120],
                        }
                    )

    total_churn = total_additions + total_deletions
    missing_tests = has_code_changes and not has_test_changes
    high_smells = sum(1 for hit in smell_hits if hit["severity"] == "high")

    risk_score = 0
    if total_churn > 800 or len(files) > 20:
        risk_score += 2
    elif total_churn > 300 or len(files) > 10:
        risk_score += 1
    if sensitive_paths:
        risk_score += 2
    if high_smells > 0:
        risk_score += 2
    if missing_tests:
        risk_score += 1

    risk_level = "high" if risk_score >= 4 else ("medium" if risk_score >= 2 else "low")

    return {
        "status": "ok",
        "risk_level": risk_level,
        "total_files": len(files),
        "total_additions": total_additions,
        "total_deletions": total_deletions,
        "total_churn": total_churn,
        "large_files": large_files,
        "sensitive_paths": sensitive_paths,
        "missing_tests": missing_tests,
        "smell_hits": smell_hits[:30],
    }


def check_config_and_deps(file_path: str, content: str) -> dict[str, Any]:
    """Audit Dockerfiles, GitHub Actions workflows, and dependency manifests for risks.

    Args:
        file_path: Repository path of the file being inspected.
        content: Full text content of the file.

    Returns:
        Dictionary with 'findings_count' and 'findings' list.
    """
    lowered = file_path.lower().replace("\\", "/")
    findings: list[dict[str, str]] = []

    if lowered.endswith("dockerfile") or "/dockerfile" in lowered:
        if re.search(r"(?i)^FROM\s+\S+:latest\b", content, re.MULTILINE):
            findings.append(
                {
                    "severity": "medium",
                    "issue": "Base image uses mutable ':latest' tag; pin a specific version.",
                }
            )
        if not re.search(r"(?i)^USER\s+(?!root\b)\S+", content, re.MULTILINE):
            findings.append(
                {
                    "severity": "medium",
                    "issue": "No non-root USER instruction found in Dockerfile.",
                }
            )
        if re.search(r"curl\s+[^|\n]+\|\s*(?:ba)?sh", content):
            findings.append(
                {
                    "severity": "high",
                    "issue": "Piping remote script directly to shell (curl | sh).",
                }
            )

    if ".github/workflows/" in lowered and lowered.endswith((".yml", ".yaml")):
        if "pull_request_target" in content and "github.event.pull_request.head" in content:
            findings.append(
                {
                    "severity": "critical",
                    "issue": (
                        "pull_request_target with PR head checkout can expose "
                        "repo secrets to forks."
                    ),
                }
            )
        if re.search(r"permissions\s*:\s*write-all", content):
            findings.append(
                {
                    "severity": "high",
                    "issue": "Overly broad 'permissions: write-all'; apply least privilege.",
                }
            )
        for match in re.finditer(r"uses:\s*([^\s#]+@(?:main|master))\b", content):
            findings.append(
                {
                    "severity": "medium",
                    "issue": (
                        f"Action pinned to mutable branch ({match.group(1)}); "
                        "pin a tag or SHA."
                    ),
                }
            )

    if lowered.endswith(("requirements.txt", "pyproject.toml", "package.json")) and re.search(
        r"""["']\*["']|:\s*["']latest["']""", content
    ):
        findings.append(
            {
                "severity": "medium",
                "issue": "Unpinned wildcard ('*') or 'latest' dependency version detected.",
            }
        )

    return {
        "status": "ok",
        "file": file_path,
        "findings_count": len(findings),
        "findings": findings,
    }
