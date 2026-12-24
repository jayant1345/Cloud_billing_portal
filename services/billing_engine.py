import calendar
import json
import uuid
from datetime import date, datetime, timedelta
from typing import Dict, Any, List, Optional
from flask import current_app

from models import (
    db,
    Client,
    Project,
    UsageSnapshot,
    Invoice,
    InvoiceItem,
    AppSetting,
    utcnow,
)
from services.railway_client import sync_project_snapshot
from services.fx_service import get_fx_settings


def get_effective_fx_rate() -> float:
    return get_fx_settings()["effective_fx_rate"]


def calculate_project_billing(
    *,
    railway_usd: float,
    ai_studio_usd: float,
    fx_rate: float,
    markup_pct: float,
    monthly_dev_fee_inr: float,
) -> Dict[str, float]:
    """
    Exact project monthly billing formula:
    Cloud_USD = Railway_USD + AI_Studio_USD
    Cloud_INR_With_Markup = Cloud_USD * USD_TO_INR_RATE * (1 + markup_pct / 100)
    Project_Total_INR = Cloud_INR_With_Markup + monthly_dev_fee_inr
    """
    r_usd = round(float(railway_usd or 0.0), 4)
    a_usd = round(float(ai_studio_usd or 0.0), 4)
    cloud_usd = round(r_usd + a_usd, 4)
    fx = float(fx_rate)
    markup = float(markup_pct or 0.0)
    dev_fee = round(float(monthly_dev_fee_inr or 0.0), 2)

    cloud_base_inr = round(cloud_usd * fx, 2)
    markup_amount_inr = round(cloud_base_inr * (markup / 100.0), 2)
    cloud_inr_with_markup = round(cloud_usd * fx * (1.0 + markup / 100.0), 2)
    project_total_inr = round(cloud_inr_with_markup + dev_fee, 2)

    return {
        "railway_usd": r_usd,
        "ai_studio_usd": a_usd,
        "cloud_usd": cloud_usd,
        "fx_rate": fx,
        "markup_pct": markup,
        "cloud_base_inr": cloud_base_inr,
        "markup_amount_inr": markup_amount_inr,
        "cloud_inr_with_markup": cloud_inr_with_markup,
        "monthly_dev_fee_inr": dev_fee,
        "project_total_inr": project_total_inr,
    }


def next_invoice_number(billing_month: str) -> str:
    prefix = f"CB-{billing_month}-"
    existing = (
        Invoice.query.filter(Invoice.invoice_number.like(f"{prefix}%"))
        .order_by(Invoice.invoice_number.desc())
        .all()
    )
    max_seq = 0
    for inv in existing:
        try:
            seq = int(inv.invoice_number.replace(prefix, ""))
            if seq > max_seq:
                max_seq = seq
        except ValueError:
            continue
    return f"{prefix}{max_seq + 1:03d}"


def preview_client_invoice(
    client: Client,
    billing_month: str,
    one_time_items: Optional[List[Dict[str, Any]]] = None,
    fx_rate: Optional[float] = None,
    ensure_snapshots: bool = True,
) -> Dict[str, Any]:
    """Compute a full invoice breakdown preview for a client without committing an Invoice."""
    fx = float(fx_rate) if fx_rate is not None else get_effective_fx_rate()
    projects = Project.query.filter_by(client_id=client.id, is_active=True).order_by(Project.id.asc()).all()

    project_lines = []
    subtotal_inr = 0.0

    for project in projects:
        snap = UsageSnapshot.query.filter_by(
            project_id=project.id,
            billing_month=billing_month,
        ).first()
        if snap is None and ensure_snapshots:
            snap = sync_project_snapshot(project, billing_month)
            db.session.commit()

        railway_usd = snap.railway_usd if snap else 0.0
        ai_usd = snap.ai_studio_usd if snap else 0.0
        calc = calculate_project_billing(
            railway_usd=railway_usd,
            ai_studio_usd=ai_usd,
            fx_rate=fx,
            markup_pct=project.markup_pct,
            monthly_dev_fee_inr=project.monthly_dev_fee_inr,
        )
        subtotal_inr += calc["project_total_inr"]
        project_lines.append(
            {
                "project": project,
                "snapshot": snap,
                "prompt_tokens": snap.total_prompt_tokens if snap else 0,
                "output_tokens": snap.total_output_tokens if snap else 0,
                "ai_adjustment_usd": snap.ai_adjustment_usd if snap else 0.0,
                **calc,
            }
        )

    cleaned_one_time = []
    for item in one_time_items or []:
        desc = (item.get("description") or "").strip()
        try:
            amt = round(float(item.get("amount_inr") or 0.0), 2)
        except (TypeError, ValueError):
            amt = 0.0
        if desc and amt > 0:
            cleaned_one_time.append({"description": desc, "amount_inr": amt})
            subtotal_inr += amt

    subtotal_inr = round(subtotal_inr, 2)
    gst_pct = float(client.gst_pct if client.gst_enabled else 0.0)
    gst_amount_inr = round(subtotal_inr * (gst_pct / 100.0), 2) if client.gst_enabled else 0.0
    total_inr = round(subtotal_inr + gst_amount_inr, 2)

    return {
        "client": client,
        "billing_month": billing_month,
        "fx_rate": fx,
        "project_lines": project_lines,
        "one_time_items": cleaned_one_time,
        "subtotal_inr": subtotal_inr,
        "gst_enabled": client.gst_enabled,
        "gst_pct": gst_pct,
        "gst_amount_inr": gst_amount_inr,
        "total_inr": total_inr,
    }


