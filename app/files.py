"""Safe, deterministic file generation for Finora reports and exports."""

from __future__ import annotations

import csv
import io
import logging
import os
import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import Config
from .dates import Period, today_local
from .db import Database
from .money import fmt, money
from .reports import build, observations, period_text

log = logging.getLogger(__name__)

FORMATS = {"pdf", "csv", "xlsx", "docx", "txt", "md"}
SUPPORTED = {
    "report": {"pdf", "docx", "txt", "md", "csv", "xlsx"},
    "transactions": {"pdf", "csv", "xlsx", "docx", "txt", "md"},
}
MAX_ROWS = 10000
FONT_NAME = "Helvetica"
FONT_BOLD = "Helvetica-Bold"


class FileError(RuntimeError):
    pass


@dataclass
class FileResult:
    path: Path
    kind: str
    format: str
    caption: str


def _safe_stem(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")
    return value[:80] or "finora"


def output_path(config: Config, kind: str, fmt: str, period: Period) -> Path:
    root = Path(config.output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = _safe_stem(f"finora-{kind}-{period.start}-{period.end}-{stamp}")
    path = (root / f"{name}.{fmt}").resolve()
    if root not in path.parents:
        raise FileError("Refusing to write outside the output directory.")
    # Never overwrite: add a counter if the same second is used twice.
    counter = 1
    while path.exists():
        path = (root / f"{name}-{counter}.{fmt}").resolve()
        counter += 1
    return path


def validate_file(path: Path, fmt: str) -> None:
    if not path.exists() or path.stat().st_size < 16:
        raise FileError("The generated file is empty.")
    header = path.read_bytes()[:8]
    if fmt == "pdf" and not header.startswith(b"%PDF"):
        raise FileError("Generated PDF is not valid.")
    if fmt in {"xlsx", "docx"} and not header.startswith(b"PK"):
        raise FileError(f"Generated {fmt.upper()} is not valid.")


def generate(db: Database, config: Config, fmt: str, kind: str, period: Period,
             style: str = "standard") -> FileResult:
    fmt = (fmt or "").lower().strip(".")
    kind = kind if kind in SUPPORTED else "report"
    if fmt not in FORMATS or fmt not in SUPPORTED[kind]:
        raise FileError(f"Unsupported file format: {fmt.upper() or 'unknown'}.")
    style = style if style in {"standard", "color", "tables", "minimal"} else "standard"
    path = output_path(config, kind, fmt, period)
    if kind == "report":
        if fmt == "pdf":
            _pdf_report(db, config, period, path, style)
        elif fmt == "docx":
            _docx_report(db, config, period, path)
        elif fmt == "csv":
            _csv_report(db, config, period, path)
        elif fmt == "xlsx":
            _xlsx_report(db, config, period, path)
        else:
            _text_report(db, config, period, path, fmt)
    else:
        if fmt == "pdf":
            _pdf_transactions(db, config, period, path)
        elif fmt == "docx":
            _docx_transactions(db, config, period, path)
        elif fmt == "csv":
            _csv_transactions(db, config, period, path)
        elif fmt == "xlsx":
            _xlsx_transactions(db, config, period, path)
        else:
            _text_transactions(db, config, period, path, fmt)
    validate_file(path, fmt)
    return FileResult(path=path, kind=kind, format=fmt,
                      caption=_caption(kind, fmt, period, db, config))


def _caption(kind: str, file_format: str, period: Period, db: Database, config: Config) -> str:
    if kind == "report":
        data = build(db, period)
        return (
            f"📄 Your report is ready · {_period_label(period)}\n"
            f"Income {fmt(data.income, config.currency)} · "
            f"Spending {fmt(data.net_expense, config.currency)} · "
            f"Net {fmt(data.net, config.currency)}"
        )
    count = len(db.list_transactions(period.start, period.end, limit=MAX_ROWS))
    return f"📦 Your export is ready · {_period_label(period)} · {count} transactions"


def _period_label(period: Period) -> str:
    if period.start == period.end:
        return period.start.strftime("%d %b %Y")
    if period.start.year == period.end.year:
        return f"{period.start.strftime('%d %b')} – {period.end.strftime('%d %b %Y')}"
    return f"{period.start.strftime('%d %b %Y')} – {period.end.strftime('%d %b %Y')}"


# ------------------------------------------------------------------ charts
def _chart_category(data: Any, currency: str) -> io.BytesIO | None:
    positive = [(k, float(v)) for k, v in data.by_category.items() if v > 0]
    if not positive:
        return None
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    positive.sort(key=lambda x: x[1])
    positive = positive[-8:]
    fig, ax = plt.subplots(figsize=(7.2, max(2.4, 0.45 * len(positive) + 1.2)))
    colors = ["#1f6f5c", "#2e8b74", "#46a68c", "#6cbfa7", "#93d3c2", "#b8e3d8",
              "#d3eee7", "#e8f7f2"][-len(positive):]
    ax.barh([p[0] for p in positive], [p[1] for p in positive], color=colors)
    ax.set_xlabel(f"Spending ({currency})", fontsize=8, color="#475467")
    ax.tick_params(labelsize=8, colors="#344054")
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="x", alpha=0.2, linewidth=0.6)
    ax.set_title("Spending by category", fontsize=10, loc="left", color="#101828", pad=8)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


def _chart_daily(data: Any, currency: str) -> io.BytesIO | None:
    if len(data.daily_expense) < 3:
        return None
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    days = sorted(data.daily_expense)[-31:]
    values = [float(data.daily_expense[d]) for d in days]
    fig, ax = plt.subplots(figsize=(7.2, 2.3))
    ax.plot(range(len(days)), values, color="#1f6f5c", linewidth=1.6, marker="o", markersize=2.5)
    ax.fill_between(range(len(days)), values, color="#1f6f5c", alpha=0.10)
    step = max(1, len(days) // 7)
    ax.set_xticks(range(0, len(days), step))
    ax.set_xticklabels([date.fromisoformat(days[i]).strftime("%d %b") for i in range(0, len(days), step)],
                       fontsize=7, color="#475467")
    ax.tick_params(axis="y", labelsize=7, colors="#475467")
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.2, linewidth=0.6)
    ax.set_title("Daily spending", fontsize=10, loc="left", color="#101828", pad=8)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


# --------------------------------------------------------------------- PDF
def _register_pdf_fonts() -> tuple[str, str, bool]:
    global FONT_NAME, FONT_BOLD
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        candidates = [
            ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ]
        for regular, bold in candidates:
            if os.path.exists(regular) and os.path.exists(bold):
                pdfmetrics.registerFont(TTFont("FinoraSans", regular))
                pdfmetrics.registerFont(TTFont("FinoraSans-Bold", bold))
                FONT_NAME, FONT_BOLD = "FinoraSans", "FinoraSans-Bold"
                return FONT_NAME, FONT_BOLD, True
    except Exception:
        log.warning("Could not register a Unicode PDF font; using Helvetica.")
    return "Helvetica", "Helvetica-Bold", False


def _pdf_report(db: Database, config: Config, period: Period, path: Path,
                style: str = "standard") -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph,
                                    SimpleDocTemplate, Spacer, Table, TableStyle)

    font, bold, unicode_ok = _register_pdf_fonts()
    data = build(db, period)
    currency = config.currency
    symbol = "₹" if unicode_ok else "Rs "

    def money_text(value: Decimal) -> str:
        return fmt(value, currency).replace("₹", symbol)

    ink, muted, accent = colors.HexColor("#101828"), colors.HexColor("#667085"), colors.HexColor("#1f6f5c")
    if style == "minimal":
        accent = ink
    header_bg = accent if style in {"color", "tables"} else None
    header_text = colors.white if header_bg else None
    charts = style not in {"tables", "minimal"}
    styles = getSampleStyleSheet()
    base = ParagraphStyle("finora", parent=styles["BodyText"], fontName=font, fontSize=9.4,
                          leading=14, textColor=ink, alignment=TA_LEFT, spaceAfter=4)
    small = ParagraphStyle("small", parent=base, fontSize=7.8, leading=11, textColor=muted)
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontName=bold, fontSize=23, leading=27,
                        textColor=ink, alignment=TA_LEFT, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=base, fontName=bold, fontSize=12, leading=16,
                        textColor=accent, spaceBefore=12, spaceAfter=5)

    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=17 * mm, bottomMargin=16 * mm,
                            title="Finora financial report", author="Finora")

    def footer(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#E4E7EC"))
        canvas.line(18 * mm, 13 * mm, A4[0] - 18 * mm, 13 * mm)
        canvas.setFont(font, 7.5)
        canvas.setFillColor(muted)
        canvas.drawString(18 * mm, 9 * mm, "Finora · private financial report")
        canvas.drawRightString(A4[0] - 18 * mm, 9 * mm, f"Page {document.page}")
        canvas.restoreState()

    story: list[Any] = [
        Paragraph("FINORA", ParagraphStyle("brand", parent=small, fontName=bold,
                                           textColor=accent, fontSize=9, leading=12)),
        Paragraph(_title(period), h1),
        Paragraph(_period_label(period), small),
        Paragraph(f"Generated {today_local(config.timezone).strftime('%d %b %Y')} · "
                  f"{currency} · Asia/Kolkata".replace("Asia/Kolkata", config.timezone), small),
        Spacer(1, 8),
    ]
    if data.count == 0:
        story += [Paragraph("No transactions were recorded in this period.", base)]
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
        return

    summary_rows = [
        ["Income", "Spending", "Net movement", "Savings rate"],
        [money_text(data.income), money_text(data.net_expense),
         money_text(data.net), f"{data.savings_rate}%"],
    ]
    summary = Table(summary_rows, colWidths=[42 * mm] * 4)
    summary.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), font), ("FONTSIZE", (0, 0), (-1, 0), 7.6),
        ("TEXTCOLOR", (0, 0), (-1, 0), muted),
        ("FONTNAME", (0, 1), (-1, 1), bold), ("FONTSIZE", (0, 1), (-1, 1), 13),
        ("TEXTCOLOR", (0, 1), (-1, 1), ink),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F6F8F7")),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#E4E7EC")),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
    ]))
    story += [summary, Spacer(1, 8)]
    if style != "tables":
        story += [Paragraph("Executive summary", h2),
                  Paragraph(_executive_summary(data, money_text), base)]

    positive = [(k, v) for k, v in data.by_category.items() if v > 0]
    positive.sort(key=lambda x: x[1], reverse=True)
    total = sum((v for _, v in positive), Decimal("0"))
    if positive:
        story += [Paragraph("Category breakdown", h2)]
        chart = _chart_category(data, currency) if charts else None
        if chart:
            story.append(Image(chart, width=165 * mm, height=None))

        category_rows = [["Category", "Amount", "Share"]]
        for name, value in positive:
            category_rows.append([name, money_text(value), f"{round(float(value / total * 100)) if total else 0}%"])
        story.append(_table(category_rows, font, bold, colors, muted,
                            header_bg=header_bg, header_text=header_text))

    if data.income_by_category:
        story += [Paragraph("Income breakdown", h2)]
        rows = [["Source", "Amount"]]
        for name, value in sorted(data.income_by_category.items(), key=lambda x: x[1], reverse=True):
            rows.append([name, money_text(value)])
        story.append(_table(rows, font, bold, colors, muted, header_bg=header_bg, header_text=header_text))

    if data.daily_expense and period.days >= 5 and charts:
        daily = _chart_daily(data, currency)
        if daily:
            story += [Paragraph("Daily trend", h2), Image(daily, width=165 * mm, height=None)]

    story += [Paragraph("Account balances", h2)]
    rows = [["Account", "Type", "Balance"]]
    for account in db.balances():
        rows.append([account["name"], account["type"], money_text(account["balance"])])
    story.append(_table(rows, font, bold, colors, muted, header_bg=header_bg, header_text=header_text))

    if period.days >= 25:
        budgets = db.get_budgets(period.end.strftime("%Y-%m"))
        if budgets:
            story += [Paragraph("Budgets", h2)]
            rows = [["Category", "Limit", "Spent", "Remaining"]]
            for b in budgets:
                spent = data.by_category.get(b["category"], Decimal("0"))
                rows.append([b["category"], money_text(money(b["amount"])), money_text(spent),
                             money_text(money(b["amount"]) - spent)])
            story.append(_table(rows, font, bold, colors, muted, header_bg=header_bg, header_text=header_text))

    goals = db.get_goals()
    if goals:
        story += [Paragraph("Savings goals", h2)]
        rows = [["Goal", "Saved", "Target", "Progress"]]
        for g in goals:
            target = money(g["target_amount"])
            saved = money(g["saved_amount"])
            pct_value = round(float(saved / target * 100)) if target else 0
            rows.append([g["name"], money_text(saved), money_text(target), f"{pct_value}%"])
        story.append(_table(rows, font, bold, colors, muted, header_bg=header_bg, header_text=header_text))

    if data.largest:
        story += [Paragraph("Largest expenses", h2)]
        rows = [["Date", "Description", "Category", "Amount"]]
        for row in data.largest:
            rows.append([str(row["occurred_at"])[:10], str(row["description"])[:48],
                         str(row.get("category") or "Uncategorised"), money_text(money(row["amount"]))])
        story.append(_table(rows, font, bold, colors, muted, header_bg=header_bg, header_text=header_text))

    notes = observations(data, currency)
    if notes and style != "tables":
        story += [Paragraph("Observations", h2)]
        for note in notes:
            note = note if unicode_ok else note.replace("₹", "Rs ")
            story.append(Paragraph(f"• {note}", base))

    story += [Paragraph("Recent transactions", h2)]
    recent = db.list_transactions(period.start, period.end, limit=15)
    rows = [["Date", "Type", "Description", "Account", "Amount"]]
    for row in recent:
        rows.append([str(row["occurred_at"])[:10], str(row["type"]).title(),
                     str(row["description"])[:42], str(row.get("account") or ""),
                     money_text(money(row["amount"]))])
    story.append(_table(rows, font, bold, colors, muted, header_bg=header_bg, header_text=header_text))
    if data.count > len(recent):
        story += [Spacer(1, 4), Paragraph(f"Showing {len(recent)} of {data.count} transactions.", small)]

    doc.build(story, onFirstPage=footer, onLaterPages=footer)


