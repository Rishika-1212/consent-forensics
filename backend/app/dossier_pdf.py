"""NCH / CCPA Evidentiary Dossier (ReportLab).

Sections: case header and executive summary, cross-step price-drift ledger,
choice-architecture graph, statutory findings (CCPA Annexure 1 Clauses 1-8 and
DPDP Act s.6), Hindi consumer summary, annotated frames (vector boxes), and the
chain-of-custody table with full 64-character SHA-256 digests.
"""

from __future__ import annotations

import io
import re
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any
from xml.sax.saxutils import escape

from PIL import Image
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Flowable,
    Frame,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from ai_pipeline.adaption_client import format_inr
from shared.ccpa_clauses import (
    DPDP_PROVISIONS,
    GUIDELINES_NOTIFIED_ON,
    GUIDELINES_TITLE,
    NCH_CHANNELS,
    get_clause,
)

from . import __version__
from .schemas import AuditResponseSchema, BoundingBox, ViolationFinding

PAGE_W, PAGE_H = A4
MARGIN = 17 * mm
CONTENT_W = PAGE_W - 2 * MARGIN

INK = colors.HexColor("#111827")
MUTED = colors.HexColor("#4B5563")
RULE = colors.HexColor("#D1D5DB")
NAVY = colors.HexColor("#0B2545")
CHERRY = colors.HexColor("#D2042D")
LIGHT = colors.HexColor("#F3F4F6")
ADDED_BG = colors.HexColor("#FDECEF")
WARN_BG = colors.HexColor("#FEF3C7")
WARN_INK = colors.HexColor("#78350F")
SEVERITY_COLORS = {
    "critical": colors.HexColor("#7F1D1D"),
    "high": CHERRY,
    "medium": colors.HexColor("#B45309"),
    "low": colors.HexColor("#4B5563"),
}


# ----------------------------------------------------------------------------- fonts + styles


@lru_cache(maxsize=1)
def _register_fonts() -> None:
    from .config import resolve_fonts

    f = resolve_fonts()
    for name, path in (
        ("CF-Sans", f.sans),
        ("CF-Sans-Bold", f.sans_bold),
        ("CF-Mono", f.mono),
        ("CF-Deva", f.devanagari),
        ("CF-Deva-Bold", f.devanagari_bold),
    ):
        kwargs = {"subfontIndex": 0} if str(path).lower().endswith(".ttc") else {}
        pdfmetrics.registerFont(TTFont(name, str(path), **kwargs))
    pdfmetrics.registerFontFamily("CF-Sans", normal="CF-Sans", bold="CF-Sans-Bold", italic="CF-Sans", boldItalic="CF-Sans-Bold")
    pdfmetrics.registerFontFamily("CF-Deva", normal="CF-Deva", bold="CF-Deva-Bold", italic="CF-Deva", boldItalic="CF-Deva-Bold")


