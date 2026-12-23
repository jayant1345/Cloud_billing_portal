"""
End-to-end verification suite for CloudBill Portal.
Tests:
  1. Admin session auth protection & login flow
  2. All Admin views (Dashboard, Clients, Usage Sync, Rate Cards, Invoices, Builder, Settings)
  3. Protected POST /api/usage/ai (401 without key, 201 with X-Ingest-Key & exact cost calculation)
  4. Monthly AI reconciliation helper
  5. Exact billing engine formula (Railway + AI) * FX * (1 + markup) + monthly_dev + one_time + GST
  6. Public /pay/<public_token> + Razorpay & Cashfree mock checkout + HMAC-SHA256 webhook verification
  7. Rejection of invalid webhook signature (HTTP 400, invoice remains unpaid)
  8. ReportLab PDF invoice/receipt generation (%PDF header)
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import create_app
from config import Config
from models import db, Client, Project, Invoice, Payment, AppSetting
from services.billing_engine import calculate_project_billing
from services.payment_gateway import PaymentGateway


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    ADMIN_PASSWORD = "test-admin-password"
    INGEST_API_KEY = "test-ingest-key-123"
    RAILWAY_API_TOKEN = ""
    RAZORPAY_KEY_ID = ""
    RAZORPAY_KEY_SECRET = ""
    RAZORPAY_WEBHOOK_SECRET = "rzp_test_wh_secret"
    CASHFREE_APP_ID = ""
    CASHFREE_SECRET_KEY = ""
    CASHFREE_WEBHOOK_SECRET = "cf_test_wh_secret"


def run_verification():
    # 1. Pure formula verification
    calc = calculate_project_billing(
        railway_usd=100.0,
        ai_studio_usd=20.0,
        fx_rate=86.50,
        markup_pct=15.0,
        monthly_dev_fee_inr=30000.0,
    )
    expected_cloud_inr = round((100.0 + 20.0) * 86.50 * 1.15, 2)  # 11937.00
    assert calc["cloud_inr_with_markup"] == expected_cloud_inr, f"Expected {expected_cloud_inr}, got {calc}"
    assert calc["project_total_inr"] == round(expected_cloud_inr + 30000.0, 2)
    print("[PASS] Billing engine project calculation matches exact specification")

    app = create_app(TestConfig)
    client = app.test_client()

    # Seed in-memory test DB
    with app.app_context():
        from models import AIRateCard
        from services.railway_client import sync_all_projects_usage
        from services.ai_usage_service import reconcile_monthly_ai_usage
        from services.billing_engine import build_invoice_for_client

        if AIRateCard.query.filter_by(model_name="gemini-2.5-flash").first() is None:
            db.session.add(AIRateCard(
                model_name="gemini-2.5-flash",
                display_name="Gemini 2.5 Flash",
                input_cost_per_1m_usd=0.15,
                output_cost_per_1m_usd=0.60,
            ))
        c1 = Client(
            name="Ananya Deshmukh",
            company_name="Kaveri FinTech Systems",
            email="finance@kaveri.test",
            gst_enabled=True,
            gst_pct=18.0,
            gstin="29AABCK4821M1Z5",
        )
        db.session.add(c1)
        db.session.flush()
        p1 = Project(
            client_id=c1.id,
            name="Core Ledger API",
            railway_project_id="rw_test_01",
            ai_key_label="kaveri-prod",
            markup_pct=15.0,
            monthly_dev_fee_inr=35000.0,
        )
        db.session.add(p1)
        db.session.commit()
        proj_id = p1.id

    # 2. Unauthenticated admin access redirects to /login
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    print("[PASS] Admin routes protected by session authentication")

    # 3. Admin login
    resp = client.post("/login", data={"password": "wrong"}, follow_redirects=True)
    assert b"Invalid administrator password" in resp.data
    resp = client.post("/login", data={"password": "test-admin-password"}, follow_redirects=True)
    assert resp.status_code == 200 and b"Billing Overview" in resp.data
    print("[PASS] Admin login succeeds with ADMIN_PASSWORD from config")

    # 4. Protected POST /api/usage/ai
    bad_ingest = client.post(
        "/api/usage/ai",
        json={"project_id": proj_id, "model_name": "gemini-2.5-flash", "prompt_tokens": 1_000_000, "output_tokens": 500_000},
    )
    assert bad_ingest.status_code == 401

    good_ingest = client.post(
        "/api/usage/ai",
        headers={"X-Ingest-Key": "test-ingest-key-123"},
        json={
            "project_id": proj_id,
            "api_key_label": "kaveri-prod",
            "model_name": "gemini-2.5-flash",
            "prompt_tokens": 2_000_000,
            "output_tokens": 1_000_000,
            "billing_month": "2026-12",
        },
    )
    assert good_ingest.status_code == 201, good_ingest.get_data(as_text=True)
    ingest_data = good_ingest.get_json()["data"]
    # 2M * 0.15 + 1M * 0.60 = 0.30 + 0.60 = 0.90 USD (Direct Gemini: no OpenRouter recharge fee)
    assert abs(ingest_data["cost_usd"] - 0.90) < 1e-6, ingest_data
    print("[PASS] POST /api/usage/ai enforces X-Ingest-Key & computes exact cost_usd ($0.90)")

    # OpenRouter call applies 28.5% recharge overhead ($12.85 per $10 credit): 0.90 * 1.285 = $1.1565
    or_ingest = client.post(
        "/api/usage/ai",
        headers={"X-Ingest-Key": "test-ingest-key-123"},
        json={
            "project_id": proj_id,
            "api_key_label": "kaveri-prod",
            "model_name": "google/gemini-2.5-flash",
            "prompt_tokens": 2_000_000,
            "output_tokens": 1_000_000,
            "billing_month": "2026-11",
            "notes": "OpenRouter | GST_calculation",
        },
    )
    assert or_ingest.status_code == 201, or_ingest.get_data(as_text=True)
    assert abs(or_ingest.get_json()["data"]["cost_usd"] - 1.1565) < 1e-6
    print("[PASS] OpenRouter calls automatically include +28.5% recharge overhead ($12.85/$10)")

    # 5. Railway mock sync + AI reconciliation
    with app.app_context():
        from services.railway_client import sync_all_projects_usage
        from services.ai_usage_service import reconcile_monthly_ai_usage
        from services.billing_engine import build_invoice_for_client

        sync_res = sync_all_projects_usage("2026-12")
        assert sync_res["mode"] == "mock" and sync_res["projects_synced"] == 1
        rec = reconcile_monthly_ai_usage(proj_id, "2026-12", manual_ai_studio_total_usd=12.50)
        assert abs(rec["logged_usd"] - 0.90) < 1e-4
        assert abs(rec["reconciled_usd"] - 12.50) < 1e-4
        assert abs(rec["adjustment_usd"] - 11.60) < 1e-4

        c1_obj = Client.query.first()
        inv = build_invoice_for_client(
            c1_obj,
            "2026-12",
            one_time_items=[{"description": "Setup Sprint", "amount_inr": 10000.0}],
            approve_immediately=True,
        )
        inv_id = inv.id
        pub_token = inv.public_token
        assert inv.status == "SENT"
        assert inv.gst_amount_inr == round(inv.subtotal_inr * 0.18, 2)
        assert inv.total_inr == round(inv.subtotal_inr + inv.gst_amount_inr, 2)
    print("[PASS] Railway Mock sync, AI reconciliation, and GST invoice builder verified")

    # 6. All admin pages render 200
    for route in [
        "/admin/dashboard",
        "/admin/clients",
        "/admin/usage",
        "/admin/rate-cards",
        "/admin/invoices",
        "/admin/invoices/builder",
        f"/admin/invoices/{inv_id}",
        "/admin/settings",
    ]:
        r = client.get(route)
        assert r.status_code == 200, f"Route {route} returned {r.status_code}"
    print("[PASS] All 8 admin pages rendered HTTP 200 cleanly")

    # 7. Public /pay/<public_token> works without admin login
    client.post("/logout")
    pub_resp = client.get(f"/pay/{pub_token}")
    assert pub_resp.status_code == 200 and b"Kaveri FinTech Systems" in pub_resp.data

    # Initiate mock Razorpay payment
    init_resp = client.post(f"/pay/{pub_token}/initiate")
    assert init_resp.status_code == 302 and "/mock-checkout/razorpay/" in init_resp.headers["Location"]
    mock_url = init_resp.headers["Location"]
    order_ref = mock_url.rstrip("/").split("/")[-1]

    # Forged webhook must be rejected (HTTP 400) and invoice MUST stay SENT
    forged = client.post(
        "/webhooks/razorpay",
        data=json.dumps({"event": "payment_link.paid", "gateway_order_id": order_ref}),
        content_type="application/json",
        headers={"X-Razorpay-Signature": "deadbeef_invalid"},
    )
    assert forged.status_code == 400
    with app.app_context():
        assert db.session.get(Invoice, inv_id).status == "SENT"
    print("[PASS] Forged Razorpay webhook rejected (400); invoice remained unpaid")

    # Authentic HMAC-SHA256 signed webhook marks invoice PAID
    complete_resp = client.post(
        f"/mock-checkout/razorpay/{order_ref}/complete",
        data={"outcome": "success"},
        follow_redirects=True,
    )
    assert complete_resp.status_code == 200
    with app.app_context():
        inv_after = db.session.get(Invoice, inv_id)
        assert inv_after.status == "PAID"
        assert inv_after.latest_verified_payment is not None
        assert inv_after.latest_verified_payment.webhook_verified is True
    print("[PASS] Signed Razorpay webhook verified and marked invoice PAID")

    # 8. Cashfree gateway toggle & signed webhook check
    with app.app_context():
        AppSetting.set_value("ACTIVE_GATEWAY", "cashfree")
        c1_obj = Client.query.first()
        inv2 = build_invoice_for_client(c1_obj, "2026-12", approve_immediately=True)
        inv2_id, inv2_token = inv2.id, inv2.public_token

    init_cf = client.post(f"/pay/{inv2_token}/initiate")
    assert init_cf.status_code == 302 and "/mock-checkout/cashfree/" in init_cf.headers["Location"]
    cf_ref = init_cf.headers["Location"].rstrip("/").split("/")[-1]
    client.post(f"/mock-checkout/cashfree/{cf_ref}/complete", data={"outcome": "success"})
    with app.app_context():
        assert db.session.get(Invoice, inv2_id).status == "PAID"
    print("[PASS] Cashfree gateway toggle & Base64 HMAC-SHA256 webhook verified")

    # 9. PDF Receipt download
    pdf_resp = client.get(f"/pay/{pub_token}/receipt.pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.mimetype == "application/pdf"
    assert pdf_resp.data.startswith(b"%PDF-")
    print(f"[PASS] ReportLab PDF receipt generated ({len(pdf_resp.data):,} bytes)")

    # 10. Separate Client Portal login & strict isolation from Admin / settable values
    with app.app_context():
        c1_obj = Client.query.first()
        c1_obj.portal_username = "kaveri_user"
        c1_obj.set_portal_password("clientpass123")
        db.session.commit()

    assert client.get("/portal").status_code == 302  # unauthenticated -> /portal/login
    cp_login = client.post(
        "/portal/login",
        data={"username": "kaveri_user", "password": "clientpass123"},
        follow_redirects=True,
    )
    assert cp_login.status_code == 200
    cp_html = cp_login.get_data(as_text=True)
    assert "Kaveri FinTech Systems" in cp_html
    assert "Core Ledger API" in cp_html
    # Verify NO settable admin inputs or internal labels leak into client portal
    for forbidden in ("maintenance_cost_inr", "markup_pct", "usd_to_inr_rate", "X-Ingest-Key", "Reconcile"):
        assert forbidden not in cp_html, f"Forbidden admin control '{forbidden}' leaked into client portal!"
    # Logged-in client MUST NOT access admin pages
    assert client.get("/admin/dashboard").status_code == 302
    assert client.get("/admin/usage").status_code == 302
    print("[PASS] Separate Client Portal login verified (read-only INR view, zero settable controls, isolated from Admin)")

    print("\nALL VERIFICATION CHECKS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    run_verification()
