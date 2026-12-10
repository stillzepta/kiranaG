"""Pure-Python PDF invoice generator for Sharma Kirana Store bills."""

from __future__ import annotations

import textwrap
from datetime import datetime
from typing import Any


def _pdf_safe(text: Any) -> str:
    """Sanitize text to WinAnsi-safe ASCII for built-in PDF Helvetica fonts."""
    s = str(text or "")
    s = (
        s.replace("₹", "Rs. ")
        .replace("×", "x")
        .replace("—", "-")
        .replace("–", "-")
        .replace("•", "-")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
    )
    return s.encode("latin-1", "replace").decode("latin-1")


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _money(val: Any) -> str:
    try:
        num = float(val or 0)
    except (TypeError, ValueError):
        num = 0.0
    if abs(num - round(num)) < 1e-6:
        return f"Rs. {int(round(num))}"
    return f"Rs. {num:.2f}"


def _format_date(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return datetime.now().strftime("%d %b %Y, %I:%M %p")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y, %I:%M %p")
    except ValueError:
        return s[:19]


def _status_label(bill: dict[str, Any]) -> str:
    status = str(bill.get("status") or "confirmed").lower()
    mode = str(bill.get("payment_mode") or "UPI/Cash")
    if status == "paid":
        return f"Paid - {mode}"
    if status == "udhaar":
        return "Shop Udhaar (Pay Later)"
    if status == "takeaway_packing":
        return "Take Away (Payment Pending)"
    return f"Pending - {mode}"


def _build_pdf_document(content_stream: str) -> bytes:
    """Wrap one A4 PDF page content stream into a valid PDF 1.4 binary."""
    stream_bytes = content_stream.encode("latin-1")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n"
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> "
            b"/Contents 6 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n",
        (
            f"6 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    buf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def render_bill_pdf(bill: dict[str, Any]) -> bytes:
    """Render an itemized Sharma Kirana Store bill dictionary into PDF bytes."""
    bill_id = _pdf_safe(bill.get("bill_id") or bill.get("id") or "BILL")
    customer_name = _pdf_safe(bill.get("customer_name") or bill.get("customer_phone") or "Customer")
    customer_phone = _pdf_safe(bill.get("customer_phone") or "")
    date_str = _pdf_safe(_format_date(bill.get("created_at")))
    status_str = _pdf_safe(_status_label(bill))

    items = bill.get("items") or bill.get("items_json") or []
    total_val = bill.get("total")
    if total_val is None and bill.get("total_paise") is not None:
        total_val = int(bill["total_paise"]) / 100.0
    subtotal_val = bill.get("subtotal")
    if subtotal_val is None:
        subtotal_val = (int(bill["subtotal_paise"]) / 100.0) if bill.get("subtotal_paise") is not None else total_val
    discount_val = bill.get("discount") or 0

    cmds: list[str] = []

    def text(x: float, y: float, s: str, size: int = 10, bold: bool = False, rgb: tuple[float, float, float] = (0.12, 0.14, 0.18)) -> None:
        font = "F2" if bold else "F1"
        safe = _pdf_escape(_pdf_safe(s))
        cmds.append(f"BT /{font} {size} Tf {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg 1 0 0 1 {x:.1f} {y:.1f} Tm ({safe}) Tj ET")

    def rect(x: float, y: float, w: float, h: float, fill: tuple[float, float, float] | None = None, stroke: tuple[float, float, float] | None = None) -> None:
        if fill:
            cmds.append(f"{fill[0]:.3f} {fill[1]:.3f} {fill[2]:.3f} rg {x:.1f} {y:.1f} {w:.1f} {h:.1f} re f")
        if stroke:
            cmds.append(f"0.8 w {stroke[0]:.3f} {stroke[1]:.3f} {stroke[2]:.3f} RG {x:.1f} {y:.1f} {w:.1f} {h:.1f} re S")

    def line(x1: float, y1: float, x2: float, y2: float, rgb: tuple[float, float, float] = (0.82, 0.85, 0.89)) -> None:
        cmds.append(f"0.8 w {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S")

    # Header banner
    rect(40, 725, 515, 76, fill=(0.03, 0.37, 0.33))
    text(58, 770, "SHARMA KIRANA STORE", size=18, bold=True, rgb=(1, 1, 1))
    text(58, 748, "Smart Neighbourhood Kirana  |  Customer Invoice / Cash Memo", size=10, rgb=(0.82, 0.96, 0.90))
    text(435, 770, bill_id, size=14, bold=True, rgb=(1, 1, 1))
    text(435, 748, "TAX / RETAIL BILL", size=9, rgb=(0.82, 0.96, 0.90))

    # Customer & Invoice metadata box
    rect(40, 645, 515, 66, fill=(0.97, 0.98, 0.99), stroke=(0.86, 0.89, 0.92))
    cust_line = f"{customer_name} ({customer_phone})" if customer_phone and customer_phone != customer_name else customer_name
    text(54, 690, "BILLED TO", size=8, bold=True, rgb=(0.42, 0.47, 0.54))
    text(54, 673, cust_line, size=11, bold=True)
    text(54, 656, f"Payment Status: {status_str}", size=9, rgb=(0.25, 0.30, 0.36))

    text(355, 690, "BILL DETAILS", size=8, bold=True, rgb=(0.42, 0.47, 0.54))
    text(355, 673, f"Bill No: {bill_id}", size=10, bold=True)
    text(355, 656, f"Date: {date_str}", size=9, rgb=(0.25, 0.30, 0.36))

    # Table header
    y = 605.0
    rect(40, y, 515, 24, fill=(0.92, 0.94, 0.96), stroke=(0.82, 0.85, 0.89))
    text(50, y + 8, "#", size=9, bold=True)
    text(78, y + 8, "ITEM DESCRIPTION", size=9, bold=True)
    text(355, y + 8, "QTY", size=9, bold=True)
    text(412, y + 8, "RATE", size=9, bold=True)
    text(486, y + 8, "AMOUNT", size=9, bold=True)
    y -= 22

    # Item rows
    if not items:
        text(54, y + 4, "No itemized breakdown recorded.", size=10, rgb=(0.45, 0.49, 0.55))
        y -= 24
    else:
        for idx, item in enumerate(items, 1):
            name = _pdf_safe(item.get("name") or "Item")
            qty = int(item.get("qty") or item.get("quantity") or 1)
            unit_price = item.get("unit_price")
            if unit_price is None and item.get("unit_price_paise") is not None:
                unit_price = int(item["unit_price_paise"]) / 100.0
            line_total = item.get("line_total")
            if line_total is None and item.get("line_total_paise") is not None:
                line_total = int(item["line_total_paise"]) / 100.0
            if line_total is None and unit_price is not None:
                line_total = float(unit_price) * qty

            wrapped = textwrap.wrap(name, width=42) or [name]
            row_h = max(22, 14 * len(wrapped) + 8)
            if y - row_h < 130:
                break
            if idx % 2 == 0:
                rect(40, y - row_h + 18, 515, row_h, fill=(0.985, 0.99, 0.995))

            text(50, y + 2, str(idx), size=9)
            for li, chunk in enumerate(wrapped):
                text(78, y + 2 - (li * 13), chunk, size=9)
            text(360, y + 2, str(qty), size=9)
            text(412, y + 2, _money(unit_price or 0), size=9)
            text(486, y + 2, _money(line_total or 0), size=9, bold=True)
            line(40, y - row_h + 18, 555, y - row_h + 18, rgb=(0.90, 0.92, 0.94))
            y -= row_h

    # Totals box
    delivery_val = sum(
        float(
            item.get("line_total")
            if item.get("line_total") is not None
            else (int(item.get("line_total_paise") or 0) / 100.0)
        )
        for item in items
        if item.get("product_id") == "delivery_fee"
    )
    y -= 10
    if delivery_val > 0:
        box_y = max(110.0, y - 78)
        rect(330, box_y, 225, 84, fill=(0.96, 0.98, 0.97), stroke=(0.74, 0.85, 0.80))
        text(344, box_y + 62, "Subtotal:", size=9, rgb=(0.35, 0.40, 0.46))
        text(486, box_y + 62, _money(subtotal_val), size=9)
        text(344, box_y + 46, "Delivery Fee:", size=9, rgb=(0.35, 0.40, 0.46))
        text(486, box_y + 46, _money(delivery_val), size=9)
        text(344, box_y + 30, "Discount:", size=9, rgb=(0.35, 0.40, 0.46))
        text(486, box_y + 30, _money(discount_val), size=9)
        line(342, box_y + 22, 543, box_y + 22, rgb=(0.74, 0.85, 0.80))
        text(344, box_y + 7, "GRAND TOTAL:", size=11, bold=True, rgb=(0.03, 0.37, 0.33))
        text(480, box_y + 7, _money(total_val), size=11, bold=True, rgb=(0.03, 0.37, 0.33))
    else:
        box_y = max(110.0, y - 62)
        rect(330, box_y, 225, 68, fill=(0.96, 0.98, 0.97), stroke=(0.74, 0.85, 0.80))
        text(344, box_y + 46, "Subtotal:", size=9, rgb=(0.35, 0.40, 0.46))
        text(486, box_y + 46, _money(subtotal_val), size=9)
        text(344, box_y + 30, "Discount:", size=9, rgb=(0.35, 0.40, 0.46))
        text(486, box_y + 30, _money(discount_val), size=9)
        line(342, box_y + 22, 543, box_y + 22, rgb=(0.74, 0.85, 0.80))
        text(344, box_y + 7, "GRAND TOTAL:", size=11, bold=True, rgb=(0.03, 0.37, 0.33))
        text(480, box_y + 7, _money(total_val), size=11, bold=True, rgb=(0.03, 0.37, 0.33))

    # Footer
    line(40, 74, 555, 74)
    text(40, 56, "Thank you for shopping at Sharma Kirana Store!", size=9, bold=True, rgb=(0.25, 0.30, 0.36))
    text(40, 42, "Generated digitally via Apna Kirana AI", size=8, rgb=(0.48, 0.53, 0.59))

    return _build_pdf_document("\n".join(cmds))