def _table(rows: list[list[str]], font: str, bold: str, colors: Any, muted: Any,
           header_bg: Any = None, header_text: Any = None) -> Any:
    from reportlab.lib import colors as _colors
    from reportlab.platypus import Table, TableStyle

    style = [
        ("FONTNAME", (0, 0), (-1, 0), bold), ("FONTSIZE", (0, 0), (-1, 0), 7.6),
        ("TEXTCOLOR", (0, 0), (-1, 0), header_text or muted),
        ("FONTNAME", (0, 1), (-1, -1), font), ("FONTSIZE", (0, 1), (-1, -1), 7.7),
        ("TEXTCOLOR", (0, 1), (-1, -1), _colors.HexColor("#101828")),
        ("LINEBELOW", (0, 0), (-1, -1), 0.35, _colors.HexColor("#EAECF0")),
        ("LINEBELOW", (0, 0), (-1, 0), 0.7, _colors.HexColor("#D0D5DD")),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]
    if header_bg is not None:
        style.append(("BACKGROUND", (0, 0), (-1, 0), header_bg))
        style.append(("TOPPADDING", (0, 0), (-1, 0), 6))
        style.append(("BOTTOMPADDING", (0, 0), (-1, 0), 6))
    table = Table(rows, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle(style))
    return table