@lru_cache(maxsize=1)
def _styles() -> dict[str, ParagraphStyle]:
    _register_fonts()
    base = ParagraphStyle("base", fontName="CF-Sans", fontSize=9, leading=12.6, textColor=INK, alignment=TA_LEFT)
    return {
        "base": base,
        "title": ParagraphStyle("title", parent=base, fontName="CF-Sans-Bold", fontSize=19, leading=23, textColor=NAVY),
        "subtitle": ParagraphStyle("subtitle", parent=base, fontSize=9.5, leading=13, textColor=MUTED),
        "h1": ParagraphStyle("h1", parent=base, fontName="CF-Sans-Bold", fontSize=12.5, leading=16, textColor=NAVY, spaceBefore=10, spaceAfter=5),
        "h2": ParagraphStyle("h2", parent=base, fontName="CF-Sans-Bold", fontSize=10.2, leading=13.5, textColor=INK),
        "small": ParagraphStyle("small", parent=base, fontSize=7.6, leading=10.2, textColor=MUTED),
        "cell": ParagraphStyle("cell", parent=base, fontSize=8, leading=10.4),
        "cell_b": ParagraphStyle("cell_b", parent=base, fontName="CF-Sans-Bold", fontSize=8, leading=10.4),
        "cell_r": ParagraphStyle("cell_r", parent=base, fontSize=8, leading=10.4, alignment=TA_RIGHT),
        "cell_rb": ParagraphStyle("cell_rb", parent=base, fontName="CF-Sans-Bold", fontSize=8, leading=10.4, alignment=TA_RIGHT),
        "head": ParagraphStyle("head", parent=base, fontName="CF-Sans-Bold", fontSize=7.8, leading=10, textColor=colors.white),
        "mono": ParagraphStyle("mono", parent=base, fontName="CF-Mono", fontSize=6.3, leading=8.4),
        "quote": ParagraphStyle("quote", parent=base, fontSize=7.8, leading=10.6, textColor=MUTED, leftIndent=6),
        "kpi_v": ParagraphStyle("kpi_v", parent=base, fontName="CF-Sans-Bold", fontSize=16, leading=19, textColor=NAVY),
        "kpi_l": ParagraphStyle("kpi_l", parent=base, fontSize=7.4, leading=9.4, textColor=MUTED),
        "hindi": ParagraphStyle("hindi", parent=base, fontName="CF-Deva", fontSize=9.6, leading=15, shaping=1),
        "hindi_small": ParagraphStyle("hindi_small", parent=base, fontName="CF-Deva", fontSize=8.6, leading=13.6, shaping=1),
        "banner": ParagraphStyle("banner", parent=base, fontName="CF-Sans-Bold", fontSize=8.4, leading=11.4, textColor=WARN_INK),
    }


_DEVA_CHAR = re.compile(r"[\u0900-\u097F\uA8E0-\uA8FF]")


@lru_cache(maxsize=1)
def _deva_coverage() -> frozenset[int]:
    _register_fonts()
    return frozenset(pdfmetrics.getFont("CF-Deva").face.charWidths)


def hindi_markup(text: str) -> str:
    """Route whole words to the Devanagari or Latin font by glyph coverage.

    ReportLab shapes a word with the font of its first fragment, so a font switch inside a
    word renders missing glyphs. Each whitespace-delimited word therefore gets exactly one font:
    the Devanagari font when it can draw every character, otherwise the Latin font. Words that
    mix Devanagari with characters the Devanagari font lacks are split with a space.
    """
    covered = _deva_coverage()
    out: list[str] = []
    for token in re.split(r"(\s+)", text):
        if not token or token.isspace():
            out.append(token)
            continue
        if all(ord(ch) in covered for ch in token):
            out.append(escape(token))
        elif not _DEVA_CHAR.search(token):
            out.append(f'<font name="CF-Sans">{escape(token)}</font>')
        else:
            pieces = re.findall(r"[\u0900-\u097F\uA8E0-\uA8FF\u200C\u200D]+|[^\u0900-\u097F\uA8E0-\uA8FF\u200C\u200D]+", token)
            rendered = [
                escape(pc) if all(ord(ch) in covered for ch in pc) else f'<font name="CF-Sans">{escape(pc)}</font>'
                for pc in pieces
            ]
            out.append(" ".join(rendered))
    return "".join(out)


def P(text: str, style: str = "base") -> Paragraph:
    return Paragraph(text, _styles()[style])


def T(text: str, style: str = "base") -> Paragraph:
    return Paragraph(escape(text), _styles()[style])


def HI(text: str, style: str = "hindi") -> Paragraph:
    return Paragraph(hindi_markup(text), _styles()[style])


def inr(value: float | None) -> str:
    return "—" if value is None else f"₹{format_inr(value)}"


# ----------------------------------------------------------------------------- flowables


