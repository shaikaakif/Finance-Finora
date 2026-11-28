"""File generation: safe paths, valid formats, real data."""

from __future__ import annotations

from datetime import date

from app import files
from app.dates import month_period


def _seed(db):
    cash = int(db.get_account("Cash")["id"])
    db.add_transaction("expense", "250", "Groceries", cash,
                       int(db.get_category("Groceries")["id"]), occurred_on=date(2026, 11, 2))
    db.add_transaction("income", "5000", "Client work", cash,
                       int(db.get_category("Freelance")["id"]), occurred_on=date(2026, 11, 3))


def test_pdf_report_and_other_formats(config, db):
    _seed(db)
    period = month_period(2026, 11)
    expected = {"pdf": b"%PDF", "csv": b"", "xlsx": b"PK", "docx": b"PK", "md": b"", "txt": b""}
    for fmt, magic in expected.items():
        result = files.generate(db, config, fmt, "report", period)
        assert result.path.exists()
        assert result.path.stat().st_size > 200
        assert result.path.resolve().is_relative_to(config.output_dir.resolve())
        if magic:
            assert result.path.read_bytes()[:4].startswith(magic)
    csv = files.generate(db, config, "csv", "transactions", period)
    text = csv.path.read_text(encoding="utf-8-sig")
    assert "Groceries" in text and "Client work" in text


def test_pdf_style_variants(config, db):
    _seed(db)
    period = month_period(2026, 11)
    for style in ("color", "tables", "minimal"):
        result = files.generate(db, config, "pdf", "report", period, style)
        assert result.path.read_bytes()[:4] == b"%PDF"


def test_transaction_exports_are_real(config, db):
    _seed(db)
    period = month_period(2026, 11)
    for fmt in ("pdf", "xlsx", "docx"):
        result = files.generate(db, config, fmt, "transactions", period)
        assert result.path.exists()
        assert result.path.stat().st_size > 500


def test_output_names_are_unique(config, db):
    _seed(db)
    period = month_period(2026, 11)
    first = files.generate(db, config, "csv", "transactions", period)
    second = files.generate(db, config, "csv", "transactions", period)
    assert first.path != second.path


def test_unsupported_format_is_rejected(config, db):
    try:
        files.generate(db, config, "exe", "report", month_period(2026, 11))
    except files.FileError as exc:
        assert "format" in str(exc).lower()
    else:
        raise AssertionError("unsupported format was accepted")
