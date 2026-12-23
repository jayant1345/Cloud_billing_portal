"""
Seed script for CloudBill Portal.
Populates:
  - 2 sample clients (Kaveri FinTech Systems Pvt. Ltd., Solis Health Analytics LLP)
  - 3 sample projects with Railway IDs, AI key labels, markups, and monthly dev retainers
  - 5 Gemini model AI rate cards
  - Sample monthly AI usage logs across current & previous month
  - Synced Railway + AI usage snapshots
  - 2 sample invoices (1 SENT ready for public payment testing, 1 PAID with verified webhook payment)
"""
import json
import uuid
from datetime import datetime, timezone

from app import create_app
from models import (
    db,
    Client,
    Project,
    AIRateCard,
    AIUsageLog,
    UsageSnapshot,
    Invoice,
    Payment,
    AppSetting,
    utcnow,
)
from services.railway_client import sync_all_projects_usage
from services.billing_engine import build_invoice_for_client


def _prev_month(ym: str) -> str:
    y, m = map(int, ym.split("-"))
    m -= 1
    if m == 0:
        m = 12
        y -= 1
    return f"{y:04d}-{m:02d}"


def seed_database(reset: bool = False):
    app = create_app()
    with app.app_context():
        if reset:
            db.drop_all()
            db.create_all()

        # Default app settings
        AppSetting.set_value("USD_TO_INR_RATE", f"{app.config['USD_TO_INR_RATE']:.2f}", "USD to INR FX Rate")
        AppSetting.set_value("ACTIVE_GATEWAY", app.config["ACTIVE_GATEWAY"], "Active payment gateway")

        # 1. Sample Gemini Model Rate Cards
        rate_cards_data = [
            ("gemini-2.5-pro", "Gemini 2.5 Pro", 1.25, 10.00),
            ("gemini-2.5-flash", "Gemini 2.5 Flash", 0.15, 0.60),
            ("gemini-2.0-flash", "Gemini 2.0 Flash", 0.10, 0.40),
            ("gemini-1.5-pro", "Gemini 1.5 Pro", 1.25, 5.00),
            ("gemini-1.5-flash", "Gemini 1.5 Flash", 0.075, 0.30),
        ]
        cards = {}
        for model_name, display_name, inp, outp in rate_cards_data:
            card = AIRateCard.query.filter_by(model_name=model_name).first()
            if card is None:
                card = AIRateCard(
                    model_name=model_name,
                    display_name=display_name,
                    input_cost_per_1m_usd=inp,
                    output_cost_per_1m_usd=outp,
                    is_active=True,
                )
                db.session.add(card)
            cards[model_name] = card
        db.session.flush()

        # 2. Two Sample Clients
        client_1 = Client.query.filter_by(email="finance@kaverifintech.in").first()
        if client_1 is None:
            client_1 = Client(
                name="Ananya Deshmukh",
                company_name="Kaveri FinTech Systems Pvt. Ltd.",
                email="finance@kaverifintech.in",
                phone="+919820411290",
                gst_enabled=True,
                gst_pct=18.0,
                gstin="29AABCK4821M1Z5",
                billing_address="Indiranagar 100ft Road, Bengaluru, Karnataka 560038",
            )
            db.session.add(client_1)

        client_2 = Client.query.filter_by(email="accounts@solishealth.in").first()
        if client_2 is None:
            client_2 = Client(
                name="Rohan Kulkarni",
                company_name="Solis Health Analytics LLP",
                email="accounts@solishealth.in",
                phone="+919811744502",
                gst_enabled=True,
                gst_pct=18.0,
                gstin="27AAHFS9104D1Z8",
                billing_address="Bandra Kurla Complex, Mumbai, Maharashtra 400051",
            )
            db.session.add(client_2)
        db.session.flush()

        # 3. Three Sample Projects
        projects_spec = [
            (
                client_1,
                "Core Ledger API & Worker",
                "High-throughput payment ledger microservices & PostgreSQL worker cluster on Railway",
                "rw_proj_kaveri_ledger_01",
                "kaveri-ledger-prod",
                15.0,
                35000.0,
            ),
            (
                client_1,
                "Compliance AI Copilot",
                "RBI circular analysis & automated KYC document verification powered by Gemini",
                "rw_proj_kaveri_copilot_02",
                "kaveri-copilot-prod",
                18.0,
                25000.0,
            ),
            (
                client_2,
                "Clinical Triage Engine",
                "Diagnostic summary pipeline and appointment triage API with Gemini 2.5 Flash",
                "rw_proj_solis_triage_01",
                "solis-triage-prod",
                12.0,
                42000.0,
            ),
        ]

        projects = []
        for client, name, desc, rw_id, ai_label, markup, dev_fee in projects_spec:
            proj = Project.query.filter_by(railway_project_id=rw_id).first()
            if proj is None:
                proj = Project(
                    client_id=client.id,
                    name=name,
                    description=desc,
                    railway_project_id=rw_id,
                    ai_key_label=ai_label,
                    markup_pct=markup,
                    monthly_dev_fee_inr=dev_fee,
                )
                db.session.add(proj)
            projects.append(proj)
        db.session.flush()

        # 4. Sample Monthly AI Usage Logs (Current Month & Previous Month)
        cur_month = datetime.now(timezone.utc).strftime("%Y-%m")
        prev_month = _prev_month(cur_month)

        if AIUsageLog.query.count() == 0:
            sample_logs = [
                # Current month logs
                (projects[0], "gemini-2.5-flash", 6_450_000, 1_820_000, cur_month, "Ledger anomaly narration batch"),
                (projects[0], "gemini-2.0-flash", 4_100_000, 940_000, cur_month, "Transaction categorization pipeline"),
                (projects[1], "gemini-2.5-pro", 3_800_000, 1_150_000, cur_month, "Regulatory clause extraction"),
                (projects[1], "gemini-2.5-flash", 9_200_000, 2_650_000, cur_month, "KYC OCR & entity check"),
                (projects[2], "gemini-2.5-flash", 11_400_000, 3_400_000, cur_month, "Clinical intake summaries"),
                (projects[2], "gemini-2.5-pro", 2_100_000, 620_000, cur_month, "Complex case escalation notes"),
                # Previous month logs
                (projects[0], "gemini-2.5-flash", 5_100_000, 1_450_000, prev_month, "Prior month ledger narration"),
                (projects[1], "gemini-2.5-pro", 2_950_000, 880_000, prev_month, "Prior month compliance audit"),
                (projects[2], "gemini-2.5-flash", 9_800_000, 2_900_000, prev_month, "Prior month triage summaries"),
            ]
            for proj, model_name, p_tok, o_tok, b_month, note in sample_logs:
                cost = cards[model_name].compute_cost_usd(p_tok, o_tok)
                db.session.add(
                    AIUsageLog(
                        project_id=proj.id,
                        api_key_label=proj.ai_key_label,
                        model_name=model_name,
                        prompt_tokens=p_tok,
                        output_tokens=o_tok,
                        cost_usd=cost,
                        billing_month=b_month,
                        notes=note,
                    )
                )
            db.session.commit()

        # 5. Sync Railway + AI Usage Snapshots for both months
        sync_all_projects_usage(prev_month)
        sync_all_projects_usage(cur_month)

        # 6. Create 2 sample invoices if none exist
        if Invoice.query.count() == 0:
            # Current month SENT invoice for Kaveri FinTech (ready for live public /pay/<token> test)
            inv_sent = build_invoice_for_client(
                client=client_1,
                billing_month=cur_month,
                one_time_items=[
                    {"description": "Automated GST E-Invoice Webhook Integration", "amount_inr": 12500.0},
                ],
                notes="Monthly cloud compute, Gemini API usage, and active engineering retainer.",
                due_days=7,
                approve_immediately=True,
            )

            # Previous month PAID invoice for Solis Health Analytics (with verified webhook payment)
            inv_paid = build_invoice_for_client(
                client=client_2,
                billing_month=prev_month,
                one_time_items=[
                    {"description": "FHIR Schema Migration & Load Testing", "amount_inr": 8500.0},
                ],
                notes="Settled via Razorpay verified webhook.",
                due_days=7,
                approve_immediately=True,
            )
            verified_pay = Payment(
                invoice_id=inv_paid.id,
                gateway="razorpay",
                mode="mock",
                gateway_order_id=f"rzp_ord_seed_{uuid.uuid4().hex[:8]}",
                gateway_payment_id=f"pay_rzp_seed_{uuid.uuid4().hex[:8]}",
                gateway_link_id="plink_seed_verified",
                payment_url="",
                amount_inr=inv_paid.total_inr,
                currency="INR",
                status="CAPTURED",
                webhook_verified=True,
                webhook_event_id="evt_seed_verified_001",
                raw_payload=json.dumps({"event": "payment_link.paid", "seeded": True}),
                paid_at=utcnow(),
            )
            inv_paid.status = "PAID"
            inv_paid.paid_at = utcnow()
            db.session.add(verified_pay)
            db.session.commit()

            print("Seeded CloudBill Portal successfully!")
            print(f"  - Clients: 2 ({client_1.company_name}, {client_2.company_name})")
            print(f"  - Projects: 3")
            print(f"  - AI Rate Cards: {len(rate_cards_data)}")
            print(f"  - Open Test Invoice: {inv_sent.invoice_number} -> /pay/{inv_sent.public_token}")
            print(f"  - Paid Receipt Invoice: {inv_paid.invoice_number} -> /pay/{inv_paid.public_token}")
        else:
            print("Database already contains invoices; skipped duplicate invoice seeding.")


if __name__ == "__main__":
    seed_database(reset=False)
