"""
Read-only OpenRouter Usage Client for CloudBill Portal.
Queries GET https://openrouter.ai/api/v1/key using a project's OPENROUTER_API_KEY
to retrieve exact billed USD usage (monthly, weekly, daily, total) without making
any LLM calls or modifying anything on OpenRouter.
"""
from typing import Dict, Any
import requests


OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"


def fetch_openrouter_key_usage(api_key: str) -> Dict[str, Any]:
    """Return read-only USD usage stats for an OpenRouter API key."""
    key = (api_key or "").lstrip("\ufeff").strip()
    if not key:
        return {"configured": False, "usage_monthly_usd": 0.0}

    resp = requests.get(
        OPENROUTER_KEY_URL,
        headers={"Authorization": f"Bearer {key}"},
        timeout=10,
    )
    resp.raise_for_status()
    payload = resp.json()
    data = payload.get("data") or payload

    usage_total = float(data.get("usage") or 0.0)
    usage_monthly = float(data.get("usage_monthly") if data.get("usage_monthly") is not None else usage_total)
    usage_weekly = float(data.get("usage_weekly") or 0.0)
    usage_daily = float(data.get("usage_daily") or 0.0)

    return {
        "configured": True,
        "label": data.get("label") or "",
        "usage_total_usd": round(usage_total, 6),
        "usage_monthly_usd": round(usage_monthly, 6),
        "usage_weekly_usd": round(usage_weekly, 6),
        "usage_daily_usd": round(usage_daily, 6),
        "limit_usd": data.get("limit"),
        "limit_remaining_usd": data.get("limit_remaining"),
    }