class EvidenceImage(Flowable):
    """Frame image with vector-drawn cherry-red bounding boxes and V# tags."""

    def __init__(self, png_bytes: bytes, boxes: list[tuple[int, int, BoundingBox]], max_w: float, max_h: float) -> None:
        super().__init__()
        with Image.open(io.BytesIO(png_bytes)) as im:
            image = im.convert("RGB")
        scale = min(max_w / image.width, max_h / image.height)
        self.width, self.height = image.width * scale, image.height * scale
        target_px = min(image.width, max(600, int(self.width / 72 * 300)))
        if image.width > target_px:
            image = image.resize((target_px, round(image.height * target_px / image.width)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=90, optimize=False, subsampling=0)
        self._reader = ImageReader(io.BytesIO(buf.getvalue()))
        self._boxes = boxes

    def wrap(self, avail_w: float, avail_h: float) -> tuple[float, float]:
        return self.width, self.height

    def draw(self) -> None:
        c = self.canv
        w, h = self.width, self.height
        c.drawImage(self._reader, 0, 0, w, h)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.6)
        c.rect(0, 0, w, h, stroke=1, fill=0)
        placed: list[tuple[float, float, float, float]] = []
        for ordinal, clause_id, box in self._boxes:
            bx, bw = box.x / 1000 * w, box.width / 1000 * w
            bh = box.height / 1000 * h
            by = h - (box.y / 1000 * h) - bh
            c.setStrokeColor(CHERRY)
            c.setLineWidth(1.6)
            c.rect(bx - 1.5, by - 1.5, bw + 3, bh + 3, stroke=1, fill=0)
            tag = f"V{ordinal} · Cl.{clause_id}"
            c.setFont("CF-Sans-Bold", 6.6)
            tw = pdfmetrics.stringWidth(tag, "CF-Sans-Bold", 6.6) + 4
            ty = by + bh + 1.5 if by + bh + 10 <= h else by - 10
            tx = min(max(0, bx - 1.5), w - tw)
            while any(tx < px1 and tx + tw > px0 and ty < py1 and ty + 8.5 > py0 for px0, py0, px1, py1 in placed):
                tx += tw + 2
                if tx + tw > w:
                    tx, ty = 0, ty - 10
            placed.append((tx, ty, tx + tw, ty + 8.5))
            c.setFillColor(CHERRY)
            c.rect(tx, ty, tw, 8.5, stroke=0, fill=1)
            c.setFillColor(colors.white)
            c.drawString(tx + 2, ty + 2.2, tag)


def _canvas_class(meta: dict[str, str]) -> type[rl_canvas.Canvas]:
    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._pages: list[dict[str, Any]] = []

        def showPage(self) -> None:  # noqa: N802 - ReportLab API
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            total = len(self._pages)
            for state in self._pages:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total: int) -> None:
            self.saveState()
            self.setStrokeColor(NAVY)
            self.setLineWidth(1.2)
            self.line(MARGIN, PAGE_H - 12 * mm, PAGE_W - MARGIN, PAGE_H - 12 * mm)
            self.setFont("CF-Sans-Bold", 7.4)
            self.setFillColor(NAVY)
            self.drawString(MARGIN, PAGE_H - 10.5 * mm, "CONSENT-FORENSICS · EVIDENTIARY DOSSIER")
            self.setFont("CF-Sans", 7.4)
            self.drawRightString(PAGE_W - MARGIN, PAGE_H - 10.5 * mm, f"Audit {meta['audit_id']}")
            self.setStrokeColor(RULE)
            self.setLineWidth(0.5)
            self.line(MARGIN, 12 * mm, PAGE_W - MARGIN, 12 * mm)
            self.setFillColor(MUTED)
            self.setFont("CF-Sans", 6.6)
            self.drawString(MARGIN, 8.5 * mm, f"Generated {meta['generated']} · Audit record SHA-256 {meta['record_sha'][:16]}… · Automated analysis, not legal advice")
            self.drawRightString(PAGE_W - MARGIN, 8.5 * mm, f"Page {self._pageNumber} of {total}")
            self.restoreState()

    return NumberedCanvas


def _table(rows: list[list[Any]], widths: list[float], header: bool = True, extra: list[tuple] | None = None) -> Table:
    table = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
    ]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), NAVY), ("LINEBELOW", (0, 0), (-1, 0), 0.8, NAVY)]
    table.setStyle(TableStyle(style + (extra or [])))
    return table


# ----------------------------------------------------------------------------- sections


