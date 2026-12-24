import hmac
import json
import uuid
from datetime import datetime, timezone
from functools import wraps

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    flash,
    jsonify,
    Response,
    abort,
)
from sqlalchemy import inspect as sa_inspect, text as sa_text
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from models import (
    db,
    Client,
    Project,
    AIRateCard,
    AIUsageLog,
    UsageSnapshot,
    Invoice,
    InvoiceItem,
    Payment,
    AppSetting,
    utcnow,
)
from services.ai_usage_service import (
    ai_usage_bp,
    current_billing_month,
    log_ai_usage_event,
    reconcile_monthly_ai_usage,
)
from services.railway_client import get_railway_client, sync_all_projects_usage, sync_project_snapshot
from services.billing_engine import (
    get_effective_fx_rate,
    calculate_project_billing,
    compute_period_projection_meta,
    project_project_monthly_inr,
    preview_client_invoice,
    build_invoice_for_client,
    recalculate_invoice_totals,
)
from services.fx_service import get_fx_settings, refresh_live_fx_rate
from services.payment_gateway import PaymentGateway
from services.pdf_service import generate_invoice_pdf


def create_app(config_class=Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    db.init_app(app)
    app.register_blueprint(ai_usage_bp)

    with app.app_context():
        db.create_all()
        _ensure_client_portal_columns()
        _ensure_default_settings(app)
        _ensure_default_rate_cards()

    register_template_helpers(app)
    register_routes(app)
    return app


def _ensure_client_portal_columns():
    """Safely add new optional columns to existing SQLite/PostgreSQL databases without data loss."""
    inspector = sa_inspect(db.engine)
    tables = set(inspector.get_table_names())
    changed = False
    if "clients" in tables:
        cols = {c["name"] for c in inspector.get_columns("clients")}
        if "portal_username" not in cols:
            db.session.execute(sa_text("ALTER TABLE clients ADD COLUMN portal_username VARCHAR(120)"))
            changed = True
        if "portal_password_hash" not in cols:
            db.session.execute(sa_text("ALTER TABLE clients ADD COLUMN portal_password_hash VARCHAR(255)"))
            changed = True
    if "projects" in tables:
        pcols = {c["name"] for c in inspector.get_columns("projects")}
        if "openrouter_api_key" not in pcols:
            db.session.execute(sa_text("ALTER TABLE projects ADD COLUMN openrouter_api_key VARCHAR(255)"))
            changed = True
        if "activity_report_url" not in pcols:
            db.session.execute(sa_text("ALTER TABLE projects ADD COLUMN activity_report_url VARCHAR(300)"))
            changed = True
        if "bill_from_date" not in pcols:
            db.session.execute(sa_text("ALTER TABLE projects ADD COLUMN bill_from_date VARCHAR(20)"))
            changed = True
    if changed:
        db.session.commit()


def _ensure_default_rate_cards():
    defaults = [
        ("gemini-3.8-flash", "Gemini 3.8 Flash", 0.15, 0.60),
        ("gemini-3.7-flash", "Gemini 3.7 Flash", 0.15, 0.60),
        ("gemini-3.5-flash", "Gemini 3.5 Flash", 0.15, 0.60),
        ("gemini-3.5-flash-lite", "Gemini 3.5 Flash Lite", 0.075, 0.30),
        ("gemini-3.1-flash-lite", "Gemini 3.1 Flash Lite", 0.075, 0.30),
        ("gemini-3-flash-preview", "Gemini 3 Flash Preview", 0.15, 0.60),
        ("gemini-2.5-pro", "Gemini 2.5 Pro", 1.25, 10.00),
        ("gemini-2.5-flash", "Gemini 2.5 Flash", 0.15, 0.60),
        ("gemini-2.5-flash-lite", "Gemini 2.5 Flash Lite", 0.075, 0.30),
        ("gemini-2.0-flash", "Gemini 2.0 Flash", 0.10, 0.40),
        ("gemini-1.5-pro", "Gemini 1.5 Pro", 1.25, 5.00),
        ("gemini-1.5-flash", "Gemini 1.5 Flash", 0.075, 0.30),
        ("anthropic/claude-3.5-sonnet", "Claude 3.5 Sonnet (OpenRouter Fallback)", 3.00, 15.00),
        ("x-ai/grok-4.6", "Grok 4.6 (OpenRouter Fallback)", 0.30, 0.50),
        ("x-ai/grok-2-vision-1212", "Grok 2 Vision (OpenRouter Fallback)", 2.00, 10.00),
        ("openai/gpt-4o-mini", "GPT-4o Mini (OpenRouter Fallback)", 0.15, 0.60),
    ]
    added = False
    for model_name, display_name, inp, outp in defaults:
        if AIRateCard.query.filter_by(model_name=model_name).first() is None:
            db.session.add(
                AIRateCard(
                    model_name=model_name,
                    display_name=display_name,
                    input_cost_per_1m_usd=inp,
                    output_cost_per_1m_usd=outp,
                    is_active=True,
                )
            )
            added = True
    if added:
        db.session.commit()


def _ensure_default_settings(app: Flask):
    if AppSetting.query.filter_by(key="USD_TO_INR_RATE").first() is None:
        AppSetting.set_value(
            "USD_TO_INR_RATE",
            f"{app.config['USD_TO_INR_RATE']:.2f}",
            "Base USD to INR conversion rate applied to Railway and AI Studio usage",
        )
    if AppSetting.query.filter_by(key="FX_EXTRA_CHARGE_PCT").first() is None:
        AppSetting.set_value(
            "FX_EXTRA_CHARGE_PCT",
            f"{app.config['FX_EXTRA_CHARGE_PCT']:.2f}",
            "Extra forex / card surcharge percentage added on top of base USD to INR rate",
        )
    if AppSetting.query.filter_by(key="OPENROUTER_RECHARGE_OVERHEAD_PCT").first() is None:
        AppSetting.set_value(
            "OPENROUTER_RECHARGE_OVERHEAD_PCT",
            f"{app.config['OPENROUTER_RECHARGE_OVERHEAD_PCT']:.2f}",
            "OpenRouter credit card recharge overhead % (e.g. $12.85 charged per $10 credit = 28.5%)",
        )
    if AppSetting.query.filter_by(key="ACTIVE_GATEWAY").first() is None:
        AppSetting.set_value(
            "ACTIVE_GATEWAY",
            app.config["ACTIVE_GATEWAY"],
            "Active payment gateway for public client invoices (razorpay or cashfree)",
        )
    db.session.commit()


def format_inr(value) -> str:
    """Format a number in Indian rupee grouping (e.g., 1,42,534.01)."""
    try:
        num = float(value or 0.0)
    except (TypeError, ValueError):
        return "0.00"
    neg = num < 0
    num = abs(num)
    integer_part, dec_part = f"{num:.2f}".split(".")
    if len(integer_part) > 3:
        last_three = integer_part[-3:]
        rest = integer_part[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        formatted = ",".join(reversed(groups)) + "," + last_three
    else:
        formatted = integer_part
    return f"{'-' if neg else ''}{formatted}.{dec_part}"


def format_usd(value) -> str:
    try:
        return f"{float(value or 0.0):,.2f}"
    except (TypeError, ValueError):
        return "0.00"


def format_tokens(value) -> str:
    try:
        num = int(value or 0)
    except (TypeError, ValueError):
        return "0"
    if num >= 1_000_000:
        return f"{num / 1_000_000:.2f}M"
    if num >= 1_000:
        return f"{num / 1_000:.1f}K"
    return str(num)


def register_template_helpers(app: Flask):
    app.jinja_env.filters["inr"] = format_inr
    app.jinja_env.filters["usd"] = format_usd
    app.jinja_env.filters["tokens"] = format_tokens

    @app.context_processor
    def inject_globals():
        fx_info = get_fx_settings()
        active_gw = AppSetting.get_value(
            "ACTIVE_GATEWAY", app.config.get("ACTIVE_GATEWAY", "razorpay")
        )
        gw = PaymentGateway(active_gw)
        railway = get_railway_client()
        return {
            "global_base_fx_rate": fx_info["base_fx_rate"],
            "global_extra_charge_pct": fx_info["extra_charge_pct"],
            "global_fx_rate": fx_info["effective_fx_rate"],
            "global_fx_source": fx_info["fx_source"],
            "global_fx_last_synced": fx_info["fx_last_synced"],
            "global_active_gateway": gw.active_name,
            "global_gateway_mock": gw.active_provider.is_mock(),
            "global_railway_mock": railway.is_mock,
            "current_month_str": current_billing_month(),
        }


def admin_required(view_fn):
    @wraps(view_fn)
    def wrapped(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("login", next=request.path))
        return view_fn(*args, **kwargs)
    return wrapped


def client_required(view_fn):
    @wraps(view_fn)
    def wrapped(*args, **kwargs):
        if not session.get("client_id"):
            return redirect(url_for("client_portal_login"))
        return view_fn(*args, **kwargs)
    return wrapped


def _available_months():
    """Return sorted list of recent + existing billing months (YYYY-MM)."""
    now = datetime.now(timezone.utc)
    months = set()
    y, m = now.year, now.month
    for _ in range(6):
        months.add(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    for (bm,) in db.session.query(Invoice.billing_month).distinct().all():
        months.add(bm)
    for (bm,) in db.session.query(UsageSnapshot.billing_month).distinct().all():
        months.add(bm)
    return sorted(months, reverse=True)


def register_routes(app: Flask):
    # ------------------------------------------------------------------
    # Health & Authentication
    # ------------------------------------------------------------------
    @app.route("/health")
    def health():
        gw = PaymentGateway()
        return jsonify(
            {
                "status": "ok",
                "active_gateway": gw.active_name,
                "gateway_mode": "mock" if gw.active_provider.is_mock() else "live",
                "railway_mode": "mock" if get_railway_client().is_mock else "live",
                "fx_rate": get_effective_fx_rate(),
            }
        )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("is_admin"):
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            password = request.form.get("password", "")
            expected = app.config.get("ADMIN_PASSWORD", "admin123")
            if hmac.compare_digest(password, expected):
                session["is_admin"] = True
                session.permanent = True
                flash("Signed in to CloudBill Portal.", "success")
                next_url = request.args.get("next") or url_for("dashboard")
                return redirect(next_url)
            flash("Invalid administrator password. Check ADMIN_PASSWORD in .env.", "error")
        return render_template("login.html")

    @app.route("/logout", methods=["POST", "GET"])
    def logout():
        session.clear()
        flash("You have been signed out.", "info")
        return redirect(url_for("login"))

    # ------------------------------------------------------------------
    # Admin Dashboard
    # ------------------------------------------------------------------
    @app.route("/")
    @app.route("/admin/dashboard")
    @admin_required
    def dashboard():
        selected_month = request.args.get("month") or current_billing_month()
        months = _available_months()
        if selected_month not in months:
            months.insert(0, selected_month)

        month_invoices = (
            Invoice.query.filter_by(billing_month=selected_month)
            .order_by(Invoice.created_at.desc())
            .all()
        )
        recent_invoices = (
            Invoice.query.order_by(Invoice.created_at.desc()).limit(10).all()
        )
        snapshots = (
            UsageSnapshot.query.filter_by(billing_month=selected_month)
            .join(Project)
            .order_by((UsageSnapshot.railway_usd + UsageSnapshot.ai_studio_usd).desc())
            .all()
        )

        total_billed_inr = round(
            sum(inv.total_inr for inv in month_invoices if inv.status != "VOID"), 2
        )
        paid_inr = round(
            sum(inv.total_inr for inv in month_invoices if inv.status == "PAID"), 2
        )
        pending_inr = round(
            sum(inv.total_inr for inv in month_invoices if inv.status in ("SENT", "DRAFT")), 2
        )
        total_railway_usd = round(sum(s.railway_usd for s in snapshots), 2)
        total_ai_usd = round(sum(s.ai_studio_usd for s in snapshots), 2)
        total_cloud_usd = round(total_railway_usd + total_ai_usd, 2)
        fx_info = get_fx_settings()
        eff_fx = fx_info["effective_fx_rate"]
        total_railway_inr = round(total_railway_usd * eff_fx, 2)
        total_ai_inr = round(total_ai_usd * eff_fx, 2)
        total_cloud_inr = round(total_cloud_usd * eff_fx, 2)

        # Projected full-month run rate across active projects (each project scaled by its own observed window)
        dash_starts = []
        dash_ends = []
        for _s in snapshots:
            bd = _s.railway_breakdown
            if bd.get("period_start") and bd.get("period_end"):
                dash_starts.append(bd["period_start"])
                dash_ends.append(bd["period_end"])
        dash_start = min(dash_starts) if dash_starts else None
        dash_end = max(dash_ends) if dash_ends else None
        proj_meta = compute_period_projection_meta(selected_month, dash_start, dash_end)
        proj_deploy_inr = 0.0
        proj_ai_inr = 0.0
        for _s in snapshots:
            bd = _s.railway_breakdown
            s_meta = compute_period_projection_meta(
                selected_month,
                bd.get("period_start") or dash_start,
                bd.get("period_end") or dash_end,
            )
            pr = project_project_monthly_inr(
                railway_usd=_s.railway_usd,
                ai_studio_usd=_s.ai_studio_usd,
                fx_rate=eff_fx,
                markup_pct=_s.project.markup_pct,
                fixed_ops_inr=_s.project.monthly_dev_fee_inr,
                scale_factor=s_meta["full_month_factor"],
            )
            proj_deploy_inr = round(proj_deploy_inr + pr["proj_deploy_inr"], 2)
            proj_ai_inr = round(proj_ai_inr + pr["proj_ai_inr"], 2)
        proj_total_inr = round(proj_deploy_inr + proj_ai_inr, 2)
        proj_total_with_gst_inr = round(proj_total_inr * 1.18, 2)

        active_clients_count = Client.query.filter_by(is_active=True).count()
        active_projects_count = Project.query.filter_by(is_active=True).count()

        return render_template(
            "admin/dashboard.html",
            selected_month=selected_month,
            months=months,
            total_billed_inr=total_billed_inr,
            paid_inr=paid_inr,
            pending_inr=pending_inr,
            total_railway_usd=total_railway_usd,
            total_ai_usd=total_ai_usd,
            total_cloud_usd=total_cloud_usd,
            total_railway_inr=total_railway_inr,
            total_ai_inr=total_ai_inr,
            total_cloud_inr=total_cloud_inr,
            proj_meta=proj_meta,
            proj_deploy_inr=proj_deploy_inr,
            proj_ai_inr=proj_ai_inr,
            proj_total_inr=proj_total_inr,
            proj_total_with_gst_inr=proj_total_with_gst_inr,
            fx_info=fx_info,
            active_clients_count=active_clients_count,
            active_projects_count=active_projects_count,
            recent_invoices=recent_invoices,
            snapshots=snapshots,
        )

    # ------------------------------------------------------------------
    # Clients & Projects CRUD
    # ------------------------------------------------------------------
    @app.route("/admin/clients")
    @admin_required
    def clients_page():
        clients = Client.query.order_by(Client.company_name.asc()).all()
        projects = Project.query.order_by(Project.client_id.asc(), Project.name.asc()).all()
        return render_template("admin/clients.html", clients=clients, projects=projects)

    @app.route("/admin/clients/create", methods=["POST"])
    @admin_required
    def create_client():
        try:
            portal_username = request.form.get("portal_username", "").strip().lower() or None
            portal_password = request.form.get("portal_password", "").strip()
            client = Client(
                name=request.form["name"].strip(),
                company_name=request.form["company_name"].strip(),
                email=request.form["email"].strip().lower(),
                phone=request.form.get("phone", "").strip(),
                gst_enabled=request.form.get("gst_enabled") == "on",
                gst_pct=float(request.form.get("gst_pct") or 18.0),
                gstin=request.form.get("gstin", "").strip().upper(),
                billing_address=request.form.get("billing_address", "").strip(),
                portal_username=portal_username,
            )
            if portal_password:
                client.set_portal_password(portal_password)
            db.session.add(client)
            db.session.commit()
            flash(f"Client '{client.company_name}' added.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Could not create client: {exc}", "error")
        return redirect(url_for("clients_page"))

    @app.route("/admin/clients/<int:client_id>/edit", methods=["POST"])
    @admin_required
    def edit_client(client_id: int):
        client = db.get_or_404(Client, client_id)
        try:
            client.name = request.form["name"].strip()
            client.company_name = request.form["company_name"].strip()
            client.email = request.form["email"].strip().lower()
            client.phone = request.form.get("phone", "").strip()
            client.gst_enabled = request.form.get("gst_enabled") == "on"
            client.gst_pct = float(request.form.get("gst_pct") or 18.0)
            client.gstin = request.form.get("gstin", "").strip().upper()
            client.billing_address = request.form.get("billing_address", "").strip()
            portal_username = request.form.get("portal_username", "").strip().lower()
            client.portal_username = portal_username or None
            portal_password = request.form.get("portal_password", "").strip()
            if portal_password:
                client.set_portal_password(portal_password)
            db.session.commit()
            flash(f"Updated client '{client.company_name}'.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Could not update client: {exc}", "error")
        return redirect(url_for("clients_page"))

    @app.route("/admin/clients/<int:client_id>/delete", methods=["POST"])
    @admin_required
    def delete_client(client_id: int):
        client = db.get_or_404(Client, client_id)
        name = client.company_name
        db.session.delete(client)
        db.session.commit()
        flash(f"Deleted client '{name}' and associated records.", "info")
        return redirect(url_for("clients_page"))

    @app.route("/admin/projects/create", methods=["POST"])
    @admin_required
    def create_project():
        try:
            project = Project(
                client_id=int(request.form["client_id"]),
                name=request.form["name"].strip(),
                description=request.form.get("description", "").strip(),
                railway_project_id=request.form["railway_project_id"].strip(),
                ai_key_label=request.form["ai_key_label"].strip(),
                openrouter_api_key=request.form.get("openrouter_api_key", "").strip(),
                activity_report_url=request.form.get("activity_report_url", "").strip(),
                bill_from_date=request.form.get("bill_from_date", "").strip()[:10],
                markup_pct=float(request.form.get("markup_pct") or 15.0),
                monthly_dev_fee_inr=float(request.form.get("monthly_dev_fee_inr") or 0.0),
            )
            db.session.add(project)
            db.session.commit()
            flash(f"Project '{project.name}' created.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Could not create project: {exc}", "error")
        return redirect(url_for("clients_page"))

    @app.route("/admin/projects/<int:project_id>/edit", methods=["POST"])
    @admin_required
    def edit_project(project_id: int):
        project = db.get_or_404(Project, project_id)
        try:
            project.client_id = int(request.form["client_id"])
            project.name = request.form["name"].strip()
            project.description = request.form.get("description", "").strip()
            project.railway_project_id = request.form["railway_project_id"].strip()
            project.ai_key_label = request.form["ai_key_label"].strip()
            or_key = request.form.get("openrouter_api_key", "").strip()
            if request.form.get("clear_openrouter_key") == "on":
                project.openrouter_api_key = ""
            elif or_key:
                project.openrouter_api_key = or_key
            if "activity_report_url" in request.form:
                project.activity_report_url = request.form.get("activity_report_url", "").strip()
            if "bill_from_date" in request.form:
                project.bill_from_date = request.form.get("bill_from_date", "").strip()[:10]
            project.markup_pct = float(request.form.get("markup_pct") or 15.0)
            project.monthly_dev_fee_inr = float(request.form.get("monthly_dev_fee_inr") or 0.0)
            db.session.commit()
            flash(f"Updated project '{project.name}'.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Could not update project: {exc}", "error")
        return redirect(url_for("clients_page"))

    @app.route("/admin/projects/<int:project_id>/delete", methods=["POST"])
    @admin_required
    def delete_project(project_id: int):
        project = db.get_or_404(Project, project_id)
        name = project.name
        db.session.delete(project)
        db.session.commit()
        flash(f"Deleted project '{name}'.", "info")
        return redirect(url_for("clients_page"))

    # ------------------------------------------------------------------
    # Live FX Rate & Extra Charges Endpoints
    # ------------------------------------------------------------------
    @app.route("/admin/fx/refresh", methods=["POST"])
    @admin_required
    def refresh_fx():
        next_url = request.form.get("next") or url_for("usage_page")
        try:
            fx = refresh_live_fx_rate()
            flash(
                f"Live USD -> INR rate updated: ₹{fx['base_fx_rate']:.2f} "
                f"(+ {fx['extra_charge_pct']:.2f}% extra charges = ₹{fx['effective_fx_rate']:.2f}/USD) "
                f"via {fx['fx_source']}.",
                "success",
            )
        except Exception as exc:
            flash(f"Could not fetch live FX rate: {exc}", "error")
        return redirect(next_url)

    @app.route("/admin/fx/update", methods=["POST"])
    @admin_required
    def update_fx_inline():
        next_url = request.form.get("next") or url_for("usage_page")
        try:
            base_fx = float(request.form.get("usd_to_inr_rate", "86.50"))
            extra_pct = float(request.form.get("fx_extra_charge_pct", "0.0"))
            or_overhead_pct = float(
                request.form.get(
                    "openrouter_overhead_pct",
                    AppSetting.get_float("OPENROUTER_RECHARGE_OVERHEAD_PCT", 28.5),
                )
            )
            if base_fx <= 0:
                raise ValueError("USD to INR rate must be positive.")
            if extra_pct < 0 or or_overhead_pct < 0:
                raise ValueError("Charge percentages cannot be negative.")
            AppSetting.set_value("USD_TO_INR_RATE", f"{base_fx:.2f}")
            AppSetting.set_value("FX_EXTRA_CHARGE_PCT", f"{extra_pct:.2f}")
            AppSetting.set_value("OPENROUTER_RECHARGE_OVERHEAD_PCT", f"{or_overhead_pct:.2f}")
            AppSetting.set_value("FX_SOURCE", "Manual / Custom")
            db.session.commit()
            eff = base_fx * (1.0 + extra_pct / 100.0)
            flash(
                f"Rates updated: 1 USD = ₹{base_fx:.2f} + {extra_pct:.2f}% FX fee (Eff ₹{eff:.2f}/USD) "
                f"| OpenRouter recharge overhead: +{or_overhead_pct:.2f}%.",
                "success",
            )
        except Exception as exc:
            db.session.rollback()
            flash(f"Could not update FX settings: {exc}", "error")
        return redirect(next_url)

    # ------------------------------------------------------------------
    # Usage Sync & AI Studio Reconciliation
    # ------------------------------------------------------------------
    @app.route("/admin/usage")
    @admin_required
    def usage_page():
        selected_month = request.args.get("month") or current_billing_month()
        months = _available_months()
        if selected_month not in months:
            months.insert(0, selected_month)

        projects = Project.query.filter_by(is_active=True).order_by(Project.client_id.asc(), Project.name.asc()).all()
        snapshots_map = {
            s.project_id: s
            for s in UsageSnapshot.query.filter_by(billing_month=selected_month).all()
        }
        fx_info = get_fx_settings()
        base_fx = fx_info["base_fx_rate"]
        extra_pct = fx_info["extra_charge_pct"]
        eff_fx = fx_info["effective_fx_rate"]

        # Determine currently synced date window first so we can compute projections per project
        from datetime import date as _date
        import calendar as _cal
        _y, _m = map(int, selected_month.split("-"))
        _last_day = _cal.monthrange(_y, _m)[1]
        default_start = f"{_y:04d}-{_m:02d}-01"
        default_end = f"{_y:04d}-{_m:02d}-{_last_day:02d}"
        today_str = _date.today().strftime("%Y-%m-%d")

        synced_start = default_start
        synced_end = default_end
        snap_starts = []
        snap_ends = []
        for _snap in snapshots_map.values():
            bd = _snap.railway_breakdown
            if bd.get("period_start") and bd.get("period_end"):
                snap_starts.append(bd["period_start"])
                snap_ends.append(bd["period_end"])
        synced_start = min(snap_starts) if snap_starts else default_start
        synced_end = max(snap_ends) if snap_ends else default_end

        proj_meta = compute_period_projection_meta(selected_month, synced_start, synced_end)

        project_rows = []
        totals = {
            "railway_usd": 0.0,
            "railway_base_inr": 0.0,
            "ai_usd": 0.0,
            "ai_base_inr": 0.0,
            "fx_extra_inr": 0.0,
            "markup_inr": 0.0,
            "extra_total_inr": 0.0,
            "dev_fee_inr": 0.0,
            "billable_inr": 0.0,
            "proj_deploy_inr": 0.0,
            "proj_ai_inr": 0.0,
            "proj_total_inr": 0.0,
            "cycle_total_inr": 0.0,
        }

        distinct_windows = set()
        for p in projects:
            snap = snapshots_map.get(p.id)
            rw_usd = snap.railway_usd if snap else 0.0
            ai_usd = snap.ai_studio_usd if snap else 0.0
            ai_logged_usd = snap.ai_studio_logged_usd if snap else 0.0
            bd = snap.railway_breakdown if snap else {}
            row_start = bd.get("period_start") or synced_start
            row_end = bd.get("period_end") or synced_end
            if snap:
                distinct_windows.add((row_start, row_end))
            row_proj_meta = compute_period_projection_meta(selected_month, row_start, row_end)

            rw_base_inr = round(rw_usd * base_fx, 2)
            ai_eff_inr = round(ai_usd * eff_fx, 2)
            ai_base_inr = ai_eff_inr
            fx_extra_inr = round(rw_usd * base_fx * (extra_pct / 100.0), 2)

            calc = calculate_project_billing(
                railway_usd=rw_usd,
                ai_studio_usd=ai_usd,
                fx_rate=eff_fx,
                markup_pct=p.markup_pct,
                monthly_dev_fee_inr=p.monthly_dev_fee_inr,
            )
            markup_inr = calc["markup_amount_inr"]
            extra_total_inr = round(fx_extra_inr + markup_inr, 2)
            billable_inr = calc["project_total_inr"]

            proj = project_project_monthly_inr(
                railway_usd=rw_usd,
                ai_studio_usd=ai_usd,
                fx_rate=eff_fx,
                markup_pct=p.markup_pct,
                fixed_ops_inr=p.monthly_dev_fee_inr,
                scale_factor=row_proj_meta["full_month_factor"],
            )
            cycle_proj = project_project_monthly_inr(
                railway_usd=rw_usd,
                ai_studio_usd=ai_usd,
                fx_rate=eff_fx,
                markup_pct=p.markup_pct,
                fixed_ops_inr=p.monthly_dev_fee_inr,
                scale_factor=row_proj_meta["cycle_factor"],
            )

            project_rows.append(
                {
                    "project": p,
                    "snapshot": snap,
                    "period_start": row_start,
                    "period_end": row_end,
                    "elapsed_days": row_proj_meta["elapsed_days"],
                    "railway_usd": rw_usd,
                    "railway_base_inr": rw_base_inr,
                    "ai_logged_usd": ai_logged_usd,
                    "ai_usd": ai_usd,
                    "ai_base_inr": ai_base_inr,
                    "ai_manual_inr_display": round(snap.ai_studio_manual_usd * eff_fx, 2) if (snap and snap.ai_studio_manual_usd is not None) else None,
                    "fx_extra_inr": fx_extra_inr,
                    "markup_inr": markup_inr,
                    "extra_total_inr": extra_total_inr,
                    "dev_fee_inr": p.monthly_dev_fee_inr,
                    "billable_inr": billable_inr,
                    "proj_deploy_inr": proj["proj_deploy_inr"],
                    "proj_ai_inr": proj["proj_ai_inr"],
                    "proj_total_inr": proj["proj_total_inr"],
                    "activity_report": bd.get("activity_report"),
                    "activity_report_error": bd.get("activity_report_error"),
                }
            )

            totals["railway_usd"] = round(totals["railway_usd"] + rw_usd, 4)
            totals["railway_base_inr"] = round(totals["railway_base_inr"] + rw_base_inr, 2)
            totals["ai_usd"] = round(totals["ai_usd"] + ai_usd, 4)
            totals["ai_base_inr"] = round(totals["ai_base_inr"] + ai_base_inr, 2)
            totals["fx_extra_inr"] = round(totals["fx_extra_inr"] + fx_extra_inr, 2)
            totals["markup_inr"] = round(totals["markup_inr"] + markup_inr, 2)
            totals["extra_total_inr"] = round(totals["extra_total_inr"] + extra_total_inr, 2)
            totals["dev_fee_inr"] = round(totals["dev_fee_inr"] + p.monthly_dev_fee_inr, 2)
            totals["billable_inr"] = round(totals["billable_inr"] + billable_inr, 2)
            totals["proj_deploy_inr"] = round(totals["proj_deploy_inr"] + proj["proj_deploy_inr"], 2)
            totals["proj_ai_inr"] = round(totals["proj_ai_inr"] + proj["proj_ai_inr"], 2)
            totals["proj_total_inr"] = round(totals["proj_total_inr"] + proj["proj_total_inr"], 2)
            totals["cycle_total_inr"] = round(totals["cycle_total_inr"] + cycle_proj["proj_total_inr"], 2)

        recent_logs = (
            AIUsageLog.query.filter_by(billing_month=selected_month)
            .order_by(AIUsageLog.created_at.desc())
            .limit(25)
            .all()
        )
        rate_cards = AIRateCard.query.filter_by(is_active=True).order_by(AIRateCard.model_name.asc()).all()

        filter_start = (request.args.get("start_date") or synced_start).strip()
        filter_end = (request.args.get("end_date") or synced_end).strip()

        return render_template(
            "admin/usage.html",
            selected_month=selected_month,
            months=months,
            projects=projects,
            project_rows=project_rows,
            totals=totals,
            proj_meta=proj_meta,
            fx_info=fx_info,
            snapshots_map=snapshots_map,
            recent_logs=recent_logs,
            rate_cards=rate_cards,
            filter_start=filter_start,
            filter_end=filter_end,
            synced_start=synced_start,
            synced_end=synced_end,
            has_mixed_periods=len(distinct_windows) > 1,
            default_start=default_start,
            default_end=default_end,
            today_str=today_str,
            ingest_api_key=app.config.get("INGEST_API_KEY", ""),
            app_base_url=request.host_url.rstrip("/"),
        )

    @app.route("/admin/usage/sync", methods=["POST"])
    @admin_required
    def sync_usage():
        billing_month = request.form.get("billing_month") or current_billing_month()
        start_date = (request.form.get("start_date") or "").strip() or None
        end_date = (request.form.get("end_date") or "").strip() or None
        if start_date and end_date and start_date > end_date:
            flash("Start date cannot be after End date.", "error")
            return redirect(url_for("usage_page", month=billing_month))

        try:
            result = sync_all_projects_usage(
                billing_month,
                start_date=start_date,
                end_date=end_date,
            )
            eff_fx = get_effective_fx_rate()
            rw_inr = round(result["total_railway_usd"] * eff_fx, 2)
            ai_inr = round(result["total_ai_usd"] * eff_fx, 2)
            period_desc = f"{result['period_start']} to {result['period_end']}"
            flash(
                f"Synced {result['projects_synced']} project(s) for {period_desc} "
                f"({result['mode'].upper()} Railway) — Railway ₹{format_inr(rw_inr)} (${result['total_railway_usd']:.2f}) | "
                f"AI Studio ₹{format_inr(ai_inr)} (${result['total_ai_usd']:.2f}).",
                "success",
            )
        except Exception as exc:
            db.session.rollback()
            flash(f"Usage sync error: {exc}", "error")
        next_target = request.form.get("next") or url_for(
            "usage_page",
            month=billing_month,
            start_date=start_date or "",
            end_date=end_date or "",
        )
        return redirect(next_target)

    @app.route("/admin/usage/overhead/<int:project_id>", methods=["POST"])
    @admin_required
    def update_project_overhead(project_id: int):
        project = db.get_or_404(Project, project_id)
        billing_month = request.form.get("billing_month") or current_billing_month()
        start_date = (request.form.get("start_date") or "").strip()
        end_date = (request.form.get("end_date") or "").strip()
        try:
            agent_maint_inr = max(0.0, float(request.form.get("maintenance_cost_inr") or 0.0))
            markup_pct = max(0.0, float(request.form.get("markup_pct") or 0.0))
            project.monthly_dev_fee_inr = round(agent_maint_inr, 2)
            project.markup_pct = round(markup_pct, 2)
            old_from = (project.bill_from_date or "").strip()
            if "bill_from_date" in request.form:
                new_from = request.form.get("bill_from_date", "").strip()[:10]
                project.bill_from_date = new_from
            else:
                new_from = old_from
            db.session.commit()
            if new_from != old_from:
                sync_project_snapshot(
                    project,
                    billing_month,
                    start_date=start_date or None,
                    end_date=end_date or None,
                )
                db.session.commit()
            flash(
                f"Updated {project.name}: Platform & AI Agent Cost = ₹{format_inr(agent_maint_inr)}, "
                f"Markup = {markup_pct:.1f}%"
                + (f", Bill From = {new_from}" if new_from else "")
                + " (blended into client bill).",
                "success",
            )
        except Exception as exc:
            db.session.rollback()
            flash(f"Could not update project cost: {exc}", "error")
        return redirect(
            url_for(
                "usage_page",
                month=billing_month,
                start_date=start_date,
                end_date=end_date,
            )
        )

    @app.route("/admin/usage/reconcile/<int:project_id>", methods=["POST"])
    @admin_required
    def reconcile_usage(project_id: int):
        billing_month = request.form.get("billing_month") or current_billing_month()
        start_date = (request.form.get("start_date") or "").strip()
        end_date = (request.form.get("end_date") or "").strip()
        raw_manual = (request.form.get("manual_ai_amount") or request.form.get("manual_ai_usd") or "").strip()
        currency = (request.form.get("manual_currency") or "INR").strip().upper()
        clear_override = request.form.get("action") == "clear"

        try:
            eff_fx = get_effective_fx_rate()
            if clear_override or raw_manual == "":
                manual_usd = None
            else:
                entered_val = max(0.0, float(raw_manual))
                manual_usd = round(entered_val / eff_fx, 6) if currency == "INR" else entered_val

            report = reconcile_monthly_ai_usage(project_id, billing_month, manual_usd)
            if manual_usd is None:
                flash(
                    f"Cleared manual AI Studio override for {report['project_name']}. "
                    f"Reverted to logged sum (₹{format_inr(report['logged_usd'] * eff_fx)}).",
                    "info",
                )
            else:
                reconciled_inr = round(report["reconciled_usd"] * eff_fx, 2)
                flash(
                    f"Updated AI Studio cost for {report['project_name']} ({billing_month}): "
                    f"₹{format_inr(reconciled_inr)} (${report['reconciled_usd']:.2f} eq.).",
                    "success",
                )
        except Exception as exc:
            flash(f"Reconciliation failed: {exc}", "error")
        return redirect(
            url_for(
                "usage_page",
                month=billing_month,
                start_date=start_date,
                end_date=end_date,
            )
        )

    @app.route("/admin/usage/log-test", methods=["POST"])
    @admin_required
    def log_test_ai_usage():
        billing_month = request.form.get("billing_month") or current_billing_month()
        try:
            res = log_ai_usage_event(
                project_id=int(request.form["project_id"]),
                model_name=request.form["model_name"],
                prompt_tokens=int(request.form.get("prompt_tokens") or 0),
                output_tokens=int(request.form.get("output_tokens") or 0),
                billing_month=billing_month,
                notes=request.form.get("notes", "Logged via Admin Usage Console"),
            )
            flash(
                f"Logged {res['prompt_tokens']:,} in / {res['output_tokens']:,} out tokens "
                f"({res['model_name']}) -> ${res['cost_usd']:.4f} USD.",
                "success",
            )
        except Exception as exc:
            flash(f"Failed to log AI usage: {exc}", "error")
        return redirect(url_for("usage_page", month=billing_month))

    # ------------------------------------------------------------------
    # AI Rate Cards
    # ------------------------------------------------------------------
    @app.route("/admin/rate-cards")
    @admin_required
    def rate_cards_page():
        rate_cards = AIRateCard.query.order_by(AIRateCard.model_name.asc()).all()
        return render_template("admin/rate_cards.html", rate_cards=rate_cards)

    @app.route("/admin/rate-cards/save", methods=["POST"])
    @admin_required
    def save_rate_card():
        card_id = request.form.get("card_id", "").strip()
        try:
            if card_id:
                card = db.get_or_404(AIRateCard, int(card_id))
            else:
                card = AIRateCard()
                db.session.add(card)
            card.model_name = request.form["model_name"].strip()
            card.display_name = request.form["display_name"].strip()
            card.input_cost_per_1m_usd = float(request.form["input_cost_per_1m_usd"])
            card.output_cost_per_1m_usd = float(request.form["output_cost_per_1m_usd"])
            card.is_active = request.form.get("is_active", "on") == "on"
            db.session.commit()
            flash(f"Saved rate card for '{card.model_name}'.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Could not save rate card: {exc}", "error")
        return redirect(url_for("rate_cards_page"))

    @app.route("/admin/rate-cards/<int:card_id>/delete", methods=["POST"])
    @admin_required
    def delete_rate_card(card_id: int):
        card = db.get_or_404(AIRateCard, card_id)
        name = card.model_name
        db.session.delete(card)
        db.session.commit()
        flash(f"Deleted rate card '{name}'.", "info")
        return redirect(url_for("rate_cards_page"))

    # ------------------------------------------------------------------
    # Invoices & Invoice Builder
    # ------------------------------------------------------------------
    @app.route("/admin/invoices")
    @admin_required
    def invoices_page():
        status_filter = request.args.get("status", "ALL").upper()
        month_filter = request.args.get("month", "ALL")

        query = Invoice.query
        if status_filter in ("DRAFT", "SENT", "PAID", "VOID"):
            query = query.filter_by(status=status_filter)
        if month_filter and month_filter != "ALL":
            query = query.filter_by(billing_month=month_filter)

        invoices = query.order_by(Invoice.created_at.desc()).all()
        months = _available_months()
        return render_template(
            "admin/invoices.html",
            invoices=invoices,
            status_filter=status_filter,
            month_filter=month_filter,
            months=months,
        )

    @app.route("/admin/invoices/builder", methods=["GET", "POST"])
    @admin_required
    def invoice_builder():
        clients = Client.query.filter_by(is_active=True).order_by(Client.company_name.asc()).all()
        months = _available_months()
        default_fx = get_effective_fx_rate()

        selected_client_id = request.values.get("client_id", type=int) or (
            clients[0].id if clients else None
        )
        selected_month = request.values.get("billing_month") or current_billing_month()
        fx_rate_val = request.values.get("fx_rate", type=float) or default_fx

        selected_client = (
            db.session.get(Client, selected_client_id) if selected_client_id else None
        )

        if request.method == "POST":
            if selected_client is None:
                flash("Please select a client to generate an invoice.", "error")
                return redirect(url_for("invoice_builder"))

            descs = request.form.getlist("one_time_desc[]")
            amounts = request.form.getlist("one_time_amount[]")
            one_time_items = []
            for d, a in zip(descs, amounts):
                d_clean = d.strip()
                if d_clean and a.strip():
                    try:
                        one_time_items.append({"description": d_clean, "amount_inr": float(a)})
                    except ValueError:
                        pass

            due_days = request.form.get("due_days", type=int) or 7
            notes = request.form.get("notes", "")
            approve_now = request.form.get("action") == "approve"

            invoice = build_invoice_for_client(
                client=selected_client,
                billing_month=selected_month,
                one_time_items=one_time_items,
                fx_rate=fx_rate_val,
                notes=notes,
                due_days=due_days,
                approve_immediately=approve_now,
            )
            state_msg = "approved and ready for client payment" if approve_now else "saved as Draft"
            flash(f"Invoice {invoice.invoice_number} created ({state_msg}).", "success")
            return redirect(url_for("invoice_detail", invoice_id=invoice.id))

        preview = None
        synced_period_label = selected_month
        if selected_client is not None:
            preview = preview_client_invoice(
                client=selected_client,
                billing_month=selected_month,
                fx_rate=fx_rate_val,
                ensure_snapshots=True,
            )
            for line in preview["project_lines"]:
                snap = line.get("snapshot")
                if snap:
                    bd = snap.railway_breakdown
                    if bd.get("period_start") and bd.get("period_end"):
                        synced_period_label = f"{bd['period_start']} to {bd['period_end']}"
                        break

        return render_template(
            "admin/invoice_builder.html",
            clients=clients,
            months=months,
            selected_client=selected_client,
            selected_month=selected_month,
            synced_period_label=synced_period_label,
            fx_rate=fx_rate_val,
            preview=preview,
        )

    @app.route("/admin/invoices/<int:invoice_id>")
    @admin_required
    def invoice_detail(invoice_id: int):
        invoice = db.get_or_404(Invoice, invoice_id)
        public_pay_url = url_for("public_pay_page", public_token=invoice.public_token, _external=True)
        return render_template(
            "admin/invoice_detail.html",
            invoice=invoice,
            public_pay_url=public_pay_url,
        )

    @app.route("/admin/invoices/<int:invoice_id>/approve", methods=["POST"])
    @admin_required
    def approve_invoice(invoice_id: int):
        invoice = db.get_or_404(Invoice, invoice_id)
        if invoice.status == "DRAFT":
            invoice.status = "SENT"
            invoice.approved_at = utcnow()
            db.session.commit()
            flash(f"Invoice {invoice.invoice_number} approved and marked SENT.", "success")
        return redirect(url_for("invoice_detail", invoice_id=invoice.id))

    @app.route("/admin/invoices/<int:invoice_id>/add-item", methods=["POST"])
    @admin_required
    def add_invoice_one_time_item(invoice_id: int):
        invoice = db.get_or_404(Invoice, invoice_id)
        if invoice.status != "DRAFT":
            flash("Line items can only be added while an invoice is in DRAFT status.", "error")
            return redirect(url_for("invoice_detail", invoice_id=invoice.id))

        desc = request.form.get("description", "").strip()
        try:
            amt = round(float(request.form.get("amount_inr", "0")), 2)
        except ValueError:
            amt = 0.0

        if not desc or amt <= 0:
            flash("Provide a valid description and positive INR amount.", "error")
            return redirect(url_for("invoice_detail", invoice_id=invoice.id))

        item = InvoiceItem(
            invoice_id=invoice.id,
            item_type="ONE_TIME_DEV",
            description=desc,
            fx_rate=invoice.fx_rate,
            amount_inr=amt,
            meta_json=json.dumps({"category": "One-Time Development"}),
        )
        db.session.add(item)
        db.session.flush()
        recalculate_invoice_totals(invoice)
        flash(f"Added one-time item '{desc}' (INR {format_inr(amt)}).", "success")
        return redirect(url_for("invoice_detail", invoice_id=invoice.id))

    @app.route("/admin/invoices/<int:invoice_id>/void", methods=["POST"])
    @admin_required
    def void_invoice(invoice_id: int):
        invoice = db.get_or_404(Invoice, invoice_id)
        if invoice.status == "PAID":
            flash("Cannot void an invoice that has already been paid.", "error")
        else:
            invoice.status = "VOID"
            db.session.commit()
            flash(f"Invoice {invoice.invoice_number} marked VOID.", "info")
        return redirect(url_for("invoice_detail", invoice_id=invoice.id))

    @app.route("/admin/invoices/<int:invoice_id>/pdf")
    @admin_required
    def admin_invoice_pdf(invoice_id: int):
        invoice = db.get_or_404(Invoice, invoice_id)
        pdf_bytes = generate_invoice_pdf(invoice)
        filename = f"{invoice.invoice_number}_{'receipt' if invoice.status == 'PAID' else 'invoice'}.pdf"
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------------
    # Settings (Gateway Toggle & FX Rate)
    # ------------------------------------------------------------------
    @app.route("/admin/settings", methods=["GET", "POST"])
    @admin_required
    def settings_page():
        if request.method == "POST":
            active_gw = request.form.get("active_gateway", "razorpay").strip().lower()
            if active_gw not in ("razorpay", "cashfree"):
                active_gw = "razorpay"
            try:
                fx_rate = float(request.form.get("usd_to_inr_rate", "86.50"))
                extra_pct = float(request.form.get("fx_extra_charge_pct", "0.0"))
                or_overhead_pct = float(
                    request.form.get(
                        "openrouter_overhead_pct",
                        AppSetting.get_float("OPENROUTER_RECHARGE_OVERHEAD_PCT", 28.5),
                    )
                )
                if fx_rate <= 0:
                    raise ValueError("FX rate must be positive.")
                if extra_pct < 0 or or_overhead_pct < 0:
                    raise ValueError("Extra charge % cannot be negative.")
                AppSetting.set_value("ACTIVE_GATEWAY", active_gw)
                AppSetting.set_value("USD_TO_INR_RATE", f"{fx_rate:.2f}")
                AppSetting.set_value("FX_EXTRA_CHARGE_PCT", f"{extra_pct:.2f}")
                AppSetting.set_value("OPENROUTER_RECHARGE_OVERHEAD_PCT", f"{or_overhead_pct:.2f}")
                db.session.commit()
                eff_fx = fx_rate * (1.0 + extra_pct / 100.0)
                flash(
                    f"Settings saved — Active Gateway: {active_gw.title()}, "
                    f"Base FX: ₹{fx_rate:.2f} + {extra_pct:.2f}% FX fee (Eff ₹{eff_fx:.2f}/USD), "
                    f"OpenRouter Recharge Fee: +{or_overhead_pct:.2f}%.",
                    "success",
                )
            except Exception as exc:
                db.session.rollback()
                flash(f"Failed to update settings: {exc}", "error")
            return redirect(url_for("settings_page"))

        gw = PaymentGateway()
        fx_info = get_fx_settings()
        return render_template(
            "admin/settings.html",
            active_gateway=gw.active_name,
            fx_rate=fx_info["base_fx_rate"],
            fx_extra_charge_pct=fx_info["extra_charge_pct"],
            openrouter_overhead_pct=fx_info["openrouter_overhead_pct"],
            effective_fx_rate=fx_info["effective_fx_rate"],
            fx_source=fx_info["fx_source"],
            fx_last_synced=fx_info["fx_last_synced"],
            razorpay_mock=gw.get_provider("razorpay").is_mock(),
            cashfree_mock=gw.get_provider("cashfree").is_mock(),
            railway_mock=get_railway_client().is_mock,
            database_type="PostgreSQL" if "postgresql" in app.config["SQLALCHEMY_DATABASE_URI"] else "SQLite (Local Dev)",
            ingest_api_key=app.config.get("INGEST_API_KEY", ""),
            app_base_url=request.host_url.rstrip("/"),
        )

    # ------------------------------------------------------------------
    # Client Self-Service Portal (/portal/login & /portal)
    # Read-only project-wise INR cost & invoices; hides all admin/settable values.
    # ------------------------------------------------------------------
    @app.route("/portal/login", methods=["GET", "POST"])
    def client_portal_login():
        if session.get("client_id"):
            return redirect(url_for("client_portal_dashboard"))
        if request.method == "POST":
            identifier = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            client = Client.query.filter(
                db.or_(
                    db.func.lower(Client.portal_username) == identifier,
                    db.func.lower(Client.email) == identifier,
                ),
                Client.is_active.is_(True),
            ).first()
            if client and client.check_portal_password(password):
                # Keep client session strictly isolated from admin session
                session.pop("is_admin", None)
                session["client_id"] = client.id
                session["client_company"] = client.company_name
                session.permanent = True
                return redirect(url_for("client_portal_dashboard"))
            flash("Invalid username or password. Please contact your billing administrator.", "error")
        return render_template("client_portal/login.html")

    @app.route("/portal/logout", methods=["POST", "GET"])
    def client_portal_logout():
        session.pop("client_id", None)
        session.pop("client_company", None)
        flash("Signed out of Client Portal.", "info")
        return redirect(url_for("client_portal_login"))

    @app.route("/portal")
    @client_required
    def client_portal_dashboard():
        client = db.session.get(Client, session["client_id"])
        if client is None or not client.is_active:
            session.pop("client_id", None)
            return redirect(url_for("client_portal_login"))

        selected_month = request.args.get("month") or current_billing_month()
        months = _available_months()
        if selected_month not in months:
            months.insert(0, selected_month)

        projects = (
            Project.query.filter_by(client_id=client.id, is_active=True)
            .order_by(Project.name.asc())
            .all()
        )
        proj_ids = [p.id for p in projects]
        snapshots_map = {}
        if proj_ids:
            snaps = UsageSnapshot.query.filter(
                UsageSnapshot.project_id.in_(proj_ids),
                UsageSnapshot.billing_month == selected_month,
            ).all()
            snapshots_map = {s.project_id: s for s in snaps}

        eff_fx = get_effective_fx_rate()
        p_starts = []
        p_ends = []
        for _snap in snapshots_map.values():
            bd = _snap.railway_breakdown
            if bd.get("period_start") and bd.get("period_end"):
                p_starts.append(bd["period_start"])
                p_ends.append(bd["period_end"])
        p_start_str = min(p_starts) if p_starts else None
        p_end_str = max(p_ends) if p_ends else None

        proj_meta = compute_period_projection_meta(selected_month, p_start_str, p_end_str)
        distinct_client_windows = set(
            (s.railway_breakdown.get("period_start"), s.railway_breakdown.get("period_end"))
            for s in snapshots_map.values()
            if s.railway_breakdown.get("period_start") and s.railway_breakdown.get("period_end")
        )
        has_mixed_periods = len(distinct_client_windows) > 1
        period_label = (
            f"{p_start_str} to {p_end_str} (per-project dates below)"
            if (has_mixed_periods and p_start_str and p_end_str)
            else (f"{p_start_str} to {p_end_str}" if (p_start_str and p_end_str) else selected_month)
        )

        project_rows = []
        subtotal_inr = 0.0
        total_ai_inr = 0.0
        total_platform_inr = 0.0
        proj_platform_inr = 0.0
        proj_ai_inr = 0.0
        proj_subtotal_inr = 0.0
        cycle_subtotal_inr = 0.0

        for p in projects:
            snap = snapshots_map.get(p.id)
            rw_usd = snap.railway_usd if snap else 0.0
            ai_usd = snap.ai_studio_usd if snap else 0.0
            bd = snap.railway_breakdown if snap else {}
            row_start = bd.get("period_start") or p_start_str
            row_end = bd.get("period_end") or p_end_str
            row_proj_meta = compute_period_projection_meta(selected_month, row_start, row_end)

            calc = calculate_project_billing(
                railway_usd=rw_usd,
                ai_studio_usd=ai_usd,
                fx_rate=eff_fx,
                markup_pct=p.markup_pct,
                monthly_dev_fee_inr=p.monthly_dev_fee_inr,
            )
            project_total = calc["project_total_inr"]
            ai_share_inr = round(ai_usd * eff_fx * (1.0 + p.markup_pct / 100.0), 2) if ai_usd > 0 else 0.0
            platform_ops_inr = round(max(0.0, project_total - ai_share_inr), 2)

            proj = project_project_monthly_inr(
                railway_usd=rw_usd,
                ai_studio_usd=ai_usd,
                fx_rate=eff_fx,
                markup_pct=p.markup_pct,
                fixed_ops_inr=p.monthly_dev_fee_inr,
                scale_factor=row_proj_meta["full_month_factor"],
            )
            cycle_proj = project_project_monthly_inr(
                railway_usd=rw_usd,
                ai_studio_usd=ai_usd,
                fx_rate=eff_fx,
                markup_pct=p.markup_pct,
                fixed_ops_inr=p.monthly_dev_fee_inr,
                scale_factor=row_proj_meta["cycle_factor"],
            )

            subtotal_inr = round(subtotal_inr + project_total, 2)
            total_ai_inr = round(total_ai_inr + ai_share_inr, 2)
            total_platform_inr = round(total_platform_inr + platform_ops_inr, 2)
            proj_platform_inr = round(proj_platform_inr + proj["proj_deploy_inr"], 2)
            proj_ai_inr = round(proj_ai_inr + proj["proj_ai_inr"], 2)
            proj_subtotal_inr = round(proj_subtotal_inr + proj["proj_total_inr"], 2)
            cycle_subtotal_inr = round(cycle_subtotal_inr + cycle_proj["proj_total_inr"], 2)

            project_rows.append(
                {
                    "name": p.name,
                    "description": p.description,
                    "period_start": row_start,
                    "period_end": row_end,
                    "elapsed_days": row_proj_meta["elapsed_days"],
                    "platform_ops_inr": platform_ops_inr,
                    "ai_usage_inr": ai_share_inr,
                    "prompt_tokens": snap.total_prompt_tokens if snap else 0,
                    "output_tokens": snap.total_output_tokens if snap else 0,
                    "total_inr": project_total,
                    "proj_deploy_inr": proj["proj_deploy_inr"],
                    "proj_ai_inr": proj["proj_ai_inr"],
                    "proj_total_inr": proj["proj_total_inr"],
                    "activity_report": bd.get("activity_report"),
                    "has_snapshot": snap is not None,
                }
            )

        gst_amount_inr = round(subtotal_inr * (client.gst_pct / 100.0), 2) if client.gst_enabled else 0.0
        grand_total_inr = round(subtotal_inr + gst_amount_inr, 2)
        proj_gst_inr = round(proj_subtotal_inr * (client.gst_pct / 100.0), 2) if client.gst_enabled else 0.0
        proj_grand_total_inr = round(proj_subtotal_inr + proj_gst_inr, 2)
        cycle_grand_total_inr = round(
            cycle_subtotal_inr * (1.0 + (client.gst_pct / 100.0 if client.gst_enabled else 0.0)), 2
        )

        # Only show issued SENT and PAID invoices (hide internal DRAFT / VOID)
        client_invoices = (
            Invoice.query.filter(
                Invoice.client_id == client.id,
                Invoice.status.in_(("SENT", "PAID")),
            )
            .order_by(Invoice.created_at.desc())
            .all()
        )
        outstanding_inr = round(
            sum(inv.total_inr for inv in client_invoices if inv.status == "SENT"), 2
        )

        return render_template(
            "client_portal/dashboard.html",
            client=client,
            selected_month=selected_month,
            months=months,
            period_label=period_label,
            proj_meta=proj_meta,
            project_rows=project_rows,
            total_platform_inr=total_platform_inr,
            total_ai_inr=total_ai_inr,
            subtotal_inr=subtotal_inr,
            gst_amount_inr=gst_amount_inr,
            grand_total_inr=grand_total_inr,
            proj_platform_inr=proj_platform_inr,
            proj_ai_inr=proj_ai_inr,
            proj_subtotal_inr=proj_subtotal_inr,
            proj_gst_inr=proj_gst_inr,
            proj_grand_total_inr=proj_grand_total_inr,
            cycle_subtotal_inr=cycle_subtotal_inr,
            cycle_grand_total_inr=cycle_grand_total_inr,
            outstanding_inr=outstanding_inr,
            client_invoices=client_invoices,
        )

    # ------------------------------------------------------------------
    # Public Client Payment Portal (/pay/<public_token>)
    # ------------------------------------------------------------------
    @app.route("/pay/<public_token>")
    def public_pay_page(public_token: str):
        invoice = Invoice.query.filter_by(public_token=public_token).first()
        if invoice is None:
            abort(404)

        gw = PaymentGateway()
        verified_payment = invoice.latest_verified_payment
        returned_flag = request.args.get("returned") == "1"

        return render_template(
            "public/pay.html",
            invoice=invoice,
            active_gateway=gw.active_name,
            gateway_mock=gw.active_provider.is_mock(),
            verified_payment=verified_payment,
            returned_flag=returned_flag,
        )

    @app.route("/pay/<public_token>/initiate", methods=["POST"])
    def initiate_public_payment(public_token: str):
        invoice = Invoice.query.filter_by(public_token=public_token).first()
        if invoice is None:
            abort(404)

        if invoice.status == "PAID":
            flash("This invoice has already been paid.", "info")
            return redirect(url_for("public_pay_page", public_token=public_token))
        if invoice.status == "VOID":
            flash("This invoice has been voided and cannot be paid.", "error")
            return redirect(url_for("public_pay_page", public_token=public_token))

        gw = PaymentGateway()
        try:
            base_url = request.host_url.rstrip("/")
            payment = gw.create_payment_link(invoice, base_url=base_url)
            return redirect(payment.payment_url)
        except Exception as exc:
            flash(f"Could not initialize {gw.active_name.title()} payment session: {exc}", "error")
            return redirect(url_for("public_pay_page", public_token=public_token))

    @app.route("/pay/<public_token>/receipt.pdf")
    def public_receipt_pdf(public_token: str):
        invoice = Invoice.query.filter_by(public_token=public_token).first()
        if invoice is None:
            abort(404)
        pdf_bytes = generate_invoice_pdf(invoice)
        suffix = "receipt" if invoice.status == "PAID" else "invoice"
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{invoice.invoice_number}_{suffix}.pdf"'},
        )

    # ------------------------------------------------------------------
    # Mock Checkout Simulator (dispatches REAL HMAC-signed webhook!)
    # ------------------------------------------------------------------
    @app.route("/mock-checkout/<gateway_name>/<order_ref>")
    def mock_checkout_page(gateway_name: str, order_ref: str):
        payment = Payment.query.filter_by(
            gateway=gateway_name.lower(),
            gateway_order_id=order_ref,
            mode="mock",
        ).first()
        if payment is None:
            abort(404)
        return render_template(
            "public/mock_checkout.html",
            payment=payment,
            invoice=payment.invoice,
            gateway_name=gateway_name.lower(),
        )

    @app.route("/mock-checkout/<gateway_name>/<order_ref>/complete", methods=["POST"])
    def complete_mock_checkout(gateway_name: str, order_ref: str):
        gateway_name = gateway_name.lower()
        payment = Payment.query.filter_by(
            gateway=gateway_name,
            gateway_order_id=order_ref,
            mode="mock",
        ).first()
        if payment is None:
            abort(404)

        outcome = request.form.get("outcome", "success")
        gw = PaymentGateway(gateway_name)
        provider = gw.get_provider(gateway_name)

        if gateway_name == "razorpay":
            payload_obj = {
                "id": f"evt_mock_{uuid.uuid4().hex[:10]}",
                "event": "payment_link.paid" if outcome == "success" else "payment.failed",
                "payload": {
                    "payment_link": {
                        "entity": {
                            "id": payment.gateway_link_id,
                            "reference_id": payment.gateway_order_id,
                            "amount": int(round(payment.amount_inr * 100)),
                            "status": "paid" if outcome == "success" else "cancelled",
                        }
                    },
                    "payment": {
                        "entity": {
                            "id": f"pay_rzp_{uuid.uuid4().hex[:12]}",
                            "status": "captured" if outcome == "success" else "failed",
                        }
                    },
                },
            }
        else:
            payload_obj = {
                "type": "PAYMENT_SUCCESS_WEBHOOK" if outcome == "success" else "PAYMENT_FAILED_WEBHOOK",
                "event_time": datetime.now(timezone.utc).isoformat(),
                "data": {
                    "link_id": payment.gateway_order_id,
                    "cf_link_id": payment.gateway_link_id,
                    "order": {"order_id": payment.gateway_order_id, "order_amount": payment.amount_inr},
                    "payment": {
                        "cf_payment_id": f"cf_pay_{uuid.uuid4().hex[:12]}",
                        "payment_status": "SUCCESS" if outcome == "success" else "FAILED",
                    },
                },
            }

        raw_body = json.dumps(payload_obj).encode("utf-8")
        signed_headers = provider.sign_payload(raw_body)

        # Process through the EXACT same cryptographic webhook verification pipeline
        ok, result, status_code = gw.process_verified_webhook(gateway_name, signed_headers, raw_body)
        if ok and outcome == "success":
            flash(
                f"Payment verified via {gateway_name.title()} HMAC-SHA256 webhook. Receipt is now ready.",
                "success",
            )
        elif ok and outcome != "success":
            flash("Simulated payment failure recorded via webhook. Invoice remains unpaid.", "error")
        else:
            flash(f"Webhook verification failed: {result.get('error')}", "error")

        return redirect(url_for("public_pay_page", public_token=payment.invoice.public_token))

    # ------------------------------------------------------------------
    # Live / External Gateway Webhooks (HMAC-SHA256 Verified)
    # ------------------------------------------------------------------
    @app.route("/webhooks/razorpay", methods=["POST"])
    def webhook_razorpay():
        raw_body = request.get_data()
        gw = PaymentGateway("razorpay")
        ok, body, status_code = gw.process_verified_webhook("razorpay", dict(request.headers), raw_body)
        return jsonify(body), status_code

    @app.route("/webhooks/cashfree", methods=["POST"])
    def webhook_cashfree():
        raw_body = request.get_data()
        gw = PaymentGateway("cashfree")
        ok, body, status_code = gw.process_verified_webhook("cashfree", dict(request.headers), raw_body)
        return jsonify(body), status_code


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