def _title(period: Period) -> str:
    last_day = monthrange(period.start.year, period.start.month)[1]
    if period.start.day == 1 and period.end.day == last_day and period.start.month == period.end.month:
        return f"Financial report · {period.start.strftime('%B %Y')}"
    if period.days == 7:
        return "Weekly financial report"
    if period.days == 1:
        return "Daily financial report"
    return "Financial report"


def _executive_summary(data: Any, money_text: Any) -> str:
    if data.income <= 0 and data.net_expense <= 0:
        return "No income or spending was recorded in this period."
    parts = [f"Recorded income was {money_text(data.income)} against net spending of "
             f"{money_text(data.net_expense)}, leaving a net movement of {money_text(data.net)}."]
    if data.income > 0:
        parts.append(f"That is a savings rate of {data.savings_rate}% of recorded income.")
    positive = [(k, v) for k, v in data.by_category.items() if v > 0]
    if positive:
        name, amount = max(positive, key=lambda x: x[1])
        parts.append(f"The largest spending category was {name} at {money_text(amount)}.")
    if data.transfers:
        parts.append("Transfers between your own accounts are excluded from income and spending.")
    return " ".join(parts)


# ------------------------------------------------------------------- DOCX
def _docx_report(db: Database, config: Config, period: Period, path: Path) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor

    data = build(db, period)
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10)
    accent = RGBColor(0x1F, 0x6F, 0x5C)
    doc.add_paragraph("FINORA").runs[0].bold = True
    heading = doc.add_heading(_title(period), level=0)
    for run in heading.runs:
        run.font.color.rgb = accent
    doc.add_paragraph(f"{_period_label(period)} · {config.currency} · "
                      f"Generated {today_local(config.timezone).strftime('%d %b %Y')}")
    doc.add_heading("Summary", level=1)
    table = doc.add_table(rows=2, cols=4)
    table.style = "Light Grid Accent 1"
    headers = ["Income", "Spending", "Net movement", "Savings rate"]
    values = [fmt(data.income, config.currency), fmt(data.net_expense, config.currency),
              fmt(data.net, config.currency), f"{data.savings_rate}%"]
    for i, (h, v) in enumerate(zip(headers, values)):
        table.cell(0, i).text = h
        table.cell(1, i).text = v
    doc.add_heading("Executive summary", level=1)
    doc.add_paragraph(_executive_summary(data, lambda v: fmt(v, config.currency)))
    if data.by_category:
        doc.add_heading("Spending by category", level=1)
        table = doc.add_table(rows=1, cols=2)
        table.style = "Light List Accent 1"
        table.cell(0, 0).text, table.cell(0, 1).text = "Category", "Amount"
        for name, value in sorted(data.by_category.items(), key=lambda x: x[1], reverse=True):
            if value > 0:
                cells = table.add_row().cells
                cells[0].text, cells[1].text = name, fmt(value, config.currency)
    if data.income_by_category:
        doc.add_heading("Income", level=1)
        for name, value in sorted(data.income_by_category.items(), key=lambda x: x[1], reverse=True):
            doc.add_paragraph(f"{name}: {fmt(value, config.currency)}")
    doc.add_heading("Account balances", level=1)
    for account in db.balances():
        doc.add_paragraph(f"{account['name']}: {fmt(account['balance'], config.currency)}")
    notes = observations(data, config.currency)
    if notes:
        doc.add_heading("Observations", level=1)
        for note in notes:
            doc.add_paragraph(note, style="List Bullet")
    doc.add_heading("Transactions", level=1)
    rows = db.list_transactions(period.start, period.end, limit=200)
    table = doc.add_table(rows=1, cols=4)
    table.style = "Light Grid Accent 1"
    for i, h in enumerate(["Date", "Description", "Category", "Amount"]):
        table.cell(0, i).text = h
    for row in rows:
        cells = table.add_row().cells
        cells[0].text = str(row["occurred_at"])[:10]
        cells[1].text = str(row["description"])[:60]
        cells[2].text = str(row.get("category") or "")
        cells[3].text = fmt(money(row["amount"]), config.currency)
    doc.save(str(path))