def _case_header(r: AuditResponseSchema, generated: str, record_sha: str) -> list[Any]:
    out: list[Any] = [
        P("Evidentiary Dossier: Dark Pattern Complaint", "title"),
        Spacer(1, 2),
        P(
            "Prepared for submission to the National Consumer Helpline (NCH) and the Central Consumer Protection "
            f"Authority (CCPA) under the {escape(GUIDELINES_TITLE)} and the Consumer Protection Act, 2019.",
            "subtitle",
        ),
        Spacer(1, 6),
    ]
    if r.is_reference_case:
        banner = Table(
            [[P(
                "ILLUSTRATIVE REFERENCE CASE: the screens in this dossier are a synthetic reconstruction built to "
                "demonstrate the method. They are not evidence against any real platform and must not be filed.",
                "banner",
            )]],
            colWidths=[CONTENT_W],
        )
        banner.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), WARN_BG),
            ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#F59E0B")),
            ("LEFTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        out += [banner, Spacer(1, 6)]
    rows = [
        ["Audit ID", r.audit_id],
        ["Session", r.session_title],
        ["Audit created (UTC)", r.created_at.astimezone(UTC).strftime("%d %b %Y, %H:%M:%S UTC")],
        ["Dossier generated (UTC)", generated],
        ["Evidence input", f"{r.input_type} · {len(r.screens)} normalized frame(s)"],
        ["Engines", f"extraction {r.engines.extraction} · classifier {r.engines.classifier} · graph {r.engines.graph}"],
        ["Audit record SHA-256", record_sha],
    ]
    table = Table(
        [[T(k, "cell_b"), P(f'<font name="CF-Mono" size="7">{escape(v)}</font>', "cell") if k.endswith("SHA-256") else T(v, "cell")] for k, v in rows],
        colWidths=[42 * mm, CONTENT_W - 42 * mm],
    )
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), LIGHT),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
        ("BOX", (0, 0), (-1, -1), 0.6, RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    out.append(table)
    return out


def _executive_summary(r: AuditResponseSchema) -> list[Any]:
    def kpi(value: str, label: str) -> list[Paragraph]:
        return [P(escape(value), "kpi_v"), P(escape(label), "kpi_l")]

    drift_label = "Total unconsented price drift"
    cells = [
        kpi(f"{r.choice_asymmetry_index:.2f} / 10", "Choice Asymmetry Index (CAI)"),
        kpi(inr(r.price_drift_inr), drift_label),
        kpi(f"{r.accept_clicks} vs {r.decline_clicks}", "Clicks to accept vs decline"),
        kpi(str(len(r.violations)), f"Findings across {len({v.clause_id for v in r.violations})} clause(s)"),
    ]
    grid = Table([cells], colWidths=[CONTENT_W / 4] * 4)
    grid.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, NAVY),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, RULE),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return [P("Executive Summary", "h1"), grid, Spacer(1, 6), T(r.consumer_summary_en)]


def _ledger(r: AuditResponseSchema) -> list[Any]:
    rows: list[list[Any]] = [[P("Step", "head"), P("Screen", "head"), P("Line item", "head"), P("Amount", "head"), P("Status", "head"), P("Step total", "head")]]
    extra: list[tuple] = []
    for screen in r.screens:
        first = True
        if not screen.line_items:
            rows.append([
                T(str(screen.screen_index + 1), "cell"), T(screen.screen_label, "cell"),
                T("No priced rows on this screen", "small"), T("", "cell"), T("", "cell"),
                T(inr(screen.step_total_inr), "cell_rb"),
            ])
            continue
        for item in screen.line_items:
            row_idx = len(rows)
            rows.append([
                T(str(screen.screen_index + 1) if first else "", "cell"),
                T(screen.screen_label if first else "", "cell"),
                T(item.label, "cell"),
                T(inr(item.amount_inr), "cell_r"),
                T("Added / not chosen" if item.is_hidden_or_added else "Selected", "cell_b" if item.is_hidden_or_added else "cell"),
                T(inr(screen.step_total_inr) if first else "", "cell_rb"),
            ])
            if item.is_hidden_or_added and item.amount_inr > 0:
                extra.append(("BACKGROUND", (2, row_idx), (4, row_idx), ADDED_BG))
            first = False
    table = _table(rows, [11 * mm, 34 * mm, 58 * mm, 22 * mm, 26 * mm, CONTENT_W - 151 * mm], extra=extra)
    summary = Table(
        [[
            P(f"Initial price: <b>{escape(inr(r.initial_price_inr))}</b>", "cell"),
            P(f"Final price: <b>{escape(inr(r.final_price_inr))}</b>", "cell"),
            P(f'Price drift: <font color="#D2042D"><b>{escape(inr(r.price_drift_inr))}</b></font>', "cell"),
        ]],
        colWidths=[CONTENT_W / 3] * 3,
    )
    summary.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, RULE), ("BACKGROUND", (0, 0), (-1, -1), LIGHT)]))
    return [
        CondPageBreak(70 * mm),
        P("1. Cross-Step Price-Drift Ledger", "h1"),
        P("Every priced row extracted from each screen, in journey order. Rows the consumer did not choose "
          "(pre-selected add-ons, donations, fees revealed later) are shaded.", "small"),
        Spacer(1, 4), table, Spacer(1, 4), summary,
    ]


