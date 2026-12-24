from io import BytesIO
from pathlib import Path
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    HRFlowable,
    Image,
)
from PIL import Image as PILImage

from models import Invoice


# CloudBill Light Architectural Palette
TEAL_PRIMARY = colors.HexColor("#0F766E")
TEAL_TINT = colors.HexColor("#F0FDFA")
SLATE_DARK = colors.HexColor("#0F172A")
SLATE_BODY = colors.HexColor("#334155")
SLATE_MUTED = colors.HexColor("#64748B")
BORDER_HAIRLINE = colors.HexColor("#E2E8F0")
BG_SUBTLE = colors.HexColor("#F8FAFC")
EMERALD_INK = colors.HexColor("#047857")
EMERALD_BG = colors.HexColor("#ECFDF5")
AMBER_INK = colors.HexColor("#B45309")
AMBER_BG = colors.HexColor("#FFFBEB")


def _fmt_inr(amount: float) -> str:
    return f"INR {amount:,.2f}"


def _fmt_usd(amount: float) -> str:
    return f"${amount:,.2f}"


def generate_invoice_pdf(invoice: Invoice) -> bytes:
    """Generate a clean Swiss-editorial PDF invoice or verified payment receipt via ReportLab."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=f"CloudBill {invoice.invoice_number}",
    )

    styles = getSampleStyleSheet()
    brand_style = ParagraphStyle(
        "Brand",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=17,
        textColor=SLATE_DARK,
        leading=22,
    )
    subtitle_style = ParagraphStyle(
        "Subtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        textColor=SLATE_MUTED,
        leading=13,
    )
    heading_style = ParagraphStyle(
        "SectionHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        textColor=TEAL_PRIMARY,
        leading=12,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "Body",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        textColor=SLATE_BODY,
        leading=14,
    )
    body_bold = ParagraphStyle(
        "BodyBold",
        parent=body_style,
        fontName="Helvetica-Bold",
        textColor=SLATE_DARK,
    )
    mono_right = ParagraphStyle(
        "MonoRight",
        parent=styles["Normal"],
        fontName="Courier-Bold",
        fontSize=9,
        textColor=SLATE_DARK,
        alignment=2,
        leading=13,
    )
    mono_small = ParagraphStyle(
        "MonoSmall",
        parent=styles["Normal"],
        fontName="Courier",
        fontSize=8.5,
        textColor=SLATE_BODY,
        leading=12,
    )

    story = []
    doc_type = "PAYMENT RECEIPT" if invoice.status == "PAID" else "TAX INVOICE"
    status_label = "PAID & VERIFIED" if invoice.status == "PAID" else invoice.status

    # Header Banner (include NN Shah & Co client logo when applicable)
    logo_path = Path(__file__).resolve().parent.parent / "static" / "img" / "nn_shah_logo_3d.png"
    left_brand_el = Paragraph("CloudBill Portal", brand_style)
    if "shah" in (invoice.client.company_name or "").lower() and logo_path.exists():
        try:
            with PILImage.open(logo_path) as im:
                w_px, h_px = im.size
            target_h = 11 * mm
            target_w = min(92 * mm, target_h * (w_px / float(h_px)))
            target_h = target_w * (h_px / float(w_px))
            left_brand_el = Image(str(logo_path), width=target_w, height=target_h)
            left_brand_el.hAlign = "LEFT"
        except Exception:
            left_brand_el = Paragraph("CloudBill Portal", brand_style)

    header_table = Table(
        [
            [
                left_brand_el,
                Paragraph(
                    f"<font color='#0F766E'><b>{doc_type}</b></font><br/>"
                    f"<font name='Courier-Bold' size='11' color='#0F172A'>{invoice.invoice_number}</font>",
                    ParagraphStyle("RightH", parent=body_style, alignment=2),
                ),
            ],
            [
                Paragraph("Cloud Infrastructure & AI Platform Billing", subtitle_style),
                Paragraph(
                    f"Status: <b>{status_label}</b>",
                    ParagraphStyle(
                        "StatusBadge",
                        parent=subtitle_style,
                        alignment=2,
                        textColor=EMERALD_INK if invoice.status == "PAID" else AMBER_INK,
                    ),
                ),
            ],
        ],
        colWidths=[105 * mm, 69 * mm],
    )
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
            ]
        )
    )
    story.append(header_table)
    story.append(Spacer(1, 5 * mm))
    story.append(HRFlowable(width="100%", thickness=1.2, color=TEAL_PRIMARY, spaceAfter=6 * mm))

    # Client & Invoice Metadata Grid
    client = invoice.client
    gst_line = f"GSTIN: {client.gstin}" if client.gstin else "GST: Not Applicable"
    billed_to_html = (
        f"<b>{client.company_name}</b><br/>"
        f"{client.name}<br/>"
        f"{client.email}<br/>"
        f"{client.billing_address or 'India'}<br/>"
        f"<font color='#64748B'>{gst_line}</font>"
    )
    meta_html = (
        f"<b>Billing Period:</b> {invoice.billing_month}<br/>"
        f"<b>Issue Date:</b> {invoice.issue_date.strftime('%d %b %Y')}<br/>"
        f"<b>Due Date:</b> {invoice.due_date.strftime('%d %b %Y')}<br/>"
        f"<b>Currency:</b> INR"
    )

    meta_table = Table(
        [
            [Paragraph("BILLED TO", heading_style), Paragraph("INVOICE DETAILS", heading_style)],
            [Paragraph(billed_to_html, body_style), Paragraph(meta_html, body_style)],
        ],
        colWidths=[96 * mm, 78 * mm],
    )
    meta_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 3),
            ]
        )
    )
    story.append(meta_table)
    story.append(Spacer(1, 7 * mm))

    # Line Items Table (Client-facing: clean blended Managed Cloud & AI Platform services, no exposed dev fee)
    story.append(Paragraph("ITEMIZED PROJECT & PLATFORM SERVICES", heading_style))
    rows = [
        [
            Paragraph("<b>Project &amp; Service Description</b>", body_bold),
            Paragraph("<b>Category</b>", body_bold),
            Paragraph("<b>Amount (INR)</b>", ParagraphStyle("TH4", parent=body_bold, alignment=2)),
        ]
    ]

    for item in invoice.items:
        if item.item_type == "PROJECT_USAGE":
            meta = item.meta
            sub_parts = ["Managed cloud hosting, database, networking &amp; continuous platform operations"]
            if meta.get("period_start") and meta.get("period_end"):
                sub_parts.insert(0, f"Period: {meta['period_start']} to {meta['period_end']}")
            p_tok = meta.get("prompt_tokens", 0)
            o_tok = meta.get("output_tokens", 0)
            if p_tok or o_tok:
                sub_parts.append(f"AI tokens: {p_tok:,} in / {o_tok:,} out")
            desc_html = (
                f"<b>{meta.get('project_name') or item.description}</b><br/>"
                f"<font size='8' color='#64748B'>{' | '.join(sub_parts)}</font>"
            )
            rows.append(
                [
                    Paragraph(desc_html, body_style),
                    Paragraph("Cloud &amp; AI Platform", body_style),
                    Paragraph(_fmt_inr(item.amount_inr), mono_right),
                ]
            )
        else:
            rows.append(
                [
                    Paragraph(f"<b>{item.description}</b>", body_style),
                    Paragraph("Additional Service", body_style),
                    Paragraph(_fmt_inr(item.amount_inr), mono_right),
                ]
            )

    items_table = Table(
        rows,
        colWidths=[106 * mm, 36 * mm, 32 * mm],
        repeatRows=1,
    )
    items_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), BG_SUBTLE),
                ("LINEABOVE", (0, 0), (-1, 0), 0.75, BORDER_HAIRLINE),
                ("LINEBELOW", (0, 0), (-1, 0), 0.75, BORDER_HAIRLINE),
                ("LINEBELOW", (0, 1), (-1, -1), 0.5, BORDER_HAIRLINE),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(items_table)
    story.append(Spacer(1, 6 * mm))

    # Totals Box (Right-aligned)
    totals_rows = [
        ["", "Subtotal", _fmt_inr(invoice.subtotal_inr)],
    ]
    if invoice.gst_enabled:
        totals_rows.append(["", f"GST ({invoice.gst_pct:.1f}%)", _fmt_inr(invoice.gst_amount_inr)])
    else:
        totals_rows.append(["", "GST (Exempt / Disabled)", _fmt_inr(0.0)])
    totals_rows.append(["", "Grand Total", _fmt_inr(invoice.total_inr)])

    totals_table = Table(
        [
            [
                "",
                Paragraph(r[1], body_bold if idx == len(totals_rows) - 1 else body_style),
                Paragraph(
                    r[2],
                    ParagraphStyle(
                        "GrandTot",
                        parent=mono_right,
                        fontSize=11 if idx == len(totals_rows) - 1 else 9.5,
                        textColor=TEAL_PRIMARY if idx == len(totals_rows) - 1 else SLATE_DARK,
                    ),
                ),
            ]
            for idx, r in enumerate(totals_rows)
        ],
        colWidths=[92 * mm, 46 * mm, 36 * mm],
    )
    totals_table.setStyle(
        TableStyle(
            [
                ("TOPPADDING", (1, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (1, 0), (-1, -1), 5),
                ("LINEABOVE", (1, -1), (-1, -1), 1.0, TEAL_PRIMARY),
                ("BACKGROUND", (1, -1), (-1, -1), TEAL_TINT),
                ("LEFTPADDING", (1, -1), (-1, -1), 6),
                ("RIGHTPADDING", (1, -1), (-1, -1), 6),
            ]
        )
    )
    story.append(totals_table)
    story.append(Spacer(1, 8 * mm))

    # Verified Payment Receipt Box if Paid
    verified_payment = invoice.latest_verified_payment
    if invoice.status == "PAID" and verified_payment is not None:
        paid_time = (
            verified_payment.paid_at.strftime("%d %b %Y, %H:%M UTC")
            if verified_payment.paid_at
            else "Confirmed"
        )
        receipt_box = Table(
            [
                [
                    Paragraph(
                        f"<font color='#047857'><b>PAYMENT CONFIRMED & WEBHOOK VERIFIED</b></font><br/>"
                        f"Gateway: <b>{verified_payment.gateway.title()}</b> ({verified_payment.mode.upper()} mode) &nbsp;|&nbsp; "
                        f"Payment ID: <font name='Courier'>{verified_payment.gateway_payment_id}</font><br/>"
                        f"Order Reference: <font name='Courier'>{verified_payment.gateway_order_id}</font> &nbsp;|&nbsp; "
                        f"Verified At: {paid_time}",
                        body_style,
                    )
                ]
            ],
            colWidths=[174 * mm],
        )
        receipt_box.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), EMERALD_BG),
                    ("BOX", (0, 0), (-1, -1), 0.75, EMERALD_INK),
                    ("TOPPADDING", (0, 0), (-1, -1), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ]
            )
        )
        story.append(receipt_box)
        story.append(Spacer(1, 5 * mm))

    if invoice.notes:
        story.append(Paragraph("NOTES", heading_style))
        story.append(Paragraph(invoice.notes, body_style))
        story.append(Spacer(1, 4 * mm))

    # Optional Due Diligence / Project Case Completion & AI Scan Activity Annexure
    for item in invoice.items:
        report = item.meta.get("activity_report") if item.item_type == "PROJECT_USAGE" else None
        if not report or not isinstance(report, dict) or not report.get("summary"):
            continue

        s = report["summary"]
        cum = report.get("cumulative") or {}
        proj_label = (item.meta.get("project_name") or item.description or "PROJECT").upper()
        period_str = f"{report.get('period_start', '')} to {report.get('period_end', '')}"
        is_pages_only = report.get("report_type") == "pages_only"

        story.append(Spacer(1, 3 * mm))
        story.append(HRFlowable(width="100%", thickness=0.8, color=BORDER_HAIRLINE, spaceAfter=4 * mm))

        if is_pages_only:
            story.append(
                Paragraph(
                    f"{proj_label} — AI DOCUMENT SCAN SUMMARY ({period_str})",
                    heading_style,
                )
            )
            story.append(
                Paragraph(
                    f"<b>Total Document Pages AI-Scanned:</b> {int(s.get('pages_scanned', 0)):,} pages",
                    body_style,
                )
            )
            story.append(Spacer(1, 3 * mm))
            active_days = [d for d in report.get("date_wise", []) if int(d.get("pages_scanned", 0)) > 0]
            rows_to_show = active_days if active_days else report.get("date_wise", [])
            pg_rows = [
                [
                    Paragraph("<b>Date</b>", body_bold),
                    Paragraph("<b>Scanned Pages</b>", ParagraphStyle("PGH2", parent=body_bold, alignment=2)),
                ]
            ]
            mono_cell = ParagraphStyle("PGMono", parent=mono_small, alignment=2)
            for d in rows_to_show:
                pg_rows.append(
                    [
                        Paragraph(str(d.get("label") or d.get("date", "")), mono_small),
                        Paragraph(f"{int(d.get('pages_scanned', 0)):,}", mono_cell),
                    ]
                )
            pg_rows.append(
                [
                    Paragraph("<b>TOTAL</b>", body_bold),
                    Paragraph(
                        f"<b>{int(s.get('pages_scanned', 0)):,}</b>",
                        ParagraphStyle("PGTotPages", parent=mono_right, textColor=TEAL_PRIMARY),
                    ),
                ]
            )
            pg_table = Table(pg_rows, colWidths=[114 * mm, 60 * mm], repeatRows=1)
            pg_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), BG_SUBTLE),
                        ("LINEABOVE", (0, 0), (-1, 0), 0.75, BORDER_HAIRLINE),
                        ("LINEBELOW", (0, 0), (-1, 0), 0.75, BORDER_HAIRLINE),
                        ("LINEBELOW", (0, 1), (-1, -2), 0.4, BORDER_HAIRLINE),
                        ("LINEABOVE", (0, -1), (-1, -1), 0.9, TEAL_PRIMARY),
                        ("BACKGROUND", (0, -1), (-1, -1), TEAL_TINT),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                        ("LEFTPADDING", (0, 0), (-1, -1), 5),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ]
                )
            )
            story.append(pg_table)
            story.append(Spacer(1, 4 * mm))
            continue

        story.append(
            Paragraph(
                f"{proj_label} — CASE COMPLETION &amp; AI SCAN ACTIVITY ({period_str})",
                heading_style,
            )
        )

        summary_html = (
            f"<b>Cases Created:</b> {s.get('cases_created', 0)} "
            f"({s.get('cases_completed_of_created', 0)} certified, {s.get('pending_total', 0)} pending: "
            f"{s.get('pending_ca_review', 0)} CA Review, {s.get('pending_in_progress', 0)} In Progress, "
            f"{s.get('pending_assigned', 0)} Assigned)<br/>"
            f"<b>Reports Certified in Period:</b> {s.get('reports_certified_unique', 0)} unique cases (incl. carry-forward) &nbsp;|&nbsp; "
            f"<b>Cases AI-Scanned:</b> {s.get('cases_scanned_unique', 0)} unique &nbsp;|&nbsp; "
            f"<b>Pages AI-Scanned:</b> {int(s.get('pages_scanned', 0)):,}"
        )
        story.append(Paragraph(summary_html, body_style))
        story.append(Spacer(1, 3 * mm))

        act_rows = [
            [
                Paragraph("<b>Date</b>", body_bold),
                Paragraph("<b>Created</b>", ParagraphStyle("ARH1", parent=body_bold, alignment=2)),
                Paragraph("<b>Certified</b>", ParagraphStyle("ARH2", parent=body_bold, alignment=2)),
                Paragraph("<b>Cases Scanned</b>", ParagraphStyle("ARH3", parent=body_bold, alignment=2)),
                Paragraph("<b>Scanned Pages</b>", ParagraphStyle("ARH4", parent=body_bold, alignment=2)),
            ]
        ]
        mono_cell = ParagraphStyle("ARMono", parent=mono_small, alignment=2)
        for d in report.get("date_wise", []):
            act_rows.append(
                [
                    Paragraph(str(d.get("label") or d.get("date", "")), mono_small),
                    Paragraph(str(d.get("created", 0)), mono_cell),
                    Paragraph(str(d.get("certified", 0)), mono_cell),
                    Paragraph(str(d.get("cases_scanned", 0)), mono_cell),
                    Paragraph(f"{int(d.get('pages_scanned', 0)):,}", mono_cell),
                ]
            )
        act_rows.append(
            [
                Paragraph("<b>TOTAL</b>", body_bold),
                Paragraph(f"<b>{s.get('cases_created', 0)}</b>", mono_right),
                Paragraph(f"<b>{s.get('reports_certified_unique', 0)}</b>", mono_right),
                Paragraph(f"<b>{s.get('cases_scanned_unique', 0)} (uniq)</b>", mono_right),
                Paragraph(
                    f"<b>{int(s.get('pages_scanned', 0)):,}</b>",
                    ParagraphStyle("ARTotPages", parent=mono_right, textColor=TEAL_PRIMARY),
                ),
            ]
        )

        act_table = Table(
            act_rows,
            colWidths=[42 * mm, 28 * mm, 30 * mm, 36 * mm, 38 * mm],
            repeatRows=1,
        )
        act_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), BG_SUBTLE),
                    ("LINEABOVE", (0, 0), (-1, 0), 0.75, BORDER_HAIRLINE),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.75, BORDER_HAIRLINE),
                    ("LINEBELOW", (0, 1), (-1, -2), 0.4, BORDER_HAIRLINE),
                    ("LINEABOVE", (0, -1), (-1, -1), 0.9, TEAL_PRIMARY),
                    ("BACKGROUND", (0, -1), (-1, -1), TEAL_TINT),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]
            )
        )
        story.append(act_table)
        story.append(Spacer(1, 3 * mm))

        if cum.get("grand_total"):
            prev_p = cum.get("previous_period") or {}
            curr_p = cum.get("current_period") or {}
            gt_p = cum.get("grand_total") or {}
            cum_lines = []
            if prev_p.get("end"):
                cum_lines.append(
                    f"Previous Period ({prev_p.get('start')} to {prev_p.get('end')}): "
                    f"{prev_p.get('created', 0)} Created | {prev_p.get('certified', 0)} Certified | "
                    f"{int(prev_p.get('pages_scanned', 0)):,} Scanned Pages"
                )
            cum_lines.append(
                f"Current Period ({curr_p.get('start')} to {curr_p.get('end')}): "
                f"{curr_p.get('created', 0)} Created | {curr_p.get('certified', 0)} Certified | "
                f"{int(curr_p.get('pages_scanned', 0)):,} Scanned Pages"
            )
            cum_lines.append(
                f"<b>Grand Total ({gt_p.get('start')} to {gt_p.get('end')}): "
                f"{gt_p.get('created', 0)} Created | {gt_p.get('certified', 0)} Certified | "
                f"{int(gt_p.get('pages_scanned', 0)):,} Scanned Pages</b>"
            )
            story.append(Paragraph("<br/>".join(cum_lines), subtitle_style))
            story.append(Spacer(1, 4 * mm))

    story.append(
        Paragraph(
            f"Reference Token: {invoice.public_token} | Generated by CloudBill Portal",
            mono_small,
        )
    )

    doc.build(story)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