# -------------------------------------------------------------------- text
def _report_markdown(db: Database, config: Config, period: Period) -> str:
    data = build(db, period)
    lines = [f"# {_title(period)}", "", f"Period: {_period_label(period)}",
             f"Currency: {config.currency}", ""]
    if data.count == 0:
        lines.append("No transactions were recorded in this period.")
        return "\n".join(lines)
    lines += ["## Summary", "",
              f"- Income: {fmt(data.income, config.currency)}",
              f"- Spending: {fmt(data.net_expense, config.currency)}",
              f"- Net movement: {fmt(data.net, config.currency)}",
              f"- Savings rate: {data.savings_rate}%",
              f"- Transactions: {data.count}", ""]
    lines += ["## Spending by category", ""]
    for name, value in sorted(data.by_category.items(), key=lambda x: x[1], reverse=True):
        if value > 0:
            lines.append(f"- {name}: {fmt(value, config.currency)}")
    lines += ["", "## Income", ""]
    for name, value in sorted(data.income_by_category.items(), key=lambda x: x[1], reverse=True):
        lines.append(f"- {name}: {fmt(value, config.currency)}")
    lines += ["", "## Account balances", ""]
    for account in db.balances():
        lines.append(f"- {account['name']}: {fmt(account['balance'], config.currency)}")
    notes = observations(data, config.currency)
    if notes:
        lines += ["", "## Observations", ""] + [f"- {n}" for n in notes]
    lines += ["", f"Generated by Finora on {today_local(config.timezone).strftime('%d %b %Y')}."]
    return "\n".join(lines)


