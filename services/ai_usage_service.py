from datetime import datetime, timezone
from typing import Dict, Any, Optional
from flask import Blueprint, request, jsonify, current_app

from models import db, Project, AIRateCard, AIUsageLog, UsageSnapshot, AppSetting, utcnow

ai_usage_bp = Blueprint("ai_usage_api", __name__)


def current_billing_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def log_ai_usage_event(
    *,
    project_id: Optional[int] = None,
    api_key_label: Optional[str] = None,
    model_name: str,
    prompt_tokens: int,
    output_tokens: int,
    cost_usd_override: Optional[float] = None,
    billing_month: Optional[str] = None,
    notes: str = "",
) -> Dict[str, Any]:
    """Validate and record a single AI token usage event (Direct Gemini or OpenRouter fallback)."""
    project = None
    if project_id is not None:
        project = db.session.get(Project, int(project_id))
    if project is None and api_key_label:
        project = Project.query.filter_by(ai_key_label=api_key_label).first()
    if project is None:
        raise ValueError("Project not found for provided project_id or api_key_label.")

    raw_model = model_name.strip()
    normalized_model = raw_model.lower()
    if normalized_model.startswith("google/"):
        normalized_model = normalized_model[len("google/"):]
    # Strip OpenRouter :free / :nitro suffix if present
    if ":" in normalized_model:
        normalized_model = normalized_model.split(":", 1)[0]

    rate_card = AIRateCard.query.filter_by(model_name=raw_model, is_active=True).first()
    if rate_card is None:
        rate_card = AIRateCard.query.filter(
            db.func.lower(AIRateCard.model_name) == normalized_model,
            AIRateCard.is_active.is_(True),
        ).first()
    if rate_card is None:
        # Smart tier fallback for Gemini & OpenRouter fallback models so live telemetry is never dropped
        if "claude" in normalized_model:
            rate_card = AIRateCard.query.filter_by(model_name="anthropic/claude-3.5-sonnet", is_active=True).first()
        elif "grok" in normalized_model:
            rate_card = AIRateCard.query.filter_by(model_name="x-ai/grok-4.6", is_active=True).first()
        elif "gpt-4o-mini" in normalized_model:
            rate_card = AIRateCard.query.filter_by(model_name="openai/gpt-4o-mini", is_active=True).first()
        elif "lite" in normalized_model:
            rate_card = AIRateCard.query.filter_by(model_name="gemini-3.5-flash-lite", is_active=True).first()
        elif "pro" in normalized_model:
            rate_card = AIRateCard.query.filter_by(model_name="gemini-2.5-pro", is_active=True).first()
        elif "flash" in normalized_model:
            rate_card = AIRateCard.query.filter_by(model_name="gemini-2.5-flash", is_active=True).first()

    p_tokens = max(0, int(prompt_tokens))
    o_tokens = max(0, int(output_tokens))

    if cost_usd_override is not None and float(cost_usd_override) >= 0:
        base_cost_usd = round(float(cost_usd_override), 6)
        stored_model = rate_card.model_name if rate_card else raw_model
    elif rate_card is not None:
        base_cost_usd = rate_card.compute_cost_usd(p_tokens, o_tokens)
        stored_model = rate_card.model_name
    else:
        raise ValueError(f"Unknown or inactive AI model rate card: '{model_name}'.")

    # Apply OpenRouter card recharge overhead (e.g., $12.85 charged per $10.00 credit = +28.5%)
    # strictly to OpenRouter calls (identified by notes or provider/model slash format).
    is_openrouter_call = ("openrouter" in (notes or "").lower()) or ("/" in raw_model)
    if is_openrouter_call:
        or_overhead_pct = AppSetting.get_float(
            "OPENROUTER_RECHARGE_OVERHEAD_PCT",
            float(current_app.config.get("OPENROUTER_RECHARGE_OVERHEAD_PCT", 28.5)),
        )
        cost_usd = round(base_cost_usd * (1.0 + or_overhead_pct / 100.0), 6)
    else:
        cost_usd = base_cost_usd

    month_str = (billing_month or current_billing_month()).strip()

    log_entry = AIUsageLog(
        project_id=project.id,
        api_key_label=(api_key_label or project.ai_key_label),
        model_name=stored_model,
        prompt_tokens=p_tokens,
        output_tokens=o_tokens,
        cost_usd=cost_usd,
        billing_month=month_str,
        is_reconciliation_adjustment=False,
        notes=notes,
    )
    db.session.add(log_entry)
    db.session.flush()

    # Keep UsageSnapshot in sync if one already exists for this month
    snapshot = UsageSnapshot.query.filter_by(
        project_id=project.id,
        billing_month=month_str,
    ).first()
    if snapshot is not None:
        snapshot.ai_studio_logged_usd = round(snapshot.ai_studio_logged_usd + cost_usd, 4)
        snapshot.total_prompt_tokens += p_tokens
        snapshot.total_output_tokens += o_tokens
        if snapshot.ai_studio_manual_usd is not None:
            snapshot.ai_adjustment_usd = round(
                snapshot.ai_studio_manual_usd - snapshot.ai_studio_logged_usd, 4
            )
            snapshot.ai_studio_usd = round(snapshot.ai_studio_manual_usd, 4)
        else:
            snapshot.ai_studio_usd = round(snapshot.ai_studio_logged_usd, 4)
        snapshot.synced_at = utcnow()

    db.session.commit()

    return {
        "id": log_entry.id,
        "project_id": project.id,
        "project_name": project.name,
        "api_key_label": log_entry.api_key_label,
        "model_name": log_entry.model_name,
        "prompt_tokens": p_tokens,
        "output_tokens": o_tokens,
        "cost_usd": cost_usd,
        "billing_month": month_str,
    }