def _graph_section(r: AuditResponseSchema) -> list[Any]:
    rows: list[list[Any]] = [[P("From", "head"), P("To", "head"), P("Action", "head"), P("Path", "head"), P("Clicks", "head"), P("Δ Price", "head")]]
    for e in r.edges:
        target = "Outcome" if e.target_index == -1 else ("same screen" if e.target_index == e.source_index else f"Screen {e.target_index + 1}")
        rows.append([
            T(f"Screen {e.source_index + 1}", "cell"), T(target, "cell"), T(e.action_label, "cell"),
            T("Accept" if e.is_accept_path else "Decline / opt-out", "cell_b" if not e.is_accept_path else "cell"),
            T(str(e.click_cost), "cell_r"), T(inr(e.price_delta_inr) if e.price_delta_inr else "—", "cell_r"),
        ])
    b = r.cai_breakdown
    vpr = f"{b.visual_prominence_ratio:.1f}x" if b.visual_prominence_ratio is not None else "n/a (no screen offers both choices)"
    return [
        CondPageBreak(70 * mm),
        P("2. Choice Architecture: State-Transition Graph G = (V, E)", "h1"),
        P(f"V = {len(r.screens)} screens + 1 outcome vertex; E = {len(r.edges)} transitions. "
          f"Accept path: <b>{r.accept_clicks}</b> click(s). Decline / opt-out path: <b>{r.decline_clicks}</b> click(s). "
          f"Click-depth disparity: <b>{r.click_depth_disparity:+d}</b>.", "base"),
        Spacer(1, 4),
        _table(rows, [17 * mm, 20 * mm, CONTENT_W - 98 * mm, 27 * mm, 13 * mm, 21 * mm]),
        Spacer(1, 5),
        P(f"<b>CAI components</b>: click C = {b.click_component:.3f}, visual V = {b.visual_component:.3f} "
          f"(prominence ratio {escape(vpr)}), price P = {b.price_component:.3f}. "
          f"<font name='CF-Mono' size='6.8'>{escape(b.formula)}</font>", "small"),
    ]


