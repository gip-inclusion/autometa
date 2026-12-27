"""What the audit says of the version of a report now shown: read or not, wrong or doubtful, and what an admin approved."""

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from web import audit_marks
from web.audit import SERIOUS
from web.db import get_db
from web.helpers import format_date, to_local
from web.models import AuditFinding, AuditFindingReport, AuditReportRead, AuditSend
from web.stores.records import Report


def one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class Mark:
    """`errors` are serious and checked, `warnings` serious and not, `lesser` the rest; `corrections` are the approved ones."""

    read_at: datetime | None = None
    errors: int = 0
    corrections: tuple[str, ...] = ()
    # The errors whose proposed correction no admin has approved yet.
    waiting: int = 0
    warnings: int = 0
    lesser: int = 0
    # The figures nobody could trace; None for one whose quote is not in the report.
    untraced: tuple[str | None, ...] = ()
    earlier_errors: int = 0
    earlier_is_previous: bool = True

    @property
    def headline(self) -> str:
        found = "une erreur" if self.errors == 1 else f"{self.errors} erreurs"
        return (
            f"L'audit a relevé {found} dans ce rapport. Le texte ci-dessous n'a pas été corrigé." if self.errors else ""
        )

    @property
    def pending(self) -> str:
        """That corrections wait for an admin, without their text."""
        if not self.waiting:
            return ""
        if not self.corrections:
            return "Correction en cours de validation." if self.waiting == 1 else "Corrections en cours de validation."
        return (
            "Une autre correction est en cours de validation."
            if self.waiting == 1
            else f"{self.waiting} autres corrections sont en cours de validation."
        )

    @property
    def warning(self) -> str:
        if not self.warnings:
            return ""
        points = "un point" if self.warnings == 1 else f"{self.warnings} points"
        unchecked = "sans l'avoir vérifié" if self.warnings == 1 else "sans les avoir vérifiés"
        return f"L'audit a {'aussi ' if self.errors else ''}signalé {points} de ce rapport, {unchecked}."

    @property
    def quoted(self) -> str:
        """The first figures nobody could trace, then how many are left; empty when none can be quoted."""
        shown = [f"«\u00a0{figure}\u00a0»" for figure in self.untraced if figure][:5]
        rest = len(self.untraced) - len(shown)
        others = f" et {rest} autre{'s' if rest > 1 else ''}" if rest else ""
        return f" : {', '.join(shown)}{others}" if shown else ""

    @property
    def gaps(self) -> str:
        if not self.untraced:
            return ""
        missing = (
            "1 chiffre n'a pas été retrouvé"
            if len(self.untraced) == 1
            else f"{len(self.untraced)} chiffres n'ont pas été retrouvés"
        )
        return f"{missing} dans les données de la conversation{self.quoted}."

    @property
    def reading(self) -> str:
        """Whether this version was read, unless a banner says so, then what was noted beside any serious error."""
        points = ""
        if self.lesser:
            noted = "1 point de moindre importance a été noté"
            points = f"{self.lesser} points de moindre importance ont été notés." if self.lesser > 1 else f"{noted}."
        return " ".join(filter(None, [self.outcome, points, self.gaps]))

    @property
    def outcome(self) -> str:
        if self.errors or self.warnings:
            return ""
        if self.read_at:
            found = "aucune erreur grave relevée" if self.lesser else "aucune erreur relevée dans le contenu"
            return f"Audité le {format_date(to_local(self.read_at))} : {found}."
        if not self.earlier_errors:
            return "Non audité."
        found = "Une erreur avait été relevée"
        if self.earlier_errors > 1:
            found = f"{self.earlier_errors} erreurs avaient été relevées"
        where = "la précédente" if self.earlier_is_previous else "une version précédente"
        return f"Cette version n'a pas été auditée. {found} dans {where}."