def _text_report(db: Database, config: Config, period: Period, path: Path, fmt: str) -> None:
    text = period_text(db, period, config.currency, _title(period))
    if fmt == "md":
        text = _report_markdown(db, config, period)
    else:
        # Keep plain text readable without relying on Telegram formatting.
        text = text.replace("📊 ", "").replace("📅 ", "Period: ")
    path.write_text(text + "\n", encoding="utf-8")


# --------------------------------------------------------------------- CSV
def _transaction_rows(db: Database, period: Period) -> list[list[str]]:
    rows = db.list_transactions(period.start, period.end, limit=MAX_ROWS)
    out = [["ID", "Date", "Time", "Type", "Amount", "Currency", "Description",
            "Category", "Account", "To Account", "Merchant", "Notes", "Status"]]
    for row in rows:
        out.append([
            str(row["id"]), str(row["occurred_at"])[:10], str(row["occurred_at"])[11:16],
            str(row["type"]), f"{money(row['amount']):.2f}", row.get("currency") or "",
            row.get("description") or "", row.get("category") or "",
            row.get("account") or "", row.get("to_account") or "",
            row.get("merchant") or "", row.get("notes") or "", row.get("status") or "",
        ])
    return out


def _write_csv(path: Path, rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerows(rows)


def _csv_transactions(db: Database, config: Config, period: Period, path: Path) -> None:
    _write_csv(path, _transaction_rows(db, period))


def _csv_report(db: Database, config: Config, period: Period, path: Path) -> None:
    data = build(db, period)
    rows = [["Section", "Item", "Amount", "Currency"]]
    rows += [["Summary", "Income", f"{data.income:.2f}", config.currency],
             ["Summary", "Expenses", f"{data.expenses:.2f}", config.currency],
             ["Summary", "Refunds", f"{data.refunds:.2f}", config.currency],
             ["Summary", "Net spending", f"{data.net_expense:.2f}", config.currency],
             ["Summary", "Net movement", f"{data.net:.2f}", config.currency]]
    for name, value in sorted(data.by_category.items(), key=lambda x: x[1], reverse=True):
        rows.append(["Expense category", name, f"{value:.2f}", config.currency])
    for name, value in sorted(data.income_by_category.items(), key=lambda x: x[1], reverse=True):
        rows.append(["Income category", name, f"{value:.2f}", config.currency])
    for account in db.balances():
        rows.append(["Account balance", account["name"], f"{account['balance']:.2f}", config.currency])
    _write_csv(path, rows)


# -------------------------------------------------------------------- XLSX
def _style_sheet(ws: Any, width: int, header: bool = True) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    for column in range(1, width + 1):
        letter = get_column_letter(column)
        max_len = max((len(str(cell.value or "")) for cell in ws[letter]), default=10)
        ws.column_dimensions[letter].width = min(42, max(10, max_len + 2))
    if header:
        fill = PatternFill("solid", fgColor="1F6F5C")
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = fill
            cell.alignment = Alignment(vertical="center")
        ws.freeze_panes = "A2"


def _xlsx_transactions(db: Database, config: Config, period: Period, path: Path) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Transactions"
    for row in _transaction_rows(db, period):
        ws.append(row)
    _style_sheet(ws, ws.max_column)
    _xlsx_summary(wb, db, config, period)
    wb.save(str(path))


def _xlsx_report(db: Database, config: Config, period: Period, path: Path) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    _xlsx_summary(wb, db, config, period, first=True)
    data = build(db, period)
    ws = wb.create_sheet("Categories")
    ws.append(["Category", "Amount", "Share"])
    positive = [(k, v) for k, v in data.by_category.items() if v > 0]
    total = sum((v for _, v in positive), Decimal("0"))
    for name, value in sorted(positive, key=lambda x: x[1], reverse=True):
        ws.append([name, float(value), (float(value / total) if total else 0)])
    for cell in ws["C"][1:]:
        cell.number_format = "0.0%"
    _style_sheet(ws, 3)
    ws = wb.create_sheet("Transactions")
    for row in _transaction_rows(db, period):
        ws.append(row)
    _style_sheet(ws, ws.max_column)
    wb.save(str(path))


def _xlsx_summary(wb: Any, db: Database, config: Config, period: Period,
                  first: bool = False) -> None:
    from openpyxl.styles import Font

    data = build(db, period)
    ws = wb.active if first else wb.create_sheet("Summary", 0)
    ws.title = "Summary"
    ws.append(["Finora financial report"])
    ws["A1"].font = Font(bold=True, size=16, color="1F6F5C")
    ws.append([_period_label(period), config.currency])
    ws.append([])
    ws.append(["Metric", "Amount"])
    for label, value in [("Income", data.income), ("Expenses", data.expenses),
                         ("Refunds", data.refunds), ("Net spending", data.net_expense),
                         ("Net movement", data.net)]:
        ws.append([label, float(value)])
    ws.append(["Savings rate %", float(data.savings_rate)])
    ws.append(["Transactions", data.count])
    _style_sheet(ws, 2, header=False)


# ------------------------------------------------------------- transactions
def _pdf_transactions(db: Database, config: Config, period: Period, path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    font, bold, unicode_ok = _register_pdf_fonts()
    symbol = "₹" if unicode_ok else "Rs "
    styles = getSampleStyleSheet()
    title = ParagraphStyle("t", parent=styles["Title"], fontName=bold, fontSize=18,
                           alignment=0)
    base = ParagraphStyle("b", parent=styles["BodyText"], fontName=font, fontSize=8)
    doc = SimpleDocTemplate(str(path), pagesize=landscape(A4), leftMargin=14 * mm,
                            rightMargin=14 * mm, topMargin=14 * mm, bottomMargin=14 * mm)
    story = [Paragraph("FINORA · Transaction export", title),
             Paragraph(f"{_period_label(period)} · {config.currency}", base), Spacer(1, 8)]
    rows = [["Date", "Type", "Description", "Category", "Account", "Amount"]]
    for row in db.list_transactions(period.start, period.end, limit=MAX_ROWS):
        rows.append([str(row["occurred_at"])[:10], str(row["type"]).title(),
                     str(row["description"])[:60], str(row.get("category") or ""),
                     str(row.get("account") or ""),
                     fmt(money(row["amount"]), config.currency).replace("₹", symbol)])
    story.append(_table(rows, font, bold, colors, colors.HexColor("#667085")))
    doc.build(story)


def _docx_transactions(db: Database, config: Config, period: Period, path: Path) -> None:
    from docx import Document

    doc = Document()
    doc.add_heading(f"Finora transactions · {_period_label(period)}", level=0)
    rows = db.list_transactions(period.start, period.end, limit=MAX_ROWS)
    table = doc.add_table(rows=1, cols=5)
    table.style = "Light Grid Accent 1"
    for i, h in enumerate(["Date", "Description", "Category", "Account", "Amount"]):
        table.cell(0, i).text = h
    for row in rows:
        cells = table.add_row().cells
        cells[0].text = str(row["occurred_at"])[:10]
        cells[1].text = str(row["description"])[:70]
        cells[2].text = str(row.get("category") or "")
        cells[3].text = str(row.get("account") or "")
        cells[4].text = fmt(money(row["amount"]), config.currency)
    doc.save(str(path))


def _text_transactions(db: Database, config: Config, period: Period, path: Path,
                       fmt: str) -> None:
    rows = db.list_transactions(period.start, period.end, limit=MAX_ROWS)
    lines = [f"# Transactions · {_period_label(period)}" if fmt == "md"
             else f"Transactions · {_period_label(period)}", ""]
    for row in rows:
        line = (f"{str(row['occurred_at'])[:10]} · {str(row['type']).title()} · "
                f"{fmt(money(row['amount']), config.currency)} · {row['description']}"
                f" · {row.get('category') or 'Uncategorised'}")
        lines.append(f"- {line}" if fmt == "md" else line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
