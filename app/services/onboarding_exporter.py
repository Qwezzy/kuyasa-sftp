"""
app/services/onboarding_exporter.py — H2H onboarding sheet export (PDF + XLSX).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from io import BytesIO

from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.lib import colors
from sqlalchemy.orm import Session

from app.models.models import H2HProfile, SystemConfig
from app.services.key_store import KeyStore

MANDATORY_FIELDS = [
    "customer_project_name",
    "h2h_user_id",
    "egress_ip_test",
    "egress_ip_prod",
    "ssh_public_key",
    "designated_person",
    "project_manager",
    "tech_contact_connectivity",
    "distribution_list_email",
]


class MissingOnboardingFieldsError(Exception):
    def __init__(self, missing: list[str]) -> None:
        self.missing = missing
        super().__init__(
            f"Missing mandatory onboarding fields: {', '.join(sorted(missing))}"
        )


@dataclass
class OnboardingExportResult:
    pdf_bytes: bytes
    xlsx_bytes: bytes


class OnboardingExporter:
    def __init__(self, db: Session, passphrase: str | None = None) -> None:
        self._db = db
        self._passphrase = passphrase

    def export(self, profile_id: str) -> OnboardingExportResult:
        profile = (
            self._db.query(H2HProfile).filter(H2HProfile.id == profile_id).first()
        )
        if profile is None:
            raise ValueError(f"H2HProfile not found: {profile_id!r}")

        context = self._build_context(profile)
        missing = self._validate_completeness(context)
        if missing:
            raise MissingOnboardingFieldsError(missing)

        pdf_bytes = self._render_pdf(context)
        xlsx_bytes = self._render_xlsx(context)
        return OnboardingExportResult(pdf_bytes=pdf_bytes, xlsx_bytes=xlsx_bytes)

    def _load_config_value(self, key: str) -> str | None:
        row = (
            self._db.query(SystemConfig).filter(SystemConfig.key == key).first()
        )
        if row is None or not row.value:
            return None
        try:
            decoded = json.loads(row.value)
            return str(decoded) if decoded is not None else None
        except (json.JSONDecodeError, ValueError):
            return row.value

    def _build_context(self, profile: H2HProfile) -> dict[str, str | None]:
        key_store = KeyStore(self._db, self._passphrase)
        ssh_public_key = key_store.export_public_key(profile.id)

        return {
            "customer_project_name": f"{profile.bank_name} H2H",
            "customer_id": self._load_config_value("customer_id"),
            "h2h_user_id": profile.h2h_user_id,
            "egress_ip_test": self._load_config_value("egress_ips_test"),
            "egress_ip_prod": self._load_config_value("egress_ips_prod"),
            "server_os": "Windows",
            "sending_channel": "Public",
            "receiving_channel": "Public",
            "transport_protocol": f"SFTP ({profile.transfer_mode.value})",
            "encryption": "PGP (bank provides PGP public key)",
            "compression": "GZIP" if profile.compression else "None",
            "ssh_public_key": ssh_public_key,
            "designated_person": self._load_config_value("contact_designated"),
            "project_manager": self._load_config_value("contact_pm"),
            "tech_contact_connectivity": self._load_config_value(
                "contact_connectivity"
            ),
            "tech_contact_development": self._load_config_value("contact_dev"),
            "tech_contact_test_analyst": self._load_config_value("contact_test"),
            "distribution_list_email": self._load_config_value(
                "distribution_email"
            ),
            "max_transactions_per_file": self._load_config_value(
                "max_transactions_per_file"
            ),
            "file_frequency": self._load_config_value("file_frequency"),
            "hostname": profile.hostname,
            "port": str(profile.port),
            "remote_push_dir": profile.remote_push_dir,
            "remote_pull_dir": profile.remote_pull_dir,
        }

    def _validate_completeness(self, context: dict[str, str | None]) -> list[str]:
        return [
            field
            for field in MANDATORY_FIELDS
            if not context.get(field) or not str(context[field]).strip()
        ]

    def _render_pdf(self, context: dict[str, str | None]) -> bytes:
        buffer = BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=A4)
        styles = getSampleStyleSheet()
        story = [
            Paragraph("H2H Onboarding Information Sheet", styles["Title"]),
            Spacer(1, 12),
        ]

        sections = [
            ("Customer / Project", [
                ("Project Name", context["customer_project_name"]),
                ("Customer ID", context.get("customer_id")),
                ("H2H User ID", context["h2h_user_id"]),
            ]),
            ("Network & Transport", [
                ("Egress IP (Test)", context["egress_ip_test"]),
                ("Egress IP (Prod)", context["egress_ip_prod"]),
                ("Hostname", context.get("hostname")),
                ("Port", context.get("port")),
                ("Transport", context.get("transport_protocol")),
                ("Compression", context.get("compression")),
            ]),
            ("SSH Public Key", [
                ("Public Key", context["ssh_public_key"]),
            ]),
            ("Contacts", [
                ("Designated Person", context["designated_person"]),
                ("Project Manager", context["project_manager"]),
                ("Connectivity Contact", context["tech_contact_connectivity"]),
                ("Distribution Email", context["distribution_list_email"]),
            ]),
        ]

        for title, rows in sections:
            story.append(Paragraph(title, styles["Heading2"]))
            table_data = [["Field", "Value"]] + [
                [label, value or ""] for label, value in rows
            ]
            table = Table(table_data, colWidths=[180, 320])
            table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ]
                )
            )
            story.append(table)
            story.append(Spacer(1, 10))

        doc.build(story)
        return buffer.getvalue()

    def _render_xlsx(self, context: dict[str, str | None]) -> bytes:
        wb = Workbook()
        ws = wb.active
        ws.title = "H2H Onboarding"
        ws.append(["Field", "Value"])
        for key, value in context.items():
            if value is not None:
                ws.append([key, str(value)])

        buffer = BytesIO()
        wb.save(buffer)
        return buffer.getvalue()