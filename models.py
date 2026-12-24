import json
import uuid
from datetime import datetime, date, timezone
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Client(db.Model):
    __tablename__ = "clients"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    company_name = db.Column(db.String(200), nullable=False)
    email = db.Column(db.String(180), nullable=False, unique=True)
    phone = db.Column(db.String(40), default="")
    gst_enabled = db.Column(db.Boolean, default=True, nullable=False)
    gst_pct = db.Column(db.Float, default=18.0, nullable=False)
    gstin = db.Column(db.String(32), default="")
    billing_address = db.Column(db.Text, default="")
    portal_username = db.Column(db.String(120), unique=True, nullable=True, index=True)
    portal_password_hash = db.Column(db.String(255), nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    projects = db.relationship("Project", back_populates="client", cascade="all, delete-orphan")
    invoices = db.relationship("Invoice", back_populates="client", cascade="all, delete-orphan")

    def set_portal_password(self, raw_password: str):
        self.portal_password_hash = generate_password_hash(raw_password)

    def check_portal_password(self, raw_password: str) -> bool:
        if not self.portal_password_hash or not raw_password:
            return False
        return check_password_hash(self.portal_password_hash, raw_password)

    @property
    def has_portal_login(self) -> bool:
        return bool(self.portal_username and self.portal_password_hash)

    def __repr__(self):
        return f"<Client {self.company_name}>"


class Project(db.Model):
    __tablename__ = "projects"

    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False, index=True)
    name = db.Column(db.String(180), nullable=False)
    description = db.Column(db.Text, default="")
    railway_project_id = db.Column(db.String(128), nullable=False, index=True)
    ai_key_label = db.Column(db.String(128), nullable=False, index=True)
    openrouter_api_key = db.Column(db.String(255), default="", nullable=True)
    activity_report_url = db.Column(db.String(300), default="", nullable=True)
    bill_from_date = db.Column(db.String(20), default="", nullable=True)
    markup_pct = db.Column(db.Float, default=15.0, nullable=False)
    monthly_dev_fee_inr = db.Column(db.Float, default=0.0, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    client = db.relationship("Client", back_populates="projects")
    ai_usage_logs = db.relationship("AIUsageLog", back_populates="project", cascade="all, delete-orphan")
    usage_snapshots = db.relationship("UsageSnapshot", back_populates="project", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Project {self.name} ({self.railway_project_id})>"


class AIRateCard(db.Model):
    __tablename__ = "ai_rate_cards"

    id = db.Column(db.Integer, primary_key=True)
    model_name = db.Column(db.String(120), nullable=False, unique=True, index=True)
    display_name = db.Column(db.String(160), nullable=False)
    input_cost_per_1m_usd = db.Column(db.Float, nullable=False, default=0.0)
    output_cost_per_1m_usd = db.Column(db.Float, nullable=False, default=0.0)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    def compute_cost_usd(self, prompt_tokens: int, output_tokens: int) -> float:
        input_cost = (max(0, int(prompt_tokens)) / 1_000_000.0) * self.input_cost_per_1m_usd
        output_cost = (max(0, int(output_tokens)) / 1_000_000.0) * self.output_cost_per_1m_usd
        return round(input_cost + output_cost, 6)

    def __repr__(self):
        return f"<AIRateCard {self.model_name}>"


class AIUsageLog(db.Model):
    __tablename__ = "ai_usage_logs"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False, index=True)
    api_key_label = db.Column(db.String(128), nullable=False, index=True)
    model_name = db.Column(db.String(120), nullable=False, index=True)
    prompt_tokens = db.Column(db.Integer, nullable=False, default=0)
    output_tokens = db.Column(db.Integer, nullable=False, default=0)
    cost_usd = db.Column(db.Float, nullable=False, default=0.0)
    billing_month = db.Column(db.String(7), nullable=False, index=True)  # YYYY-MM
    is_reconciliation_adjustment = db.Column(db.Boolean, default=False, nullable=False)
    notes = db.Column(db.String(255), default="")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)

    project = db.relationship("Project", back_populates="ai_usage_logs")

    def __repr__(self):
        return f"<AIUsageLog project={self.project_id} model={self.model_name} ${self.cost_usd}>"


class UsageSnapshot(db.Model):
    __tablename__ = "usage_snapshots"
    __table_args__ = (
        db.UniqueConstraint("project_id", "billing_month", name="uq_snapshot_project_month"),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False, index=True)
    billing_month = db.Column(db.String(7), nullable=False, index=True)  # YYYY-MM
    railway_usd = db.Column(db.Float, nullable=False, default=0.0)
    ai_studio_logged_usd = db.Column(db.Float, nullable=False, default=0.0)
    ai_studio_manual_usd = db.Column(db.Float, nullable=True)
    ai_studio_usd = db.Column(db.Float, nullable=False, default=0.0)
    ai_adjustment_usd = db.Column(db.Float, nullable=False, default=0.0)
    total_prompt_tokens = db.Column(db.BigInteger, nullable=False, default=0)
    total_output_tokens = db.Column(db.BigInteger, nullable=False, default=0)
    source_mode = db.Column(db.String(20), nullable=False, default="mock")  # mock | live
    raw_railway_json = db.Column(db.Text, default="{}")
    synced_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    project = db.relationship("Project", back_populates="usage_snapshots")

    @property
    def railway_breakdown(self) -> dict:
        try:
            return json.loads(self.raw_railway_json or "{}")
        except Exception:
            return {}

    def __repr__(self):
        return f"<UsageSnapshot project={self.project_id} month={self.billing_month}>"


