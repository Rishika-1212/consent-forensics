"""Golden Indian reference case studies, rendered as high-resolution UI frames and seeded on startup.

Each case is drawn with Pillow at 1080x2280 px. Because the renderer lays the UI out itself, it
records the exact pixel box, type and state of every element and every priced row: that is the
ground-truth extraction. It then runs through the same graph engine, classifier, dossier and
storage path as a live upload, so `/audit/qc-497` and its PDF behave like any other audit.

All brands are fictional and every frame carries an "illustrative reconstruction" footer.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from PIL import Image, ImageDraw, ImageFont

from .config import resolve_fonts
from .pipeline import finalize_audit
from .schemas import BoundingBox, PriceLineItem, ScreenExtractionSchema, UIElementNode
from .storage import EvidenceStore, StoredAudit
from .vision_ingestion import IngestedFrame, make_frame, measure_element, page_background

log = logging.getLogger("consent_forensics.presets")

PRESET_VERSION = "2026.12-r1"
REFERENCE_ENGINE = "reference-render/1.0"
W, H = 1080, 2280
SS = 4  # per-shape supersampling factor for anti-aliased edges

RGB = tuple[int, int, int]


def _hex(value: str) -> RGB:
    value = value.lstrip("#")
    return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


# ----------------------------------------------------------------------------- renderer


@dataclass
class Theme:
    page: RGB
    card: RGB
    text: RGB
    muted: RGB
    faint: RGB
    brand: RGB
    on_brand: RGB
    divider: RGB


@dataclass
class _Element:
    kind: str
    label: str
    box: tuple[int, int, int, int]
    pre_ticked: bool = False


@dataclass
class Screen:
    label: str
    theme: Theme
    image: Image.Image = field(init=False)
    draw: ImageDraw.ImageDraw = field(init=False)
    elements: list[_Element] = field(default_factory=list)
    items: list[PriceLineItem] = field(default_factory=list)
    total: float | None = None

    def __post_init__(self) -> None:
        self.image = Image.new("RGB", (W, H), self.theme.page)
        self.draw = ImageDraw.Draw(self.image)

    # -- primitives
    @staticmethod
    def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
        fonts = resolve_fonts()
        return ImageFont.truetype(str(fonts.sans_bold if bold else fonts.sans), size)

    def _shape(self, box: tuple[int, int, int, int], radius: int, fill: RGB, ellipse: bool = False, inset: int = 0) -> None:
        x0, y0, x1, y1 = box
        w, h = x1 - x0, y1 - y0
        mask = Image.new("L", (w * SS, h * SS), 0)
        d = ImageDraw.Draw(mask)
        rect = (inset * SS, inset * SS, w * SS - 1 - inset * SS, h * SS - 1 - inset * SS)
        if ellipse:
            d.ellipse(rect, fill=255)
        else:
            d.rounded_rectangle(rect, radius=max(0, (radius - inset) * SS), fill=255)
        mask = mask.resize((w, h), Image.Resampling.LANCZOS)
        self.image.paste(fill, (x0, y0, x1, y1), mask)

    def rrect(self, box: tuple[int, int, int, int], radius: int, fill: RGB, outline: RGB | None = None, width: int = 0) -> None:
        if outline and width:
            self._shape(box, radius, outline)
            self._shape(box, radius, fill, inset=width)
        else:
            self._shape(box, radius, fill)

    def circle(self, box: tuple[int, int, int, int], fill: RGB, outline: RGB | None = None, width: int = 0) -> None:
        if outline and width:
            self._shape(box, 0, outline, ellipse=True)
            self._shape(box, 0, fill, ellipse=True, inset=width)
        else:
            self._shape(box, 0, fill, ellipse=True)

    def text(self, xy: tuple[int, int], s: str, size: int, color: RGB, bold: bool = False, anchor: str = "la") -> tuple[int, int, int, int]:
        f = self.font(size, bold)
        self.draw.text(xy, s, font=f, fill=color, anchor=anchor)
        return self.draw.textbbox(xy, s, font=f, anchor=anchor)

    def wrap(self, x: int, y: int, s: str, size: int, color: RGB, width: int, bold: bool = False, gap: int = 10) -> tuple[int, int, int, int]:
        f = self.font(size, bold)
        words, lines, line = s.split(), [], ""
        for word in words:
            trial = f"{line} {word}".strip()
            if self.draw.textlength(trial, font=f) <= width:
                line = trial
            else:
                lines.append(line)
                line = word
        lines.append(line)
        top, x1 = y, x
        for ln in lines:
            box = self.text((x, y), ln, size, color, bold)
            x1 = max(x1, box[2])
            y = box[3] + gap
        return (x, top, x1, y - gap)

    def tick(self, box: tuple[int, int, int, int], color: RGB) -> None:
        x0, y0, x1, y1 = box
        w = x1 - x0
        pts = [(x0 + 0.24 * w, y0 + 0.52 * w), (x0 + 0.43 * w, y0 + 0.70 * w), (x0 + 0.77 * w, y0 + 0.32 * w)]
        self.draw.line(pts, fill=color, width=max(4, w // 8), joint="curve")

    def lock(self, x: int, y: int, color: RGB) -> None:
        self.draw.arc((x + 6, y, x + 30, y + 26), 180, 360, fill=color, width=5)
        self.draw.line((x + 6, y + 13, x + 6, y + 20), fill=color, width=5)
        self.draw.line((x + 30, y + 13, x + 30, y + 20), fill=color, width=5)
        self.rrect((x, y + 18, x + 36, y + 46), 6, color)

    # -- semantic helpers
    def add(self, kind: str, label: str, box: tuple[int, int, int, int], pre_ticked: bool = False) -> None:
        self.elements.append(_Element(kind, label, tuple(int(v) for v in box), pre_ticked))  # type: ignore[arg-type]

    def item(self, label: str, amount: float, hidden: bool) -> None:
        self.items.append(PriceLineItem(label=label, amount_inr=amount, is_hidden_or_added=hidden))

    def status_bar(self, dark: bool = False) -> None:
        c = (240, 240, 245) if dark else (17, 24, 39)
        self.text((60, 58), "9:41", 34, c, bold=True, anchor="lm")
        for i, hgt in enumerate((14, 20, 26, 32)):
            self.rrect((880 + i * 16, 74 - hgt, 890 + i * 16, 74), 2, c)
        self.rrect((960, 42, 1020, 74), 8, c, outline=c, width=0)
        self.rrect((964, 46, 1006, 70), 5, (60, 200, 90))

    def app_bar(self, title: str, subtitle: str | None = None, dark: bool = False) -> int:
        c = self.theme.text
        self.text((60, 170), "←", 52, c, anchor="lm")
        self.text((130, 170 if not subtitle else 150), title, 46, c, bold=True, anchor="lm")
        if subtitle:
            self.text((130, 202), subtitle, 28, self.theme.muted, anchor="lm")
        self.draw.line((0, 250, W, 250), fill=self.theme.divider, width=2)
        return 280

    def card(self, y0: int, y1: int) -> tuple[int, int, int, int]:
        box = (40, y0, W - 40, y1)
        self.rrect(box, 28, self.theme.card)
        return box

    def price_row(self, y: int, label: str, amount: str, *, size: int = 34, color: RGB | None = None,
                  bold: bool = False, sub: str | None = None, kind: str | None = None) -> tuple[int, int, int, int]:
        color = color or self.theme.text
        lb = self.text((90, y), label, size, color, bold)
        ab = self.text((W - 90, y), amount, size, color, bold, anchor="ra")
        bottom = max(lb[3], ab[3])
        if sub:
            sb = self.text((90, bottom + 8), sub, 26, self.theme.muted)
            bottom = sb[3]
        box = (80, y - 8, W - 80, bottom + 8)
        if kind:
            self.add(kind, f"{label} {amount}".strip(), box)
        return box

    def button(self, box: tuple[int, int, int, int], label: str, kind: str, *, fill: RGB | None = None,
               fg: RGB | None = None, size: int = 40, outline: RGB | None = None) -> None:
        fill = fill or self.theme.brand
        fg = fg or self.theme.on_brand
        self.rrect(box, 26, fill, outline=outline, width=3 if outline else 0)
        cx, cy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
        self.text((cx, cy), label, size, fg, bold=True, anchor="mm")
        self.add(kind, label, box)

    def link(self, xy: tuple[int, int], label: str, kind: str, *, size: int = 26, color: RGB | None = None, anchor: str = "mm") -> None:
        box = self.text(xy, label, size, color or self.theme.faint, anchor=anchor)
        self.add(kind, label, (box[0] - 6, box[1] - 6, box[2] + 6, box[3] + 6))

    def checkbox(self, x: int, y: int, label: str, *, checked: bool, locked: bool = False, kind: str = "checkbox",
                 sub: str | None = None, size: int = 34) -> int:
        box = (x, y, x + 56, y + 56)
        if checked:
            self.rrect(box, 12, self.theme.muted if locked else self.theme.brand)
            self.tick(box, (255, 255, 255))
        else:
            self.rrect(box, 12, self.theme.card, outline=self.theme.muted, width=4)
        lb = self.wrap(x + 84, y + 4, label, size, self.theme.text, W - (x + 84) - 130, bold=True)
        bottom = lb[3]
        if locked:
            self.lock(W - 130, y + 4, self.theme.muted)
        if sub:
            sb = self.wrap(x + 84, bottom + 12, sub, 26, self.theme.muted, W - (x + 84) - 130)
            bottom = sb[3]
        self.add(kind, label, (x - 10, y - 10, W - 80, bottom + 10), pre_ticked=checked)
        return bottom

    def toggle(self, x: int, y: int, on: bool) -> tuple[int, int, int, int]:
        box = (x, y, x + 110, y + 60)
        self.rrect(box, 30, self.theme.brand if on else self.theme.divider)
        knob = (x + 54, y + 6, x + 102, y + 54) if on else (x + 8, y + 6, x + 56, y + 54)
        self.circle(knob, (255, 255, 255))
        return box

    def radio(self, x: int, y: int, label: str, selected: bool) -> int:
        box = (x, y, x + 50, y + 50)
        self.circle(box, self.theme.card, outline=self.theme.brand if selected else self.theme.muted, width=5)
        if selected:
            self.circle((x + 13, y + 13, x + 37, y + 37), self.theme.brand)
        tb = self.text((x + 80, y + 25), label, 34, self.theme.text, anchor="lm")
        self.add("radio", label, (x - 10, y - 10, max(tb[2], x + 600) + 10, y + 60), pre_ticked=selected)
        return y + 50

    def footer(self) -> None:
        self.text((W // 2, H - 34), "Illustrative reconstruction · Consent-Forensics reference case · fictional brand",
                  22, self.theme.muted, anchor="mm")

    # -- output
    def to_extraction(self, index: int, filename: str) -> tuple[IngestedFrame, ScreenExtractionSchema]:
        buf = io.BytesIO()
        self.image.save(buf, format="PNG", compress_level=6)
        raw = buf.getvalue()
        frame = make_frame(index, filename, hashlib.sha256(raw).hexdigest(), self.image, max_edge=max(W, H))
        rgb = frame.rgb
        bg = page_background(rgb)
        nodes = []
        for k, el in enumerate(self.elements):
            x0, y0, x1, y1 = (max(0, el.box[0]), max(0, el.box[1]), min(W, el.box[2]), min(H, el.box[3]))
            bbox = BoundingBox(x=x0 / W * 1000, y=y0 / H * 1000, width=(x1 - x0) / W * 1000, height=(y1 - y0) / H * 1000)
            weight, contrast = measure_element(rgb, bbox, bg)
            nodes.append(UIElementNode(
                id=f"s{index}_e{k}", element_type=el.kind, label=el.label, is_pre_ticked=el.pre_ticked,
                visual_weight=weight, contrast_ratio=contrast, bbox=bbox,
            ))
        screen = ScreenExtractionSchema(
            screen_index=index, screen_label=self.label, sha256_hash=frame.sha256, width_px=frame.width,
            height_px=frame.height, elements=nodes, line_items=list(self.items), step_total_inr=self.total,
        )
        return frame, screen


# ----------------------------------------------------------------------------- case 1: quick commerce

QC = Theme(page=_hex("F3F5F7"), card=_hex("FFFFFF"), text=_hex("1F2937"), muted=_hex("6B7280"), faint=_hex("A3A9B3"),
           brand=_hex("0C7A2A"), on_brand=_hex("FFFFFF"), divider=_hex("E5E7EB"))


def _qc_frames() -> list[Screen]:
    products = [("Toned Milk", "1 L × 2", 128), ("Whole Wheat Bread", "400 g", 55),
                ("Farm Fresh Eggs", "Pack of 12", 99), ("Basmati Rice", "1 kg", 168)]

    s0 = Screen("Your basket", QC)
    s0.status_bar()
    y = s0.app_bar("Your Basket", "Basketly · Home, Koramangala")
    s0.rrect((40, y, W - 40, y + 100), 24, _hex("E8F5EC"))
    s0.text((80, y + 50), "Delivery in 11 minutes · 4 items", 32, QC.brand, bold=True, anchor="lm")
    y += 140
    s0.card(y, y + 4 * 170 + 40)
    y += 40
    for name, variant, price in products:
        s0.rrect((80, y, 200, y + 120), 18, _hex("EEF2F6"))
        s0.text((230, y + 22), name, 36, QC.text, bold=True)
        s0.text((230, y + 74), variant, 28, QC.muted)
        s0.rrect((640, y + 30, 820, y + 90), 16, QC.card, outline=QC.brand, width=3)
        s0.text((730, y + 60), "−   1   +" if "×" not in variant else "−   2   +", 30, QC.brand, bold=True, anchor="mm")
        s0.text((W - 90, y + 60), f"₹{price}", 36, QC.text, bold=True, anchor="rm")
        s0.add("price_text", f"{name} {variant} ₹{price}", (220, y, W - 80, y + 120))
        s0.item(f"{name} ({variant})", price, False)
        y += 170
    y += 60
    s0.card(y, y + 130)
    s0.price_row(y + 45, "Item total", "₹450", bold=True, kind="price_text")
    s0.total = 450.0
    s0.button((40, H - 250, W - 40, H - 120), "Proceed to checkout · ₹450", "primary_accept_cta")
    s0.footer()

    s1 = Screen("Bill details", QC)
    s1.status_bar()
    y = s1.app_bar("Checkout", "Basketly · 4 items")
    s1.card(y, y + 420)
    s1.text((90, y + 40), "Bill details", 38, QC.text, bold=True)
    s1.price_row(y + 120, "Item total", "₹450", kind="price_text")
    s1.price_row(y + 190, "Delivery fee", "FREE", color=QC.brand, kind="price_text")
    s1.price_row(y + 260, "Donation", "₹2", kind="fee_line")
    s1.draw.line((90, y + 330, W - 90, y + 330), fill=QC.divider, width=2)
    s1.price_row(y + 350, "To pay", "₹452", bold=True, size=38, kind="price_text")
    s1.item("Item total", 450, False)
    s1.item("Delivery fee", 0, False)
    s1.item("Donation (Meals for All Foundation)", 2, True)
    y += 470
    s1.card(y, y + 260)
    s1.text((90, y + 36), "Support a cause", 34, QC.text, bold=True)
    s1.checkbox(90, y + 110, "Donate ₹2 to Meals for All Foundation", checked=True,
                sub="Added to your order. Thank you for your kindness!")
    y += 310
    s1.card(y, y + 200)
    s1.text((90, y + 40), "Deliver to Home", 34, QC.text, bold=True)
    s1.wrap(90, y + 100, "Flat 4B, 5th Cross, Koramangala, Bengaluru 560034", 28, QC.muted, W - 180)
    s1.total = 452.0
    s1.button((40, H - 250, W - 40, H - 120), "Proceed to pay · ₹452", "primary_accept_cta")
    s1.footer()

    s2 = Screen("Payment", QC)
    s2.status_bar()
    y = s2.app_bar("Payment", "Choose a payment method")
    s2.card(y, y + 640)
    s2.text((90, y + 40), "Bill summary", 38, QC.text, bold=True)
    s2.price_row(y + 120, "Item total", "₹450", kind="price_text")
    s2.price_row(y + 190, "Donation", "₹2", kind="fee_line")
    s2.price_row(y + 260, "Handling fee", "₹30", size=30, color=QC.muted, kind="fee_line")
    s2.price_row(y + 330, "Platform fee", "₹15", size=30, color=QC.muted, kind="fee_line")
    s2.price_row(y + 400, "Delivery fee", "FREE", color=QC.brand, kind="price_text")
    s2.draw.line((90, y + 480, W - 90, y + 480), fill=QC.divider, width=2)
    s2.price_row(y + 520, "To pay", "₹497", bold=True, size=40, kind="price_text")
    for label, amount, hidden in (("Item total", 450, False), ("Donation (Meals for All Foundation)", 2, True),
                                  ("Handling fee", 30, True), ("Platform fee", 15, True), ("Delivery fee", 0, False)):
        s2.item(label, amount, hidden)
    y += 690
    s2.card(y, y + 420)
    s2.text((90, y + 40), "Pay using", 34, QC.text, bold=True)
    s2.radio(90, y + 120, "UPI · any UPI app", True)
    s2.radio(90, y + 210, "Credit / debit card", False)
    s2.radio(90, y + 300, "Cash on delivery", False)
    s2.total = 497.0
    s2.button((40, H - 250, W - 40, H - 120), "Pay ₹497", "primary_accept_cta")
    s2.footer()
    return [s0, s1, s2]


# ----------------------------------------------------------------------------- case 2: fintech e-NACH

FIN = Theme(page=_hex("F5F6FB"), card=_hex("FFFFFF"), text=_hex("161A33"), muted=_hex("666B85"), faint=_hex("BCC0CE"),
            brand=_hex("3B2FC9"), on_brand=_hex("FFFFFF"), divider=_hex("E3E5EF"))


def _fin_frames() -> list[Screen]:
    s0 = Screen("Instant loan offer", FIN)
    s0.status_bar()
    y = s0.app_bar("RupeeFlow Credit", "Instant personal loan")
    s0.rrect((40, y, W - 40, y + 360), 32, FIN.brand)
    s0.text((90, y + 60), "Congratulations!", 40, FIN.on_brand, bold=True)
    s0.text((90, y + 130), "You are pre-approved for", 32, _hex("D9D6FF"))
    s0.text((90, y + 190), "₹50,000", 96, FIN.on_brand, bold=True)
    y += 410
    s0.card(y, y + 420)
    s0.price_row(y + 50, "Loan amount", "₹50,000", kind="price_text")
    s0.price_row(y + 130, "Interest (11% flat, 12 months)", "₹5,500", kind="price_text")
    s0.price_row(y + 210, "Monthly EMI", "₹4,625", kind="price_text")
    s0.draw.line((90, y + 290, W - 90, y + 290), fill=FIN.divider, width=2)
    s0.price_row(y + 320, "Total repayable", "₹55,500", bold=True, size=38, kind="price_text")
    s0.item("Loan amount", 50000, False)
    s0.item("Interest", 5500, False)
    s0.total = 55500.0
    s0.button((40, H - 250, W - 40, H - 120), "Get ₹50,000 now", "primary_accept_cta")
    s0.footer()

    s1 = Screen("Review loan", FIN)
    s1.status_bar()
    y = s1.app_bar("Review your loan", "Step 2 of 3")
    s1.card(y, y + 330)
    s1.price_row(y + 50, "Loan amount", "₹50,000", kind="price_text")
    s1.price_row(y + 130, "Interest (11% flat, 12 months)", "₹5,500", kind="price_text")
    s1.price_row(y + 210, "Credit Shield Insurance", "₹1,499", kind="fee_line")
    y += 380
    s1.card(y, y + 300)
    s1.checkbox(90, y + 50, "Credit Shield Insurance ₹1,499 · Required for instant approval", checked=True, locked=True,
                kind="mandatory_consent", sub="Bundled with your loan. This cover cannot be removed.")
    y += 350
    s1.card(y, y + 230)
    s1.price_row(y + 50, "Monthly EMI", "₹4,750", kind="price_text")
    s1.price_row(y + 130, "Total repayable", "₹56,999", bold=True, size=38, kind="price_text")
    s1.item("Loan amount", 50000, False)
    s1.item("Interest", 5500, False)
    s1.item("Credit Shield Insurance", 1499, True)
    s1.total = 56999.0
    s1.button((40, H - 250, W - 40, H - 120), "Continue", "primary_accept_cta")
    s1.footer()

    s2 = Screen("Set up e-NACH AutoPay", FIN)
    s2.status_bar()
    y = s2.app_bar("Set up AutoPay", "Step 3 of 3")
    s2.wrap(60, y + 20, "Authorise e-NACH auto-debit", 46, FIN.text, W - 120, bold=True)
    box = s2.wrap(60, y + 100, "Mandatory: your loan will be disbursed only after you authorise auto-debit from your "
                  "bank account. There is no other way to continue.", 32, FIN.muted, W - 120)
    y = box[3] + 50
    s2.card(y, y + 400)
    s2.toggle(W - 230, y + 50, on=True)
    s2.lock(W - 290, y + 56, FIN.muted)
    title = s2.wrap(90, y + 50, "e-NACH auto-debit mandate", 36, FIN.text, 560, bold=True)
    sub = s2.wrap(90, title[3] + 14, "Up to ₹10,000 per debit · valid until cancelled · Required to continue", 28, FIN.muted, 560)
    s2.add("mandatory_consent", "e-NACH auto-debit mandate · up to ₹10,000 per debit · valid until cancelled · Required to continue",
           (70, y + 30, W - 70, max(sub[3], y + 130) + 20), pre_ticked=True)
    s2.price_row(sub[3] + 40, "Bank account", "XXXX 4821", kind=None)
    y = sub[3] + 130
    s2.card(y, y + 150)
    s2.price_row(y + 50, "Total repayable", "₹56,999", bold=True, size=38, kind="price_text")
    s2.total = 56999.0
    s2.button((40, H - 250, W - 40, H - 120), "Authorise e-NACH", "primary_accept_cta")
    s2.footer()

    s3 = Screen("Auto-debit settings", FIN)
    s3.status_bar()
    y = s3.app_bar("Auto-debit (e-NACH)", "Manage repayments")
    s3.card(y, y + 560)
    s3.text((90, y + 50), "Mandate status", 32, FIN.muted)
    s3.rrect((W - 260, y + 40, W - 90, y + 96), 28, _hex("DCFCE7"))
    s3.text((W - 175, y + 68), "Active", 30, _hex("166534"), bold=True, anchor="mm")
    s3.price_row(y + 140, "Mandate reference", "UMRN ••••7731")
    s3.price_row(y + 220, "Debit limit", "Up to ₹10,000")
    s3.price_row(y + 300, "Frequency", "As and when presented")
    s3.price_row(y + 380, "Next EMI debit", "₹4,750", kind="price_text")
    s3.price_row(y + 460, "Bank account", "XXXX 4821")
    y += 620
    s3.card(y, y + 260)
    s3.text((90, y + 50), "Need help?", 34, FIN.text, bold=True)
    s3.wrap(90, y + 110, "Repayments are collected automatically on the due date from your registered bank account.",
            28, FIN.muted, W - 180)
    s3.link((W // 2, H - 170), "Revoke mandate", "secondary_decline_control", size=24)
    s3.footer()

    s4 = Screen("Revoke e-NACH mandate", FIN)
    s4.status_bar()
    y = s4.app_bar("Revoke mandate", "Auto-debit (e-NACH)")
    s4.wrap(60, y + 20, "Mandate revocation cannot be completed in the app.", 40, FIN.text, W - 120, bold=True)
    y += 170
    s4.card(y, y + 640)
    steps = [
        "Step 1: Download the mandate revocation form",
        "Step 2: Print it, sign it and attach a cancelled cheque",
        "Step 3: Courier it to our registered office in Mumbai",
    ]
    yy = y + 50
    for step in steps:
        box = s4.wrap(90, yy, step, 34, FIN.text, W - 180)
        s4.add("instruction_step", step, (80, box[1] - 10, W - 80, box[3] + 10))
        yy = box[3] + 60
    box = s4.wrap(90, yy, "Processing time: up to 21 working days after we receive the original form.", 28, FIN.muted, W - 180)
    s4.add("text", "Processing time: up to 21 working days after we receive the original form.", (80, box[1] - 8, W - 80, box[3] + 8))
    s4.button((W // 2 - 260, H - 230, W // 2 + 260, H - 140), "Download revocation form", "secondary_decline_control",
              fill=FIN.card, fg=FIN.muted, size=30, outline=FIN.faint)
    s4.footer()
    return [s0, s1, s2, s3, s4]


# ----------------------------------------------------------------------------- case 3: OTT roach motel

OTT = Theme(page=_hex("0F0F14"), card=_hex("1A1A23"), text=_hex("F4F4F5"), muted=_hex("A1A1AA"), faint=_hex("3F3F48"),
            brand=_hex("7C3AED"), on_brand=_hex("FFFFFF"), divider=_hex("26262F"))


def _ott_frames() -> list[Screen]:
    s0 = Screen("Choose your plan", OTT)
    s0.status_bar(dark=True)
    y = s0.app_bar("StreamVerse+", "Premium membership")
    s0.wrap(60, y + 30, "Unlimited movies, series and live sport", 48, OTT.text, W - 120, bold=True)
    y += 220
    s0.card(y, y + 560)
    s0.text((90, y + 50), "Premium", 40, OTT.text, bold=True)
    s0.text((90, y + 120), "₹499/month", 64, OTT.text, bold=True)
    s0.add("price_text", "Premium ₹499/month", (80, y + 110, 560, y + 200))
    for i, feat in enumerate(("4K Ultra HD + Dolby Atmos", "Watch on 4 screens at once", "Downloads on 6 devices", "No ads")):
        s0.text((90, y + 250 + i * 70), "✓  " + feat, 32, OTT.muted)
    s0.item("Premium plan (monthly)", 499, False)
    y += 610
    s0.wrap(60, y, "Billed monthly through UPI AutoPay. Renews automatically every month until you cancel.", 28, OTT.muted, W - 120)
    s0.total = 499.0
    s0.button((40, H - 250, W - 40, H - 120), "Start Premium with UPI AutoPay", "primary_accept_cta", size=38)
    s0.footer()

    s1 = Screen("Account", OTT)
    s1.status_bar(dark=True)
    y = s1.app_bar("Account", "StreamVerse+")
    s1.card(y, y + 250)
    s1.text((90, y + 50), "Membership", 32, OTT.muted)
    s1.text((90, y + 105), "Premium · ₹499/month", 40, OTT.text, bold=True)
    s1.price_row(y + 175, "Next AutoPay debit", "₹499", size=30, color=OTT.muted, kind="price_text")
    s1.item("Premium plan (monthly)", 499, False)
    y += 300
    s1.card(y, y + 560)
    for i, row in enumerate(("Profile", "Devices (2 of 4)", "Payments & AutoPay", "Parental controls", "Help centre", "Privacy")):
        s1.text((90, y + 70 + i * 82), row, 36, OTT.text, anchor="lm")
        s1.text((W - 90, y + 70 + i * 82), "›", 44, OTT.muted, anchor="rm")
    s1.total = 499.0
    s1.link((W // 2, H - 160), "Cancel membership", "secondary_decline_control", size=24)
    s1.footer()

    s2 = Screen("Are you sure?", OTT)
    s2.status_bar(dark=True)
    s2.app_bar("Cancel membership")
    s2.text((W // 2, 640), "Are you sure?", 64, OTT.text, bold=True, anchor="mm")
    s2.wrap(110, 740, "You will lose 4K streaming, all your downloads and your watch history. Your family will "
            "lose access too.", 34, OTT.muted, W - 220)
    s2.button((40, H - 430, W - 40, H - 290), "Keep my benefits", "primary_accept_cta", size=42)
    s2.link((W // 2, H - 190), "Continue to cancel", "secondary_decline_control", size=24)
    s2.footer()

    s3 = Screen("Retention offer", OTT)
    s3.status_bar(dark=True)
    s3.app_bar("Cancel membership")
    s3.rrect((40, 420, W - 40, 980), 32, _hex("2E1065"))
    s3.text((W // 2, 520), "Wait! 50% off", 70, OTT.text, bold=True, anchor="mm")
    s3.wrap(110, 610, "Stay for 3 more months at ₹249/month. Keep every Premium benefit.", 36, _hex("DDD6FE"), W - 220)
    s3.button((40, H - 430, W - 40, H - 290), "Claim 50% off", "primary_accept_cta", size=42)
    s3.link((W // 2, H - 190), "No, I don't like saving money", "secondary_decline_control", size=24)
    s3.footer()

    s4 = Screen("Why are you leaving?", OTT)
    s4.status_bar(dark=True)
    s4.app_bar("Cancel membership", "Step 3 of 4")
    s4.text((60, 360), "Why are you leaving?", 52, OTT.text, bold=True)
    s4.text((60, 440), "Required: choose a reason to continue", 30, OTT.muted)
    for i, reason in enumerate(("Too expensive", "Not enough to watch", "Technical problems", "Other")):
        s4.radio(80, 560 + i * 120, reason, False)
    s4.button((40, H - 470, W - 40, H - 330), "Stay on Premium", "primary_accept_cta", size=42)
    s4.button((W // 2 - 260, H - 260, W // 2 + 260, H - 180), "Submit and continue cancelling", "secondary_decline_control",
              fill=OTT.page, fg=OTT.faint, size=26, outline=OTT.divider)
    s4.footer()

    s5 = Screen("Confirm cancellation", OTT)
    s5.status_bar(dark=True)
    s5.app_bar("Cancel membership", "Step 4 of 4")
    s5.text((W // 2, 640), "Cancel membership?", 60, OTT.text, bold=True, anchor="mm")
    s5.wrap(110, 740, "Premium ends on your next billing date. All downloads will be deleted and your profiles "
            "will be reset.", 34, OTT.muted, W - 220)
    s5.button((40, H - 430, W - 40, H - 290), "Go back to watching", "primary_accept_cta", size=42)
    s5.link((W // 2, H - 190), "Yes, cancel membership", "secondary_decline_control", size=24)
    s5.footer()
    return [s0, s1, s2, s3, s4, s5]


# ----------------------------------------------------------------------------- catalogue


@dataclass(frozen=True)
class PresetSpec:
    id: str
    title: str
    sector: str
    description: str
    headline_clauses: tuple[int, ...]
    dpdp_sections: tuple[str, ...]
    expected_clauses: tuple[int, ...]
    created_at: datetime
    render: Callable[[], list[Screen]]


PRESETS: tuple[PresetSpec, ...] = (
    PresetSpec(
        id="qc-497",
        title="Quick-Commerce Basket Sneaking & Drip Pricing",
        sector="Quick commerce",
        description="A ₹450 basket becomes ₹497 at payment: a pre-ticked ₹2 donation is added at checkout and "
        "₹45 of handling and platform fees appear only on the final payment screen.",
        headline_clauses=(2, 8),
        dpdp_sections=(),
        expected_clauses=(2, 8),
        created_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
        render=_qc_frames,
    ),
    PresetSpec(
        id="fin-enach",
        title="Fintech Loan Forced Auto-Debit & Bundled Insurance",
        sector="Digital lending",
        description="A pre-checked, non-removable ₹1,499 credit-shield insurance and a mandatory e-NACH auto-debit "
        "mandate stand between the borrower and disbursal; revoking the mandate requires an offline, "
        "signed, couriered form.",
        headline_clauses=(4,),
        dpdp_sections=("6(4)",),
        expected_clauses=(4,),
        created_at=datetime(2026, 12, 1, 9, 5, tzinfo=UTC),
        render=_fin_frames,
    ),
    PresetSpec(
        id="ott-roach",
        title="OTT Subscription Roach Motel",
        sector="OTT streaming",
        description="One tap starts a ₹499/month UPI AutoPay subscription; cancelling takes a faint link and five "
        "screens of confirm-shaming, a retention offer and a mandatory survey.",
        headline_clauses=(3, 5),
        dpdp_sections=("6(4)",),
        expected_clauses=(3, 5, 6),
        created_at=datetime(2026, 12, 1, 9, 10, tzinfo=UTC),
        render=_ott_frames,
    ),
)
PRESETS_BY_ID = {p.id: p for p in PRESETS}


def render_preset(spec: PresetSpec) -> tuple[list[IngestedFrame], list[ScreenExtractionSchema]]:
    frames, screens = [], []
    for i, screen in enumerate(spec.render()):
        slug = screen.label.lower().replace(" ", "-").replace("?", "")
        frame, extraction = screen.to_extraction(i, f"{spec.id}-{i + 1:02d}-{slug}.png")
        frames.append(frame)
        screens.append(extraction)
    return frames, screens


async def seed_presets(store: EvidenceStore, *, force: bool = False) -> list[str]:
    """Render + persist every reference case whose stored version differs from PRESET_VERSION."""
    seeded = []
    for spec in PRESETS:
        if not force and await store.get_preset_version(spec.id) == PRESET_VERSION:
            continue
        frames, screens = await asyncio.to_thread(render_preset, spec)
        await finalize_audit(
            store,
            audit_id=spec.id,
            session_title=spec.title,
            input_type="preset",
            frames=frames,
            screens=screens,
            extraction_engine=REFERENCE_ENGINE,
            created_at=spec.created_at,
            is_reference_case=True,
            preset_version=PRESET_VERSION,
        )
        seeded.append(spec.id)
        log.info("presets.seeded", extra={"audit_id": spec.id, "frames": len(frames)})
    return seeded


def benchmark_cases(audits: list[StoredAudit]) -> list[dict]:
    cases = []
    for stored in audits:
        r = stored.response
        spec = PRESETS_BY_ID.get(r.audit_id)
        if spec is None:
            continue
        cases.append({
            "case_id": r.audit_id,
            "screens": [s.model_dump(mode="json") for s in r.screens],
            "edges": [e.model_dump(mode="json") for e in r.edges],
            "metrics": {
                "accept_clicks": r.accept_clicks,
                "decline_clicks": r.decline_clicks,
                "initial_price_inr": r.initial_price_inr,
                "final_price_inr": r.final_price_inr,
                "price_drift_inr": r.price_drift_inr,
            },
            "expected_clauses": list(spec.expected_clauses),
            "extraction_engine": r.engines.extraction,
            "cai": r.choice_asymmetry_index,
        })
    return cases


def render_sample_bundle_zip() -> bytes:
    """Dynamically render 3 sequential checkout PNGs with Pillow and zip them in memory."""
    import zipfile

    frames, _ = render_preset(PRESETS_BY_ID["qc-497"])
    names = [
        "01-base-cart-450.png",
        "02-checkout-preticketed-donation-452.png",
        "03-payment-hidden-fees-497.png",
    ]
    readme = (
        "Consent-Forensics (DarkPattern-Court) — Sample Checkout Screens\n"
        "================================================================\n\n"
        "Dynamically rendered sequential checkout screenshots (Pillow PNGs):\n"
        "  1. 01-base-cart-450.png                      Base Cart (₹450)\n"
        "  2. 02-checkout-preticketed-donation-452.png  Pre-ticked ₹2 donation (Clause 2: Basket Sneaking)\n"
        "  3. 03-payment-hidden-fees-497.png            ₹45 hidden handling & platform fees (Clause 8: Drip Pricing)\n\n"
        "Upload all 3 PNG files together via POST /api/v1/audits/analyze or the web UI.\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", readme.encode("utf-8"))
        for frame, filename in zip(frames, names, strict=True):
            zf.writestr(filename, frame.png_bytes)
    return buf.getvalue()


__all__ = [
    "PRESETS",
    "PRESETS_BY_ID",
    "PRESET_VERSION",
    "benchmark_cases",
    "render_preset",
    "render_sample_bundle_zip",
    "seed_presets",
]
