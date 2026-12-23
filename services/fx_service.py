from datetime import datetime, timezone
from typing import Dict, Any, Tuple
import requests
from flask import current_app

from models import db, AppSetting


def fetch_live_usd_to_inr() -> Tuple[float, str, str]:
    """
    Fetch live USD -> INR market conversion rate from reliable public FX feeds.
    Returns (rate, source_name, updated_timestamp_utc).
    """
    errors = []

    # Primary: ExchangeRate-API Open Access
    try:
        resp = requests.get("https://open.er-api.com/v6/latest/USD", timeout=8)
        resp.raise_for_status()
        data = resp.json()
        rate = float(data["rates"]["INR"])
        if rate > 10.0:
            updated = data.get("time_last_update_utc") or datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
            return round(rate, 4), "ExchangeRate-API (Live)", str(updated)
    except Exception as exc:
        errors.append(f"open.er-api: {exc}")

    # Fallback: Frankfurter (ECB)
    try:
        resp = requests.get("https://api.frankfurter.app/latest?from=USD&to=INR", timeout=8)
        resp.raise_for_status()
        data = resp.json()
        rate = float(data["rates"]["INR"])
        if rate > 10.0:
            updated = data.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
            return round(rate, 4), "ECB / Frankfurter (Live)", str(updated)
    except Exception as exc:
        errors.append(f"frankfurter: {exc}")

    raise RuntimeError("Could not fetch live USD->INR rate: " + "; ".join(errors))


def get_fx_settings() -> Dict[str, Any]:
    """Return base FX rate, extra forex/card charge %, OpenRouter recharge overhead %, and effective INR rate."""
    default_fx = float(current_app.config.get("USD_TO_INR_RATE", 86.50))
    default_extra = float(current_app.config.get("FX_EXTRA_CHARGE_PCT", 3.5))
    default_or_overhead = float(current_app.config.get("OPENROUTER_RECHARGE_OVERHEAD_PCT", 28.5))

    base_fx = AppSetting.get_float("USD_TO_INR_RATE", default_fx)
    extra_pct = AppSetting.get_float("FX_EXTRA_CHARGE_PCT", default_extra)
    or_overhead_pct = AppSetting.get_float("OPENROUTER_RECHARGE_OVERHEAD_PCT", default_or_overhead)
    effective_fx = round(base_fx * (1.0 + extra_pct / 100.0), 4)

    return {
        "base_fx_rate": round(base_fx, 4),
        "extra_charge_pct": round(extra_pct, 2),
        "openrouter_overhead_pct": round(or_overhead_pct, 2),
        "effective_fx_rate": effective_fx,
        "fx_source": AppSetting.get_value("FX_SOURCE", "Configured"),
        "fx_last_synced": AppSetting.get_value("FX_LAST_SYNCED", ""),
    }


def refresh_live_fx_rate() -> Dict[str, Any]:
    """Fetch and persist the latest live USD -> INR rate into AppSetting."""
    rate, source, updated = fetch_live_usd_to_inr()
    AppSetting.set_value("USD_TO_INR_RATE", f"{rate:.2f}", "Base USD to INR exchange rate")
    AppSetting.set_value("FX_SOURCE", source, "Source of latest USD to INR exchange rate")
    AppSetting.set_value("FX_LAST_SYNCED", updated, "Timestamp of last live FX rate sync")
    db.session.commit()
    return get_fx_settings()