def build_invoice_for_client(
    client: Client,
    billing_month: str,
    one_time_items: Optional[List[Dict[str, Any]]] = None,
    fx_rate: Optional[float] = None,
    notes: str = "",
    due_days: int = 7,
    approve_immediately: bool = False,
) -> Invoice:
    """Persist a calculated monthly Invoice + InvoiceItems for a client."""
    preview = preview_client_invoice(
        client=client,
        billing_month=billing_month,
        one_time_items=one_time_items,
        fx_rate=fx_rate,
        ensure_snapshots=True,
    )

    today = date.today()
    invoice = Invoice(
        invoice_number=next_invoice_number(billing_month),
        public_token=str(uuid.uuid4()),
        client_id=client.id,
        billing_month=billing_month,
        status="SENT" if approve_immediately else "DRAFT",
        fx_rate=preview["fx_rate"],
        subtotal_inr=preview["subtotal_inr"],
        gst_enabled=preview["gst_enabled"],
        gst_pct=preview["gst_pct"],
        gst_amount_inr=preview["gst_amount_inr"],
        total_inr=preview["total_inr"],
        notes=(notes or "").strip(),
        issue_date=today,
        due_date=today + timedelta(days=max(1, int(due_days))),
        approved_at=utcnow() if approve_immediately else None,
    )
    db.session.add(invoice)
    db.session.flush()

    for line in preview["project_lines"]:
        proj = line["project"]
        snap = line.get("snapshot")
        bd = snap.railway_breakdown if snap else {}
        activity_report = bd.get("activity_report") or None
        meta = {
            "project_name": proj.name,
            "railway_project_id": proj.railway_project_id,
            "ai_key_label": proj.ai_key_label,
            "period_start": bd.get("period_start") or "",
            "period_end": bd.get("period_end") or "",
            "prompt_tokens": line["prompt_tokens"],
            "output_tokens": line["output_tokens"],
            "ai_adjustment_usd": line["ai_adjustment_usd"],
            "cloud_base_inr": line["cloud_base_inr"],
            "markup_amount_inr": line["markup_amount_inr"],
        }
        if activity_report:
            meta["activity_report"] = activity_report
        item = InvoiceItem(
            invoice_id=invoice.id,
            project_id=proj.id,
            item_type="PROJECT_USAGE",
            description=f"{proj.name} — Cloud Infrastructure, AI Tokens & Monthly Retainer",
            railway_usd=line["railway_usd"],
            ai_studio_usd=line["ai_studio_usd"],
            fx_rate=line["fx_rate"],
            markup_pct=line["markup_pct"],
            cloud_inr_with_markup=line["cloud_inr_with_markup"],
            monthly_dev_fee_inr=line["monthly_dev_fee_inr"],
            amount_inr=line["project_total_inr"],
            meta_json=json.dumps(meta),
        )
        db.session.add(item)

    for ot in preview["one_time_items"]:
        item = InvoiceItem(
            invoice_id=invoice.id,
            project_id=None,
            item_type="ONE_TIME_DEV",
            description=ot["description"],
            railway_usd=0.0,
            ai_studio_usd=0.0,
            fx_rate=preview["fx_rate"],
            markup_pct=0.0,
            cloud_inr_with_markup=0.0,
            monthly_dev_fee_inr=0.0,
            amount_inr=ot["amount_inr"],
            meta_json=json.dumps({"category": "One-Time Development"}),
        )
        db.session.add(item)

    db.session.commit()
    return invoice


