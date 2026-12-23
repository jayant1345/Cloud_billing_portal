import base64
import hashlib
import hmac
import json
import time
import uuid
from typing import Dict, Any, Tuple, Optional
import requests
from flask import current_app

from models import db, Invoice, Payment, AppSetting, utcnow


class BaseGatewayProvider:
    name: str = "base"

    def is_mock(self) -> bool:
        raise NotImplementedError

    def create_payment_link(self, invoice: Invoice, base_url: str) -> Payment:
        raise NotImplementedError

    def verify_webhook(self, headers: Dict[str, str], raw_body: bytes) -> Tuple[bool, Dict[str, Any], str]:
        raise NotImplementedError

    def sign_payload(self, raw_body: bytes, timestamp: Optional[str] = None) -> Dict[str, str]:
        raise NotImplementedError


class RazorpayProvider(BaseGatewayProvider):
    name = "razorpay"

    def __init__(self, key_id: str, key_secret: str, webhook_secret: str):
        self.key_id = (key_id or "").strip()
        self.key_secret = (key_secret or "").strip()
        self.webhook_secret = (webhook_secret or "mock_razorpay_webhook_secret").strip()

    def is_mock(self) -> bool:
        return not (self.key_id and self.key_secret)

    def create_payment_link(self, invoice: Invoice, base_url: str) -> Payment:
        order_ref = f"rzp_ord_{uuid.uuid4().hex[:14]}"
        amount_paise = int(round(invoice.total_inr * 100))

        if self.is_mock():
            payment_url = f"{base_url}/mock-checkout/razorpay/{order_ref}"
            payment = Payment(
                invoice_id=invoice.id,
                gateway=self.name,
                mode="mock",
                gateway_order_id=order_ref,
                gateway_link_id=f"plink_mock_{uuid.uuid4().hex[:10]}",
                payment_url=payment_url,
                amount_inr=invoice.total_inr,
                currency="INR",
                status="PENDING",
                webhook_verified=False,
            )
            db.session.add(payment)
            db.session.commit()
            return payment

        # Live Razorpay Payment Link API
        url = "https://api.razorpay.com/v1/payment_links"
        payload = {
            "amount": amount_paise,
            "currency": "INR",
            "accept_partial": False,
            "reference_id": order_ref,
            "description": f"CloudBill Invoice {invoice.invoice_number} ({invoice.billing_month})",
            "customer": {
                "name": invoice.client.name,
                "email": invoice.client.email,
                "contact": invoice.client.phone or "+919999999999",
            },
            "notify": {"sms": False, "email": True},
            "notes": {
                "invoice_id": str(invoice.id),
                "invoice_number": invoice.invoice_number,
                "public_token": invoice.public_token,
            },
            "callback_url": f"{base_url}/pay/{invoice.public_token}?returned=1",
            "callback_method": "get",
        }
        resp = requests.post(url, auth=(self.key_id, self.key_secret), json=payload, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        payment = Payment(
            invoice_id=invoice.id,
            gateway=self.name,
            mode="live",
            gateway_order_id=order_ref,
            gateway_link_id=data.get("id", ""),
            payment_url=data.get("short_url", ""),
            amount_inr=invoice.total_inr,
            currency="INR",
            status="PENDING",
            webhook_verified=False,
            raw_payload=json.dumps(data),
        )
        db.session.add(payment)
        db.session.commit()
        return payment

    def sign_payload(self, raw_body: bytes, timestamp: Optional[str] = None) -> Dict[str, str]:
        sig = hmac.new(
            self.webhook_secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        return {"X-Razorpay-Signature": sig}

    def verify_webhook(self, headers: Dict[str, str], raw_body: bytes) -> Tuple[bool, Dict[str, Any], str]:
        signature = headers.get("X-Razorpay-Signature") or headers.get("x-razorpay-signature") or ""
        if not signature:
            return False, {}, "Missing X-Razorpay-Signature header."

        expected = hmac.new(
            self.webhook_secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(signature.strip(), expected):
            return False, {}, "Invalid Razorpay HMAC-SHA256 signature."

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return False, {}, "Malformed JSON payload."

        event = data.get("event", "")
        pl_entity = data.get("payload", {}).get("payment_link", {}).get("entity", {})
        pay_entity = data.get("payload", {}).get("payment", {}).get("entity", {})

        order_ref = (
            pl_entity.get("reference_id")
            or pay_entity.get("notes", {}).get("gateway_order_id")
            or data.get("gateway_order_id", "")
        )
        payment_id = pay_entity.get("id") or data.get("gateway_payment_id", "")
        link_id = pl_entity.get("id") or ""
        is_paid = event in ("payment_link.paid", "payment.captured", "order.paid")

        return True, {
            "event": event,
            "event_id": data.get("id") or f"evt_rzp_{uuid.uuid4().hex[:10]}",
            "gateway_order_id": order_ref,
            "gateway_payment_id": payment_id,
            "gateway_link_id": link_id,
            "is_paid": is_paid,
            "raw": data,
        }, ""


class CashfreeProvider(BaseGatewayProvider):
    name = "cashfree"

    def __init__(self, app_id: str, secret_key: str, webhook_secret: str, env: str = "sandbox"):
        self.app_id = (app_id or "").strip()
        self.secret_key = (secret_key or "").strip()
        self.webhook_secret = (webhook_secret or "mock_cashfree_webhook_secret").strip()
        self.env = (env or "sandbox").lower()

    def is_mock(self) -> bool:
        return not (self.app_id and self.secret_key)

    @property
    def api_base(self) -> str:
        if self.env == "production":
            return "https://api.cashfree.com/pg"
        return "https://sandbox.cashfree.com/pg"

    def create_payment_link(self, invoice: Invoice, base_url: str) -> Payment:
        link_ref = f"cf_lnk_{uuid.uuid4().hex[:14]}"

        if self.is_mock():
            payment_url = f"{base_url}/mock-checkout/cashfree/{link_ref}"
            payment = Payment(
                invoice_id=invoice.id,
                gateway=self.name,
                mode="mock",
                gateway_order_id=link_ref,
                gateway_link_id=link_ref,
                payment_url=payment_url,
                amount_inr=invoice.total_inr,
                currency="INR",
                status="PENDING",
                webhook_verified=False,
            )
            db.session.add(payment)
            db.session.commit()
            return payment

        # Live Cashfree Payment Links API v2023-08-01
        headers = {
            "x-client-id": self.app_id,
            "x-client-secret": self.secret_key,
            "x-api-version": "2023-08-01",
            "Content-Type": "application/json",
        }
        payload = {
            "link_id": link_ref,
            "link_amount": round(invoice.total_inr, 2),
            "link_currency": "INR",
            "link_purpose": f"CloudBill Invoice {invoice.invoice_number} ({invoice.billing_month})",
            "customer_details": {
                "customer_name": invoice.client.name,
                "customer_email": invoice.client.email,
                "customer_phone": invoice.client.phone or "9999999999",
            },
            "link_notify": {"send_sms": False, "send_email": True},
            "link_meta": {
                "return_url": f"{base_url}/pay/{invoice.public_token}?returned=1",
                "notify_url": f"{base_url}/webhooks/cashfree",
            },
            "link_notes": {
                "invoice_id": str(invoice.id),
                "invoice_number": invoice.invoice_number,
            },
        }
        resp = requests.post(f"{self.api_base}/links", headers=headers, json=payload, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        payment = Payment(
            invoice_id=invoice.id,
            gateway=self.name,
            mode="live",
            gateway_order_id=link_ref,
            gateway_link_id=str(data.get("cf_link_id", link_ref)),
            payment_url=data.get("link_url", ""),
            amount_inr=invoice.total_inr,
            currency="INR",
            status="PENDING",
            webhook_verified=False,
            raw_payload=json.dumps(data),
        )
        db.session.add(payment)
        db.session.commit()
        return payment

    def sign_payload(self, raw_body: bytes, timestamp: Optional[str] = None) -> Dict[str, str]:
        ts = timestamp or str(int(time.time()))
        signed_content = ts.encode("utf-8") + raw_body
        digest = hmac.new(
            self.webhook_secret.encode("utf-8"),
            signed_content,
            hashlib.sha256,
        ).digest()
        sig = base64.b64encode(digest).decode("utf-8")
        return {
            "x-webhook-timestamp": ts,
            "x-webhook-signature": sig,
        }

    def verify_webhook(self, headers: Dict[str, str], raw_body: bytes) -> Tuple[bool, Dict[str, Any], str]:
        signature = headers.get("x-webhook-signature") or headers.get("X-Webhook-Signature") or ""
        timestamp = headers.get("x-webhook-timestamp") or headers.get("X-Webhook-Timestamp") or ""
        if not signature or not timestamp:
            return False, {}, "Missing Cashfree x-webhook-signature or x-webhook-timestamp header."

        signed_content = timestamp.encode("utf-8") + raw_body
        expected_digest = hmac.new(
            self.webhook_secret.encode("utf-8"),
            signed_content,
            hashlib.sha256,
        ).digest()
        expected_sig = base64.b64encode(expected_digest).decode("utf-8")

        if not hmac.compare_digest(signature.strip(), expected_sig):
            return False, {}, "Invalid Cashfree HMAC-SHA256 webhook signature."

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return False, {}, "Malformed JSON payload."

        event_type = data.get("type", "")
        inner = data.get("data", {})
        order_obj = inner.get("order", {})
        payment_obj = inner.get("payment", {})

        order_ref = order_obj.get("order_id") or inner.get("link_id") or data.get("gateway_order_id", "")
        payment_id = str(payment_obj.get("cf_payment_id") or data.get("gateway_payment_id", ""))
        link_id = str(inner.get("cf_link_id") or inner.get("link_id") or "")
        is_paid = (
            event_type in ("PAYMENT_SUCCESS_WEBHOOK", "PAYMENT_LINK_EVENT")
            and str(payment_obj.get("payment_status", "SUCCESS")).upper() in ("SUCCESS", "PAID")
        )

        return True, {
            "event": event_type,
            "event_id": data.get("event_time") or f"evt_cf_{uuid.uuid4().hex[:10]}",
            "gateway_order_id": order_ref,
            "gateway_payment_id": payment_id,
            "gateway_link_id": link_id,
            "is_paid": is_paid,
            "raw": data,
        }, ""


class PaymentGateway:
    """Unified Payment Gateway facade selecting the active provider (Razorpay or Cashfree)."""

    def __init__(self, active_gateway: Optional[str] = None):
        cfg = current_app.config
        self.providers: Dict[str, BaseGatewayProvider] = {
            "razorpay": RazorpayProvider(
                key_id=cfg.get("RAZORPAY_KEY_ID", ""),
                key_secret=cfg.get("RAZORPAY_KEY_SECRET", ""),
                webhook_secret=cfg.get("RAZORPAY_WEBHOOK_SECRET", "mock_razorpay_webhook_secret"),
            ),
            "cashfree": CashfreeProvider(
                app_id=cfg.get("CASHFREE_APP_ID", ""),
                secret_key=cfg.get("CASHFREE_SECRET_KEY", ""),
                webhook_secret=cfg.get("CASHFREE_WEBHOOK_SECRET", "mock_cashfree_webhook_secret"),
                env=cfg.get("CASHFREE_ENV", "sandbox"),
            ),
        }
        chosen = (
            active_gateway
            or AppSetting.get_value("ACTIVE_GATEWAY", cfg.get("ACTIVE_GATEWAY", "razorpay"))
        ).strip().lower()
        if chosen not in self.providers:
            chosen = "razorpay"
        self.active_name = chosen

    @property
    def active_provider(self) -> BaseGatewayProvider:
        return self.providers[self.active_name]

    def get_provider(self, gateway_name: str) -> BaseGatewayProvider:
        name = (gateway_name or "").strip().lower()
        if name not in self.providers:
            raise ValueError(f"Unsupported payment gateway: {gateway_name}")
        return self.providers[name]

    def create_payment_link(self, invoice: Invoice, base_url: Optional[str] = None) -> Payment:
        resolved_base = (base_url or current_app.config.get("APP_BASE_URL", "http://127.0.0.1:5000")).rstrip("/")
        return self.active_provider.create_payment_link(invoice, resolved_base)

    def verify_webhook(
        self, gateway_name: str, headers: Dict[str, str], raw_body: bytes
    ) -> Tuple[bool, Dict[str, Any], str]:
        provider = self.get_provider(gateway_name)
        return provider.verify_webhook(headers, raw_body)

    def process_verified_webhook(
        self, gateway_name: str, headers: Dict[str, str], raw_body: bytes
    ) -> Tuple[bool, Dict[str, Any], int]:
        """Verify HMAC signature and mark Payment CAPTURED + Invoice PAID only when verified."""
        valid, event_data, err = self.verify_webhook(gateway_name, headers, raw_body)
        if not valid:
            return False, {"error": err}, 400

        order_ref = event_data.get("gateway_order_id", "")
        link_id = event_data.get("gateway_link_id", "")

        payment = None
        if order_ref:
            payment = Payment.query.filter_by(gateway=gateway_name, gateway_order_id=order_ref).first()
        if payment is None and link_id:
            payment = Payment.query.filter_by(gateway=gateway_name, gateway_link_id=link_id).first()

        if payment is None:
            return False, {"error": f"No matching payment found for reference '{order_ref or link_id}'."}, 404

        payment.webhook_verified = True
        payment.webhook_event_id = str(event_data.get("event_id", ""))
        payment.raw_payload = json.dumps(event_data.get("raw", {}))

        if event_data.get("is_paid"):
            payment.status = "CAPTURED"
            payment.gateway_payment_id = event_data.get("gateway_payment_id") or f"pay_{uuid.uuid4().hex[:12]}"
            payment.paid_at = utcnow()

            invoice = payment.invoice
            invoice.status = "PAID"
            invoice.paid_at = utcnow()
        else:
            payment.status = "FAILED"

        db.session.commit()
        return True, {
            "status": "verified",
            "gateway": gateway_name,
            "payment_status": payment.status,
            "invoice_number": payment.invoice.invoice_number,
            "invoice_status": payment.invoice.status,
        }, 200