class Invoice(db.Model):
    __tablename__ = "invoices"

    id = db.Column(db.Integer, primary_key=True)
    invoice_number = db.Column(db.String(40), nullable=False, unique=True, index=True)
    public_token = db.Column(
        db.String(64),
        nullable=False,
        unique=True,
        index=True,
        default=lambda: str(uuid.uuid4()),
    )
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False, index=True)
    billing_month = db.Column(db.String(7), nullable=False, index=True)  # YYYY-MM
    status = db.Column(db.String(20), nullable=False, default="DRAFT", index=True)  # DRAFT | SENT | PAID | VOID
    fx_rate = db.Column(db.Float, nullable=False, default=86.50)
    subtotal_inr = db.Column(db.Float, nullable=False, default=0.0)
    gst_enabled = db.Column(db.Boolean, nullable=False, default=True)
    gst_pct = db.Column(db.Float, nullable=False, default=18.0)
    gst_amount_inr = db.Column(db.Float, nullable=False, default=0.0)
    total_inr = db.Column(db.Float, nullable=False, default=0.0)
    notes = db.Column(db.Text, default="")
    issue_date = db.Column(db.Date, nullable=False, default=date.today)
    due_date = db.Column(db.Date, nullable=False, default=date.today)
    approved_at = db.Column(db.DateTime, nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    client = db.relationship("Client", back_populates="invoices")
    items = db.relationship("InvoiceItem", back_populates="invoice", cascade="all, delete-orphan", order_by="InvoiceItem.id")
    payments = db.relationship("Payment", back_populates="invoice", cascade="all, delete-orphan", order_by="Payment.created_at.desc()")

    @property
    def total_railway_usd(self) -> float:
        return round(sum(item.railway_usd for item in self.items), 4)

    @property
    def total_ai_usd(self) -> float:
        return round(sum(item.ai_studio_usd for item in self.items), 4)

    @property
    def total_dev_inr(self) -> float:
        return round(
            sum(item.monthly_dev_fee_inr for item in self.items if item.item_type == "PROJECT_USAGE")
            + sum(item.amount_inr for item in self.items if item.item_type == "ONE_TIME_DEV"),
            2,
        )

    @property
    def latest_verified_payment(self):
        for p in self.payments:
            if p.webhook_verified and p.status == "CAPTURED":
                return p
        return None

    def __repr__(self):
        return f"<Invoice {self.invoice_number} [{self.status}]>"


class InvoiceItem(db.Model):
    __tablename__ = "invoice_items"

    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey("invoices.id"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=True, index=True)
    item_type = db.Column(db.String(32), nullable=False, default="PROJECT_USAGE")  # PROJECT_USAGE | ONE_TIME_DEV
    description = db.Column(db.String(255), nullable=False)
    railway_usd = db.Column(db.Float, nullable=False, default=0.0)
    ai_studio_usd = db.Column(db.Float, nullable=False, default=0.0)
    fx_rate = db.Column(db.Float, nullable=False, default=86.50)
    markup_pct = db.Column(db.Float, nullable=False, default=0.0)
    cloud_inr_with_markup = db.Column(db.Float, nullable=False, default=0.0)
    monthly_dev_fee_inr = db.Column(db.Float, nullable=False, default=0.0)
    amount_inr = db.Column(db.Float, nullable=False, default=0.0)
    meta_json = db.Column(db.Text, default="{}")

    invoice = db.relationship("Invoice", back_populates="items")
    project = db.relationship("Project")

    @property
    def meta(self) -> dict:
        try:
            return json.loads(self.meta_json or "{}")
        except Exception:
            return {}

    def __repr__(self):
        return f"<InvoiceItem {self.item_type}: {self.description} INR {self.amount_inr}>"


class Payment(db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey("invoices.id"), nullable=False, index=True)
    gateway = db.Column(db.String(32), nullable=False, index=True)  # razorpay | cashfree
    mode = db.Column(db.String(16), nullable=False, default="mock")  # mock | live
    gateway_order_id = db.Column(db.String(120), nullable=False, index=True)
    gateway_payment_id = db.Column(db.String(120), default="", index=True)
    gateway_link_id = db.Column(db.String(120), default="")
    payment_url = db.Column(db.String(500), default="")
    amount_inr = db.Column(db.Float, nullable=False, default=0.0)
    currency = db.Column(db.String(8), nullable=False, default="INR")
    status = db.Column(db.String(24), nullable=False, default="CREATED", index=True)  # CREATED | PENDING | CAPTURED | FAILED
    webhook_verified = db.Column(db.Boolean, nullable=False, default=False)
    webhook_event_id = db.Column(db.String(120), default="")
    raw_payload = db.Column(db.Text, default="{}")
    paid_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    invoice = db.relationship("Invoice", back_populates="payments")

    def __repr__(self):
        return f"<Payment {self.gateway} {self.gateway_order_id} [{self.status}]>"


class AppSetting(db.Model):
    __tablename__ = "app_settings"

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(80), nullable=False, unique=True, index=True)
    value = db.Column(db.String(500), nullable=False, default="")
    description = db.Column(db.String(255), default="")
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    @classmethod
    def get_value(cls, key: str, default: str = "") -> str:
        row = cls.query.filter_by(key=key).first()
        if row is None or row.value == "":
            return default
        return row.value

    @classmethod
    def get_float(cls, key: str, default: float) -> float:
        raw = cls.get_value(key, "")
        try:
            return float(raw) if raw != "" else default
        except ValueError:
            return default

    @classmethod
    def set_value(cls, key: str, value: str, description: str = None):
        row = cls.query.filter_by(key=key).first()
        if row is None:
            row = cls(key=key, value=str(value), description=description or "")
            db.session.add(row)
        else:
            row.value = str(value)
            if description is not None:
                row.description = description
        return row

    def __repr__(self):
        return f"<AppSetting {self.key}={self.value}>"