def compute_period_projection_meta(
    billing_month: str,
    period_start: Optional[str] = None,
    period_end: Optional[str] = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Compute elapsed days & projection multiplier for a YYYY-MM billing month or custom date range.
    - For past completed months, scale_factor = 1.0 (actual == full month).
    - For active/partial windows (e.g. Dec 14 - Dec 23 = 10 days out of 31),
      scales metered usage (Railway deployment + AI tokens) to a full-month run rate.
    """
    ref_today = today or date.today()
    y, m = map(int, billing_month.split("-"))
    days_in_month = calendar.monthrange(y, m)[1]
    month_start = date(y, m, 1)
    month_end = date(y, m, days_in_month)

    try:
        p_start = datetime.strptime(period_start[:10], "%Y-%m-%d").date() if period_start else month_start
    except Exception:
        p_start = month_start
    try:
        p_end = datetime.strptime(period_end[:10], "%Y-%m-%d").date() if period_end else month_end
    except Exception:
        p_end = month_end

    # Cap observed end date at today so future days in the month aren't counted as elapsed
    effective_end = min(p_end, ref_today) if p_start <= ref_today else p_end
    elapsed_days = max(1, (effective_end - p_start).days + 1)

    is_completed_month = (ref_today > month_end) and (p_start == month_start) and (p_end >= month_end)
    if is_completed_month or elapsed_days >= days_in_month:
        full_month_factor = 1.0
        cycle_days = days_in_month
        cycle_factor = 1.0
    else:
        full_month_factor = round(days_in_month / float(elapsed_days), 6)
        # Remaining cycle from p_start through month_end (e.g. Dec 14 -> Dec 31 = 18 days)
        cycle_days = max(elapsed_days, (month_end - p_start).days + 1)
        cycle_factor = round(cycle_days / float(elapsed_days), 6)

    return {
        "billing_month": billing_month,
        "days_in_month": days_in_month,
        "elapsed_days": elapsed_days,
        "cycle_days": cycle_days,
        "full_month_factor": full_month_factor,
        "cycle_factor": cycle_factor,
        "is_completed_month": is_completed_month,
        "is_partial_start": p_start > month_start,
        "period_start": p_start.strftime("%Y-%m-%d"),
        "period_end": effective_end.strftime("%Y-%m-%d"),
        "month_end": month_end.strftime("%Y-%m-%d"),
    }


def project_project_monthly_inr(
    *,
    railway_usd: float,
    ai_studio_usd: float,
    fx_rate: float,
    markup_pct: float,
    fixed_ops_inr: float,
    scale_factor: float,
) -> Dict[str, float]:
    """
    Project full-month Deployment (Railway + fixed platform/agent ops) and AI Tokens in INR.
    Only metered usage (Railway + AI tokens) scales with scale_factor; fixed monthly ops stays flat.
    """
    mult = 1.0 + float(markup_pct or 0.0) / 100.0
    cur_rw_inr = round(float(railway_usd or 0.0) * float(fx_rate) * mult, 2)
    cur_ai_inr = round(float(ai_studio_usd or 0.0) * float(fx_rate) * mult, 2)
    fixed_inr = round(float(fixed_ops_inr or 0.0), 2)

    proj_rw_metered_inr = round(cur_rw_inr * float(scale_factor), 2)
    proj_deploy_total_inr = round(proj_rw_metered_inr + fixed_inr, 2)
    proj_ai_inr = round(cur_ai_inr * float(scale_factor), 2)
    proj_total_inr = round(proj_deploy_total_inr + proj_ai_inr, 2)

    return {
        "cur_deploy_inr": round(cur_rw_inr + fixed_inr, 2),
        "cur_ai_inr": cur_ai_inr,
        "proj_rw_metered_inr": proj_rw_metered_inr,
        "proj_deploy_inr": proj_deploy_total_inr,
        "proj_ai_inr": proj_ai_inr,
        "proj_total_inr": proj_total_inr,
    }


def recalculate_invoice_totals(invoice: Invoice) -> Invoice:
    """Recalculate invoice subtotal, GST, and grand total after adding/removing items."""
    subtotal = round(sum(item.amount_inr for item in invoice.items), 2)
    gst_amount = round(subtotal * (invoice.gst_pct / 100.0), 2) if invoice.gst_enabled else 0.0
    invoice.subtotal_inr = subtotal
    invoice.gst_amount_inr = gst_amount
    invoice.total_inr = round(subtotal + gst_amount, 2)
    db.session.commit()
    return invoice