def marks(reports: Iterable[Report]) -> dict[int, Mark]:
    """The mark of the version shown of each report."""
    reports = list(reports)
    ids = [report.id for report in reports]
    with get_db() as session:
        reads = defaultdict(dict)
        for report_id, version, read_at, untraced in session.execute(
            select(
                AuditReportRead.report_id,
                AuditReportRead.report_version,
                AuditReportRead.read_at,
                AuditReportRead.untraced,
            ).where(AuditReportRead.report_id.in_(ids), AuditReportRead.read_at.is_not(None))
        ):
            reads[report_id][version] = (read_at, tuple(untraced))
        errors, warnings, lesser = defaultdict(list), defaultdict(int), defaultdict(int)
        for report_id, version, severity, verification, proposed, told, sent in session.execute(
            select(
                AuditFindingReport.report_id,
                AuditFindingReport.report_version,
                AuditFinding.severity,
                AuditFinding.verification,
                AuditFinding.correction,
                AuditFinding.told_correction,
                AuditSend.status,
            )
            .join(AuditFinding, AuditFinding.id == AuditFindingReport.finding_id)
            .outerjoin(AuditSend, AuditSend.id == AuditFinding.send_id)
            .where(AuditFindingReport.report_id.in_(ids), *audit_marks.MARKING)
            .order_by(AuditFinding.message_id, AuditFinding.id)
        ):
            place = (report_id, version)
            if severity not in SERIOUS:
                lesser[place] += 1
            elif verification == "unverified":
                warnings[place] += 1
            else:
                # Why: the page is open to everyone signed in; a correction shows once an admin has approved and sent it.
                approved = sent == "sent"
                errors[place].append((told if approved else None, bool(proposed) and not approved))
    result = {}
    for report in reports:
        place = (report.id, report.version)
        read_at, untraced = reads[report.id].get(report.version, (None, ()))
        earlier = max((version for version in reads[report.id] if version < report.version), default=0)
        result[report.id] = Mark(
            read_at=read_at,
            errors=len(errors[place]),
            corrections=tuple(told for told, _ in errors[place] if told),
            waiting=sum(waits for _, waits in errors[place]),
            warnings=warnings[place],
            lesser=lesser[place],
            untraced=untraced,
            earlier_errors=len(errors[report.id, earlier]),
            earlier_is_previous=earlier == report.version - 1,
        )
    return result


def with_note(content: str, mark: Mark) -> str:
    """The text of a report that leaves Autometa, headed by the serious findings of the audit, after any YAML header."""
    if not (mark.errors or mark.warnings):
        return content
    listed = "\n".join(f"- {one_line(correction)}" for correction in mark.corrections)
    headline = f"**{mark.headline}**" if mark.headline else ""
    note = "\n\n".join(filter(None, [headline, listed, mark.pending, mark.warning, mark.gaps]))
    header = re.match(r"---\r?\n.*?\n---\r?\n", content, re.DOTALL)
    start = header.end() if header else 0
    return f"{content[:start]}{note}\n\n---\n\n{content[start:].lstrip()}"


def agent_label(mark: Mark) -> str:
    """The mark of a report in a list the agent reads; empty for a report with no serious finding."""
    # Why: told that a report was not audited, the agent drops right results; only what the audit found is said.
    if mark.errors:
        return "erreur relevée par l'audit, texte non corrigé : lire avec --show avant de reprendre"
    return "point signalé par l'audit, non vérifié : revérifier la méthode avant de reprendre" if mark.warnings else ""


def agent_note(mark: Mark) -> str:
    """What the agent reads before a report the audit found something in, corrections approved by an admin included."""
    lines = []
    if mark.errors:
        found = "une erreur" if mark.errors == 1 else f"{mark.errors} erreurs"
        lines += [f"L'audit a relevé {found} dans ce rapport ; le texte n'est pas corrigé."]
        lines += [f"Correction de l'audit : {one_line(correction)}" for correction in mark.corrections]
        if waiting := mark.errors - len(mark.corrections):
            which = "Erreur" if waiting == 1 else f"{waiting} erreurs"
            lines += [
                f"{which} sans correction validée : recalculer les chiffres sur la source avant de les reprendre."
            ]
    if mark.warnings:
        points = "un point" if mark.warnings == 1 else f"{mark.warnings} points"
        lines += [
            f"L'audit a signalé {points}, sans vérification : revérifier la méthode avant de reprendre le rapport."
        ]
    if mark.lesser:
        lines += [f"L'audit a noté {mark.lesser} point{'s' if mark.lesser > 1 else ''} de moindre importance."]
    if mark.untraced:
        s = "s" if len(mark.untraced) > 1 else ""
        lines += [
            f"{len(mark.untraced)} chiffre{s} non retrouvé{s} dans la conversation d'origine{mark.quoted}. "
            "Recalculer avant de reprendre."
        ]
    return "\n".join(lines)