def reconcile_monthly_ai_usage(
    project_id: int,
    billing_month: str,
    manual_ai_studio_total_usd: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Compare sum(ai_usage_logs) against an optional manual AI Studio console total.
    If manual_ai_studio_total_usd is provided, computes the variance and stores an
    adjustment log & updates the UsageSnapshot so billing reflects the reconciled total.
    If manual_ai_studio_total_usd is None, clears any manual override and reverts to logged sum.
    """
    project = db.session.get(Project, int(project_id))
    if project is None:
        raise ValueError(f"Project {project_id} not found.")

    base_logs = AIUsageLog.query.filter_by(
        project_id=project.id,
        billing_month=billing_month,
        is_reconciliation_adjustment=False,
    ).all()

    logged_sum = round(sum(l.cost_usd for l in base_logs), 6)
    prompt_tokens = sum(l.prompt_tokens for l in base_logs)
    output_tokens = sum(l.output_tokens for l in base_logs)

    # Remove previous reconciliation adjustment entries for this project & month
    AIUsageLog.query.filter_by(
        project_id=project.id,
        billing_month=billing_month,
        is_reconciliation_adjustment=True,
    ).delete()

    snapshot = UsageSnapshot.query.filter_by(
        project_id=project.id,
        billing_month=billing_month,
    ).first()
    if snapshot is None:
        snapshot = UsageSnapshot(project_id=project.id, billing_month=billing_month)
        db.session.add(snapshot)

    snapshot.ai_studio_logged_usd = round(logged_sum, 4)
    snapshot.total_prompt_tokens = prompt_tokens
    snapshot.total_output_tokens = output_tokens

    adjustment_usd = 0.0
    final_ai_usd = round(logged_sum, 4)

    if manual_ai_studio_total_usd is not None:
        manual_val = round(max(0.0, float(manual_ai_studio_total_usd)), 6)
        adjustment_usd = round(manual_val - logged_sum, 6)
        final_ai_usd = manual_val
        snapshot.ai_studio_manual_usd = manual_val
        snapshot.ai_adjustment_usd = adjustment_usd
        snapshot.ai_studio_usd = final_ai_usd

        if abs(adjustment_usd) >= 0.0001:
            adj_log = AIUsageLog(
                project_id=project.id,
                api_key_label=project.ai_key_label,
                model_name="reconciliation-adjustment",
                prompt_tokens=0,
                output_tokens=0,
                cost_usd=adjustment_usd,
                billing_month=billing_month,
                is_reconciliation_adjustment=True,
                notes=f"AI Studio monthly console reconciliation (manual=${manual_val:.4f} vs logged=${logged_sum:.4f})",
            )
            db.session.add(adj_log)
    else:
        snapshot.ai_studio_manual_usd = None
        snapshot.ai_adjustment_usd = 0.0
        snapshot.ai_studio_usd = final_ai_usd

    snapshot.synced_at = utcnow()
    db.session.commit()

    variance_pct = (
        round((adjustment_usd / logged_sum) * 100.0, 2) if logged_sum > 0 else 0.0
    )

    return {
        "project_id": project.id,
        "project_name": project.name,
        "billing_month": billing_month,
        "logged_usd": round(logged_sum, 4),
        "manual_usd": snapshot.ai_studio_manual_usd,
        "adjustment_usd": adjustment_usd,
        "variance_pct": variance_pct,
        "reconciled_usd": final_ai_usd,
        "total_prompt_tokens": prompt_tokens,
        "total_output_tokens": output_tokens,
    }


@ai_usage_bp.route("/api/usage/ai", methods=["POST"])
def ingest_ai_usage():
    """
    Protected endpoint (X-Ingest-Key) to log AI token usage and compute cost_usd.
    Body JSON: {project_id, api_key_label, model_name, prompt_tokens, output_tokens, billing_month?}
    """
    expected_key = current_app.config.get("INGEST_API_KEY", "")
    provided_key = request.headers.get("X-Ingest-Key", "").strip()
    if not expected_key or provided_key != expected_key:
        return jsonify({"error": "Unauthorized: invalid or missing X-Ingest-Key header."}), 401

    payload = request.get_json(silent=True) or {}
    model_name = (payload.get("model_name") or "").strip()
    if not model_name:
        return jsonify({"error": "Missing required field: model_name"}), 400

    try:
        prompt_tokens = int(payload.get("prompt_tokens", 0))
        output_tokens = int(payload.get("output_tokens", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "prompt_tokens and output_tokens must be integers"}), 400

    raw_cost = payload.get("cost_usd")
    cost_override = None
    if raw_cost is not None and raw_cost != "":
        try:
            cost_override = float(raw_cost)
        except (TypeError, ValueError):
            cost_override = None

    try:
        result = log_ai_usage_event(
            project_id=payload.get("project_id"),
            api_key_label=payload.get("api_key_label"),
            model_name=model_name,
            prompt_tokens=prompt_tokens,
            output_tokens=output_tokens,
            cost_usd_override=cost_override,
            billing_month=payload.get("billing_month"),
            notes=(payload.get("notes") or "")[:255],
        )
        return jsonify({"status": "logged", "data": result}), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": f"Failed to log AI usage: {exc}"}), 500
