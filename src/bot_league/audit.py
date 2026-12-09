"""Audit statique d'un bot, exécuté chez le participant.

Le code d'un bot ne nous parvient **jamais** : l'audit tourne là où le bot vit,
et l'organisateur ne reçoit que le verdict et l'empreinte du code. Ce que ce
module fait, c'est la partie mécanique — repérer ce qui est interdit — pour que
la relecture par un LLM (ou par un humain) porte sur le reste : l'intention, la
lisibilité, les contournements.

Un scanner statique se contourne (`importlib`, `getattr`). Sa valeur est de
rattraper les erreurs honnêtes avant la soumission, pas de servir de bac à sable.
La barrière réelle reste le sandbox d'exécution.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
from dataclasses import dataclass, field
from pathlib import Path

# Ce qu'on refuse, et pourquoi, en une ligne par règle.
RULES = {
    "network": "aucun accès réseau : socket, urllib, http, requests, httpx…",
    "process": "aucun processus externe : subprocess, os.system, os.exec, pty",
    "native": "pas de code natif : ctypes, cffi",
    "dynamic": "pas de code construit à l'exécution : exec, eval, compile, marshal",
    "path": "chemin absolu ou remontée `..` codé en dur",
    "parse": "fichier illisible : le code doit être du Python lisible",
}

NETWORK_MODULES = {
    "socket",
    "ssl",
    "urllib",
    "http",
    "requests",
    "httpx",
    "aiohttp",
    "ftplib",
    "smtplib",
    "telnetlib",
    "websocket",
    "websockets",
    "paramiko",
    "boto3",
}
PROCESS_MODULES = {"subprocess", "multiprocessing", "pty", "signal", "os"}
NATIVE_MODULES = {"ctypes", "cffi"}
DYNAMIC_CALLS = {"exec", "eval", "compile", "__import__"}
DYNAMIC_MODULES = {"marshal", "importlib"}


@dataclass
class Finding:
    file: str
    line: int
    rule: str
    detail: str

    def as_dict(self) -> dict:
        return {
            "file": self.file,
            "line": self.line,
            "rule": self.rule,
            "detail": self.detail,
        }


@dataclass
class Report:
    module: str
    files: list[str] = field(default_factory=list)
    code_sha256: str = ""
    findings: list[Finding] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        """``clean`` quand rien de mécanique ne dépasse, sinon ``review``."""
        return "clean" if not self.findings else "review"

    def as_dict(self) -> dict:
        return {
            "module": self.module,
            "verdict": self.verdict,
            "code_sha256": self.code_sha256,
            "files": list(self.files),
            "findings": [finding.as_dict() for finding in self.findings],
            "rules": dict(RULES),
        }


def _package_files(module: str) -> tuple[Path, list[Path]]:
    """The bot's own files: its package directory, or the single module."""
    spec = importlib.util.find_spec(module.split(":")[0])
    if spec is None or spec.origin is None:
        raise SystemExit(f"module not found: {module}")
    origin = Path(spec.origin).resolve()
    # The bot's own directory, not the distribution it happens to live in: a
    # bot bundled inside a larger package must not drag the whole package into
    # the audit.
    root = origin.parent
    files = sorted(
        path for path in root.rglob("*.py") if ".venv" not in path.parts
    ) or [origin]
    return root, files


def _digest(root: Path, files: list[Path]) -> str:
    """One hash over the code, so the verdict can be tied to a submission."""
    digest = hashlib.sha256()
    for path in files:
        digest.update(str(path.relative_to(root)).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _scan_file(path: Path, root: Path, findings: list[Finding]) -> None:
    source = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        findings.append(Finding(str(path.relative_to(root)), exc.lineno or 0, "parse", exc.msg))
        return
    relative = str(path.relative_to(root))

    def add(node: ast.AST, rule: str, detail: str) -> None:
        findings.append(Finding(relative, getattr(node, "lineno", 0), rule, detail))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _check_module(node, alias.name, add)
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                _check_module(node, node.module, add)
        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name in DYNAMIC_CALLS:
                add(node, "dynamic", f"{name}() construit du code à l'exécution")
            elif name in {"os.system", "os.popen"} or name.startswith(("os.exec", "os.spawn")):
                add(node, "process", f"{name}() lance un programme")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if "://" in value:
                continue  # une URL dans un message n'est pas un appel
            if _looks_like_path(value):
                add(node, "path", f"chemin en dur : {value[:60]}")


def _looks_like_path(value: str) -> bool:
    """A filesystem path, not a lone slash or a format string."""
    if value.startswith("~/"):
        return True
    return value.startswith("/") and len(value) > 3 and value.count("/") >= 2


def _check_module(node: ast.AST, name: str, add) -> None:
    head = name.split(".")[0]
    if head in NETWORK_MODULES:
        add(node, "network", f"import {name}")
    elif head in PROCESS_MODULES and head != "os":
        add(node, "process", f"import {name}")
    elif head in NATIVE_MODULES:
        add(node, "native", f"import {name}")
    elif head in DYNAMIC_MODULES:
        add(node, "dynamic", f"import {name}")
    elif head == "os":
        # `os` is everywhere; only the process-spawning helpers matter, and they
        # are caught at the call site.
        return


def _call_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        parts = []
        node: ast.AST = func
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def audit(module: str) -> Report:
    """Scan a bot's own files and return the verdict."""
    root, files = _package_files(module)
    report = Report(module=module, files=[str(path.relative_to(root)) for path in files])
    report.code_sha256 = _digest(root, files)
    for path in files:
        _scan_file(path, root, report.findings)
    return report


def write_report(report: Report, out: Path) -> None:
    import json

    out.write_text(json.dumps(report.as_dict(), indent=2, ensure_ascii=False) + "\n")
