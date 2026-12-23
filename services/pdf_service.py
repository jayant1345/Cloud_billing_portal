from io import BytesIO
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
)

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

    # Header Banner
    header_table = Table(
        [
            [
                Paragraph("CloudBill Portal", brand_style),
                Paragraph(
                    f"<font color='#0F766E'><b>{doc_type}</b></font><br/>"
                    f"<font name='Courier-Bold' size='11' color='#0F172A'>{invoice.invoice_number}</font>",
                    ParagraphStyle("RightH", parent=body_style, alignment=2),
                ),
            ],
            [
                Paragraph("Cloud Infrastructure & AI Usage Billing", subtitle_style),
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
        f"<b>FX Rate Applied:</b> 1 USD = INR {invoice.fx_rate:.2f}"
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

    # Line Items Table
    story.append(Paragraph("ITEMIZED PROJECT & SERVICE BREAKDOWN", heading_style))
    rows = [
        [
            Paragraph("<b>Description & Usage Details</b>", body_bold),
            Paragraph("<b>Cloud (USD)</b>", ParagraphStyle("TH1", parent=body_bold, alignment=2)),
            Paragraph("<b>FX & Markup</b>", ParagraphStyle("TH2", parent=body_bold, alignment=2)),
            Paragraph("<b>Dev Fee</b>", ParagraphStyle("TH3", parent=body_bold, alignment=2)),
            Paragraph("<b>Amount (INR)</b>", ParagraphStyle("TH4", parent=body_bold, alignment=2)),
        ]
    ]

    for item in invoice.items:
        if item.item_type == "PROJECT_USAGE":
            meta = item.meta
            tokens_info = ""
            p_tok = meta.get("prompt_tokens", 0)
            o_tok = meta.get("output_tokens", 0)
            if p_tok or o_tok:
                tokens_info = f"<br/><font size='8' color='#64748B'>Tokens: {p_tok:,} in / {o_tok:,} out</font>"
            desc_html = (
                f"<b>{meta.get('project_name') or item.description}</b><br/>"
                f"<font size='8' color='#64748B'>Railway: {_fmt_usd(item.railway_usd)} | "
                f"AI Studio: {_fmt_usd(item.ai_studio_usd)}</font>{tokens_info}"
            )
            cloud_total_usd = item.railway_usd + item.ai_studio_usd
            rows.append(
                [
                    Paragraph(desc_html, body_style),
                    Paragraph(_fmt_usd(cloud_total_usd), mono_right),
                    Paragraph(f"x{item.fx_rate:.2f} +{item.markup_pct:.1f}%", mono_right),
                    Paragraph(_fmt_inr(item.monthly_dev_fee_inr), mono_right),
                    Paragraph(_fmt_inr(item.amount_inr), mono_right),
                ]
            )
        else:
            rows.append(
                [
                    Paragraph(
                        f"<b>{item.description}</b><br/><font size='8' color='#64748B'>One-Time Development Item</font>",
                        body_style,
                    ),
                    Paragraph("-", mono_right),
                    Paragraph("-", mono_right),
                    Paragraph(_fmt_inr(item.amount_inr), mono_right),
                    Paragraph(_fmt_inr(item.amount_inr), mono_right),
                ]
            )

    items_table = Table(
        rows,
        colWidths=[70 * mm, 24 * mm, 26 * mm, 26 * mm, 28 * mm],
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
