"""Integration-test report (JSON + Markdown)."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..runtime.clock import fmt_dual, now_ms

log = logging.getLogger("mxbot.integration")

ICON = {"PASS": "✅", "FAIL": "❌", "WARN": "⚠️", "INFO": "ℹ️", "SKIP": "⏭️"}


@dataclass
class Check:
    section: str
    name: str
    status: str            # PASS FAIL WARN INFO SKIP
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    ts_ms: int = field(default_factory=now_ms)


@dataclass
class Report:
    title: str = "MILLION-X demo integration test"
    started_ms: int = field(default_factory=now_ms)
    finished_ms: Optional[int] = None
    options: dict[str, Any] = field(default_factory=dict)
    checks: list[Check] = field(default_factory=list)
    aborted: str = ""

    def add(self, section: str, name: str, status: str, detail: str = "", **data: Any) -> Check:
        c = Check(section, name, status, detail, data)
        self.checks.append(c)
        log.log(logging.WARNING if status in ("FAIL", "WARN") else logging.INFO,
                "%s [%s] %s: %s %s", ICON.get(status, ""), section, name, status, detail)
        return c

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for c in self.checks:
            out[c.status] = out.get(c.status, 0) + 1
        return out

    @property
    def ok(self) -> bool:
        return not self.aborted and not any(c.status == "FAIL" for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {"title": self.title, "started_ms": self.started_ms, "finished_ms": self.finished_ms,
                "options": self.options, "aborted": self.aborted, "counts": self.counts(), "ok": self.ok,
                "checks": [asdict(c) for c in self.checks]}

    def to_markdown(self) -> str:
        lines = [f"# {self.title}", "",
                 f"- Početak: {fmt_dual(self.started_ms)}",
                 f"- Kraj: {fmt_dual(self.finished_ms) if self.finished_ms else '-'}",
                 f"- Opcije: `{json.dumps(self.options, ensure_ascii=False)}`",
                 f"- Rezultat: {'USPJEH' if self.ok else 'IMA GREŠAKA'} {self.counts()}"]
        if self.aborted:
            lines.append(f"- **Prekinuto:** {self.aborted}")
        section = None
        for c in self.checks:
            if c.section != section:
                section = c.section
                lines += ["", f"## {section}", "", "| | Provjera | Rezultat | Detalji |", "|---|---|---|---|"]
            detail = c.detail.replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {ICON.get(c.status, '')} | {c.name} | {c.status} | {detail} |")
        return "\n".join(lines) + "\n"

    def short_summary(self) -> str:
        fails = [f"{c.section}/{c.name}: {c.detail}" for c in self.checks if c.status == "FAIL"]
        head = f"Integracijski test: {'USPJEH' if self.ok else 'IMA GREŠAKA'} {self.counts()}"
        if self.aborted:
            head += f"\nPrekinuto: {self.aborted}"
        return head + ("\n" + "\n".join(fails[:10]) if fails else "")

    def save(self, report_dir: str | Path) -> tuple[Path, Path]:
        d = Path(report_dir)
        d.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(self.started_ms / 1000))
        j, m = d / f"integration-{stamp}.json", d / f"integration-{stamp}.md"
        j.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        m.write_text(self.to_markdown(), encoding="utf-8")
        return j, m