def _finding_block(ordinal: int, v: ViolationFinding, r: AuditResponseSchema) -> KeepTogether:
    clause = get_clause(v.clause_id)
    color = SEVERITY_COLORS[v.severity]
    head = Table(
        [[
            P(f'<font color="#D2042D"><b>V{ordinal}</b></font>  Clause {v.clause_id}: {escape(clause.title)}', "h2"),
            P(f'<font color="#{color.hexval()[2:]}"><b>{v.severity.upper()}</b></font> · '
              f"confidence {v.confidence * 100:.0f}% · frame {v.frame_index + 1} "
              f"({escape(r.screens[v.frame_index].screen_label)})", "cell_r"),
        ]],
        colWidths=[CONTENT_W * 0.55, CONTENT_W * 0.45],
    )
    head.setStyle(TableStyle([
        ("LINEABOVE", (0, 0), (-1, 0), 1.4, color), ("BACKGROUND", (0, 0), (-1, -1), LIGHT),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    body: list[Any] = [
        head,
        Spacer(1, 3),
        P(f"<b>CCPA citation.</b> {escape(v.ccpa_citation)}.", "cell"),
        P(f"<b>Annexure 1 definition.</b> <i>{escape(clause.definition)}</i>", "quote"),
    ]
    if v.dpdp_citation:
        body += [
            P(f"<b>DPDP Act.</b> {escape(v.dpdp_citation)}", "cell"),
            P(f"<i>Section 6(4): {escape(DPDP_PROVISIONS['6(4)'].text)}</i>", "quote"),
        ]
    body += [
        Spacer(1, 2),
        P(f"<b>Finding.</b> {escape(v.plain_english)}", "cell"),
        HI(v.hindi_summary, "hindi_small"),
        Spacer(1, 7),
    ]
    return KeepTogether(body)


def _findings(r: AuditResponseSchema) -> list[Any]:
    out: list[Any] = [
        CondPageBreak(60 * mm),
        P("3. Statutory Violation Findings", "h1"),
        P(f"Each finding is mapped to {escape(GUIDELINES_TITLE)}, Annexure 1 (notified "
          f"{GUIDELINES_NOTIFIED_ON.strftime('%d %B %Y')}), and where personal-data consent is involved, to the "
          "Digital Personal Data Protection Act, 2023, Section 6.", "small"),
        Spacer(1, 5),
    ]
    if not r.violations:
        out.append(T("No specified dark pattern was detected in the submitted frames.", "base"))
    for i, v in enumerate(r.violations, start=1):
        out.append(_finding_block(i, v, r))
    return out


def _hindi_summary(r: AuditResponseSchema) -> list[Any]:
    title = Paragraph(hindi_markup("4. उपभोक्ता सारांश") + ' <font name="CF-Sans-Bold">(Hindi Consumer Summary)</font>',
                      ParagraphStyle("h1hi", parent=_styles()["h1"], fontName="CF-Deva-Bold", shaping=1))
    box = Table([[HI(r.consumer_summary_hi)]], colWidths=[CONTENT_W])
    box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, NAVY), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return [CondPageBreak(45 * mm), title, box]


def _frames(r: AuditResponseSchema, frames_png: dict[int, bytes]) -> list[Any]:
    out: list[Any] = [
        CondPageBreak(120 * mm),
        P("5. Annotated Evidence Frames", "h1"),
        P("Red boxes are drawn as vector graphics over each normalized frame and mark the UI element cited in the "
          "corresponding finding. Embedded images are display copies; the integrity digests in Section 6 refer to "
          "the stored normalized PNG frames.", "small"),
        Spacer(1, 5),
    ]
    ordinals = {id(v): i for i, v in enumerate(r.violations, start=1)}
    img_w, img_h = 70 * mm, 118 * mm
    for screen in r.screens:
        png = frames_png.get(screen.screen_index)
        cited = [v for v in r.violations if v.frame_index == screen.screen_index]
        boxes = [(ordinals[id(v)], v.clause_id, v.bbox) for v in cited if v.bbox is not None]
        notes: list[Any] = [
            P(f"<b>Frame {screen.screen_index + 1}: {escape(screen.screen_label)}</b>", "h2"),
            T(f"{screen.width_px} × {screen.height_px} px · step total {inr(screen.step_total_inr)}", "small"),
            P(f'<font name="CF-Mono" size="6.3">SHA-256 {screen.sha256_hash}</font>', "small"),
            Spacer(1, 4),
        ]
        for v in cited:
            notes.append(P(f'<font color="#D2042D"><b>V{ordinals[id(v)]}</b></font> Clause {v.clause_id} '
                           f"({escape(v.category)}): {escape(v.plain_english)}", "cell"))
            notes.append(Spacer(1, 3))
        if not cited:
            notes.append(T("No finding cited on this frame.", "small"))
        image = EvidenceImage(png, boxes, img_w, img_h) if png else T("Frame image unavailable in evidence store.", "small")
        block = Table([[image, notes]], colWidths=[img_w + 4 * mm, CONTENT_W - img_w - 4 * mm])
        block.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        out += [block, Spacer(1, 8)]
    return out


def _custody(r: AuditResponseSchema, record_sha: str, generated: str) -> list[Any]:
    rows: list[list[Any]] = [[P("#", "head"), P("Filename", "head"), P("Pixels", "head"), P("SHA-256 digests (64 hex)", "head")]]
    for f in r.frames:
        rows.append([
            T(str(f.screen_index + 1), "cell"),
            T(f.filename, "cell"),
            T(f"{f.width_px} × {f.height_px}", "cell"),
            P(f'<font name="CF-Sans" size="6.3" color="#4B5563">frame</font> <font name="CF-Mono">{f.sha256_hash}</font><br/>'
              f'<font name="CF-Sans" size="6.3" color="#4B5563">source</font> <font name="CF-Mono">{f.source_sha256}</font>', "mono"),
        ])
    return [
        CondPageBreak(70 * mm),
        P("6. Evidentiary Integrity &amp; Chain of Custody", "h1"),
        _table(rows, [8 * mm, 44 * mm, 21 * mm, CONTENT_W - 73 * mm]),
        Spacer(1, 6),
        P("<b>Method.</b> Each uploaded file is hashed on receipt (<i>source</i> digest; for a screen recording every "
          "keyframe shares the recording's digest). Frames are then normalized (EXIF orientation applied, converted to "
          "8-bit RGB, metadata removed, longest edge bounded) and re-encoded as canonical PNG; the <i>frame</i> digest "
          "is SHA-256 over those PNG bytes as stored in the evidence bucket. Screen recordings are decoded at 2 frames "
          "per second and consecutive frames with SSIM above 0.92 are discarded as duplicates.", "small"),
        Spacer(1, 3),
        P(f"<b>Audit record digest.</b> SHA-256 over the canonical JSON of the extracted screens, graph, metrics and "
          f'findings: <font name="CF-Mono" size="6.6">{record_sha}</font>. Generated {escape(generated)} by '
          f"Consent-Forensics API v{__version__}.", "small"),
        Spacer(1, 3),
        P("<b>Verification.</b> Re-download any frame from the audit and compute <font name='CF-Mono'>sha256sum</font>; "
          "the value must match the frame digest above.", "small"),
    ]


def _filing(r: AuditResponseSchema) -> list[Any]:
    dpdp_note = DPDP_PROVISIONS["6(4)"].status_note()
    return [
        CondPageBreak(40 * mm),
        P("7. Filing Guidance and Limitations", "h1"),
        P(f"File with the {escape(NCH_CHANNELS['name'])}: toll-free <b>{NCH_CHANNELS['toll_free']}</b> or "
          f"{NCH_CHANNELS['toll_free_alt']}, WhatsApp/SMS {NCH_CHANNELS['whatsapp_sms']}, or online at "
          f"{NCH_CHANNELS['portal']}. Attach this PDF and keep the original screenshots or recording.", "base"),
        Spacer(1, 3),
        P("This dossier is produced by automated analysis and is not legal advice. Findings are indicative; review "
          "them, and the definition wording against the Gazette copy of the Guidelines, before filing. "
          f"DPDP Act: {escape(dpdp_note)}", "small"),
    ]


# ----------------------------------------------------------------------------- entry point


def build_dossier_pdf(
    response: AuditResponseSchema,
    frames_png: dict[int, bytes],
    *,
    audit_record_sha256: str,
    generated_at: datetime | None = None,
) -> bytes:
    _register_fonts()
    generated = (generated_at or datetime.now(UTC)).astimezone(UTC).strftime("%d %b %Y, %H:%M:%S UTC")
    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=18 * mm,
        bottomMargin=17 * mm,
        title=f"CCPA Evidentiary Dossier · {response.audit_id}",
        author="Consent-Forensics",
        subject="Dark pattern complaint evidence (CCPA Guidelines 2023, DPDP Act 2023)",
        creator=f"Consent-Forensics API v{__version__}",
    )
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="body", leftPadding=0, rightPadding=0)
    doc.addPageTemplates([PageTemplate(id="page", frames=[frame])])
    story: list[Any] = []
    story += _case_header(response, generated, audit_record_sha256)
    story += _executive_summary(response)
    story += _ledger(response)
    story += _graph_section(response)
    story += _findings(response)
    story += _hindi_summary(response)
    story += _frames(response, frames_png)
    story += _custody(response, audit_record_sha256, generated)
    story += _filing(response)
    meta = {"audit_id": response.audit_id, "generated": generated, "record_sha": audit_record_sha256}
    doc.build(story, canvasmaker=_canvas_class(meta))
    return buf.getvalue()
