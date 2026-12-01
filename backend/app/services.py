import calendar
import json
import logging
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import google.generativeai as genai

from app.auth import get_password_hash
from app.config import get_settings
from app.database import get_supabase_client
from app.models import AppSettings, RecurringExpense, SpendEntry

logger = logging.getLogger("uvicorn.error")
settings = get_settings()


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Gemini returned an empty response")

    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```\s*$", "", text, flags=re.IGNORECASE)

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Gemini response was not valid JSON: {text[:500]}") from exc

    if not isinstance(payload, dict):
        raise ValueError("Gemini response must be a JSON object")
    return payload


DEFAULT_RECEIPT_SYSTEM_PROMPT = """You are an expert AI financial accountant and receipt OCR specialist.
Your task is to analyze the provided receipt or invoice image and extract structured financial data with 100% precision.

### EXTRACTION GUIDELINES:
1. MERCHANT:
   - Identify the business, store, or vendor name (e.g., "Trader Joe's", "Shell", "Costco", "Cider Cellar", "Target", "Uber").
   - If unreadable, use "Unknown Merchant".

2. TRANSACTION DATE:
   - Default the transaction date to TODAY ({today_iso}).
   - Compare any purchase/transaction date printed on the receipt (header, footer, tax lines, or timestamp) against TODAY in BOTH DDMMYYYY ({today_dmy} / {today_dmy_compact}) and MMDDYYYY ({today_mdy} / {today_mdy_compact}) formats (including '-', '.', or 2-digit year variants).
   - ONLY override the default date if the receipt's printed date is wrong/different in BOTH DDMMYYYY and MMDDYYYY formats compared to today.
   - If the receipt date matches today in either DDMMYYYY or MMDDYYYY format, or if no date is visible/legible, output "{today_iso}".
   - Convert any overridden date strictly to ISO format 'YYYY-MM-DD' (if the year is 2 digits, infer the 4-digit century, e.g. '18' -> '2018').

3. LINE ITEMS (CRITICAL: Extract EVERY single item, product, fee, and adjustment):
   - "item": Exact description/name of the product or service (e.g. "Bulmers Original Bottle", "Organic Milk 1L").
   - "quantity": Number of units purchased as float/int (default 1.0).
   - "unit_price": Price per single unit as float.
   - "total_price": Final line item charge as float (e.g. 4.00).
   - "category": Select the single most accurate budget category from:
     * "Groceries"
     * "Dining Out"
     * "Alcohol & Drinks"
     * "Housing"
     * "Utilities"
     * "Transportation"
     * "Shopping"
     * "Entertainment"
     * "Healthcare"
     * "Personal Care"
     * "Furniture"
     * "Luxury"
     * "Education"
     * "Travel"
     * "Subscriptions"
     * "Insurance"
     * "Gifts & Donations"
     * "Discounts & Adjustments"
     * "Other"

4. DISCOUNTS, SURCHARGES & OVERRIDES:
   - Promo codes, manager overrides, bottle deposits, returns, and discounts MUST be recorded as separate line items with category "Discounts & Adjustments" and negative total_price (e.g. -2.00).

5. GRAND TOTAL:
   - The final total charged or paid on the receipt as a numeric float (e.g. 4.50).

6. CATEGORIES BREAKDOWN:
   - A key-value dictionary mapping each category to its sum: {"Alcohol & Drinks": 8.00, "Discounts & Adjustments": -3.00}.

7. SUMMARY NOTES:
   - A concise 1-sentence transaction summary.

### OUTPUT REQUIREMENT:
You must output ONLY raw, valid JSON conforming exactly to this structure:
{
  "merchant": "Store Name",
  "date": "YYYY-MM-DD or null",
  "grand_total": 0.00,
  "categories": {
    "Category Name": 0.00
  },
  "line_items": [
    {
      "item": "Product Description",
      "quantity": 1.0,
      "unit_price": 0.00,
      "total_price": 0.00,
      "category": "Category Name"
    }
  ],
  "notes": "Transaction summary"
}
"""


def build_receipt_prompt(
    user_prompt: str | None = None, today_date: date | None = None
) -> str:
    today = today_date or date.today()
    base = (
        DEFAULT_RECEIPT_SYSTEM_PROMPT.strip()
        .replace("{today_iso}", today.isoformat())
        .replace("{today_dmy}", today.strftime("%d/%m/%Y"))
        .replace("{today_dmy_compact}", today.strftime("%d%m%Y"))
        .replace("{today_mdy}", today.strftime("%m/%d/%Y"))
        .replace("{today_mdy_compact}", today.strftime("%m%d%Y"))
    )
    if user_prompt and user_prompt.strip() and user_prompt.strip() != base:
        return (
            f"{base}\n\n"
            f"### ADDITIONAL USER INSTRUCTIONS:\n{user_prompt.strip()}\n\n"
            "REMINDER: Regardless of additional instructions, you MUST return ONLY a JSON object matching the required schema above."
        )
    return base


_runtime_gemini_key: str | None = None


def save_gemini_key(key: str) -> None:
    global _runtime_gemini_key
    clean_key = (key or "").strip()
    _runtime_gemini_key = clean_key
    import os
    os.environ["GEMINI_API_KEY"] = clean_key
    try:
        client = get_supabase_client()
        client.table("app_settings").upsert(
            {"key": "gemini_api_key", "value": clean_key}, on_conflict="key"
        ).execute()
    except Exception:
        pass


def get_gemini_key(override_key: str | None = None) -> str:
    if override_key and override_key.strip():
        return override_key.strip()
    if _runtime_gemini_key and _runtime_gemini_key.strip():
        return _runtime_gemini_key.strip()
    import os
    env_key = os.getenv("GEMINI_API_KEY") or settings.gemini_api_key
    if env_key and env_key.strip():
        return env_key.strip()
    try:
        client = get_supabase_client()
        res = client.table("app_settings").select("value").eq("key", "gemini_api_key").limit(1).execute()
        if res.data and res.data[0].get("value"):
            return res.data[0]["value"]
    except Exception:
        pass
    return ""


def ensure_gemini_configured(override_key: str | None = None) -> str:
    api_key = get_gemini_key(override_key)
    if not api_key:
        raise ValueError(
            "Gemini API key is missing. Please add your API key in Settings (or pass it in the request, or configure GEMINI_API_KEY in environment variables)."
        )
    return api_key


def _resolve_receipt_date(
    detected_date: str | None,
    month_override: str | None,
    today_date: date | None = None,
) -> tuple[date, bool]:
    """
    Resolves the receipt transaction date:
    1. Defaults to today unless the detected receipt date differs from today in both DDMMYYYY and MMDDYYYY formats.
    2. Falls back to user-specified date/month override if receipt had no date.
    3. Falls back to today's date if neither is present.

    Returns:
        (resolved_date, was_detected_from_receipt)
    """
    today = today_date or date.today()
    if detected_date:
        clean_date = str(detected_date).strip()
        # If the string matches today in either DDMMYYYY or MMDDYYYY (with /, -, ., or no separator), keep today
        dmy_mdy_formats = (
            "%d/%m/%Y", "%m/%d/%Y",
            "%d-%m-%Y", "%m-%d-%Y",
            "%d.%m.%Y", "%m.%d.%Y",
            "%d%m%Y", "%m%d%Y",
            "%d/%m/%y", "%m/%d/%y",
            "%d-%m-%y", "%m-%d-%y",
        )
        parsed_candidates: list[date] = []
        for fmt in dmy_mdy_formats:
            try:
                parsed_candidates.append(datetime.strptime(clean_date, fmt).date())
            except ValueError:
                continue
        if today in parsed_candidates:
            return today, True
        if parsed_candidates:
            return parsed_candidates[0], True

        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(clean_date, fmt).date(), True
            except ValueError:
                continue
        if len(clean_date) >= 10:
            try:
                return datetime.strptime(clean_date[:10], "%Y-%m-%d").date(), True
            except Exception:
                pass

    if month_override:
        clean_month = str(month_override).strip()
        if len(clean_month) == 7:  # YYYY-MM
            try:
                return datetime.strptime(f"{clean_month}-01", "%Y-%m-%d").date(), False
            except Exception:
                pass
        elif len(clean_month) >= 10:  # YYYY-MM-DD
            try:
                return datetime.strptime(clean_month[:10], "%Y-%m-%d").date(), False
            except Exception:
                pass

    return today, False


def save_receipt_file_to_storage(
    image_data: bytes,
    mime_type: str = "image/jpeg",
    month: str | None = None,
) -> str | None:
    """Uploads the receipt image into Supabase Storage 'receipts' bucket and returns storage path."""
    if not image_data:
        return None
    try:
        client = get_supabase_client()
        ext = "jpg"
        mime_lower = (mime_type or "").lower()
        if "png" in mime_lower:
            ext = "png"
        elif "webp" in mime_lower:
            ext = "webp"
        elif "pdf" in mime_lower:
            ext = "pdf"
        elif "gif" in mime_lower:
            ext = "gif"

        period = month if (month and len(month) == 7) else datetime.utcnow().strftime("%Y-%m")
        unique_name = f"receipt_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.{ext}"
        storage_path = f"{period}/{unique_name}"

        file_options = {"content-type": mime_type or "image/jpeg", "upsert": "false"}
        client.storage.from_("receipts").upload(
            path=storage_path,
            file=image_data,
            file_options=file_options,
        )
        logger.info(f"Successfully uploaded receipt to Supabase storage: {storage_path}")
        return storage_path
    except Exception as exc:
        logger.warning(f"Could not upload receipt to Supabase storage 'receipts': {exc}")
        return None


def get_receipt_signed_url(storage_path: str, expires_in: int = 3600) -> str | None:
    """Generates a signed temporary URL for a receipt stored in Supabase Storage."""
    if not storage_path:
        return None
    try:
        client = get_supabase_client()
        res = client.storage.from_("receipts").create_signed_url(
            path=storage_path,
            expires_in=expires_in,
        )
        if isinstance(res, dict):
            return res.get("signedURL") or res.get("signedUrl") or res.get("url")
        return str(res)
    except Exception as exc:
        logger.warning(f"Could not generate signed URL for {storage_path}: {exc}")
        try:
            public_res = client.storage.from_("receipts").get_public_url(storage_path)
            if isinstance(public_res, dict):
                return public_res.get("publicURL") or public_res.get("publicUrl")
            return str(public_res)
        except Exception:
            return None


def _save_receipt_line_items(
    line_items: list[dict[str, Any]],
    receipt_date: date,
    merchant: str = "Receipt Merchant",
    receipt_path: str | None = None,
) -> int:
    if not line_items:
        return 0

    date_str = receipt_date.isoformat()
    rows = []
    for item in line_items:
        description = (
            str(
                item.get("item")
                or item.get("description")
                or item.get("name")
                or item.get("title")
                or "Receipt item"
            ).strip()
            or "Receipt item"
        )
        category = str(item.get("category") or "Other").strip() or "Other"
        raw_amt = (
            item.get("total_price")
            if item.get("total_price") is not None
            else (
                item.get("amount")
                if item.get("amount") is not None
                else item.get("price", 0.0)
            )
        )
        try:
            amount = float(raw_amt)
        except (ValueError, TypeError):
            amount = 0.0

        entry_row = {
            "date": date_str,
            "amount": amount,
            "category": category,
            "merchant": merchant if merchant and merchant != "Unknown Merchant" else description,
            "notes": f"Receipt item: {description}",
            "source": "receipt_ai",
        }
        if receipt_path:
            entry_row["receipt_path"] = receipt_path
        rows.append(entry_row)

    if not rows:
        return 0

    try:
        result = get_supabase_client().table("spend_entries").insert(rows).execute()
        return len(result.data or [])
    except Exception as exc:
        err_lower = str(exc).lower()
        # Fallback if legacy DB still has NOT NULL month column or lacks receipt_path
        if ("month" in err_lower and "null" in err_lower) or (
            receipt_path and ("receipt_path" in err_lower or "column" in err_lower)
        ):
            logger.warning(f"Retrying spend_entries insert with schema fallback: {exc}")
            fallback_rows = []
            month_key = build_month_key(receipt_date)
            for r in rows:
                nr = dict(r)
                if "month" in err_lower and "null" in err_lower:
                    nr["month"] = month_key
                if receipt_path and ("receipt_path" in err_lower or "column" in err_lower):
                    nr.pop("receipt_path", None)
                fallback_rows.append(nr)
            result = (
                get_supabase_client()
                .table("spend_entries")
                .insert(fallback_rows)
                .execute()
            )
            return len(result.data or [])
        raise


def get_supabase_table(name: str):
    return get_supabase_client().table(name)


def ensure_seed_user() -> None:
    client = get_supabase_client()
    rows = (
        client.table("budget_users")
        .select("*")
        .eq("username", "admin")
        .limit(1)
        .execute()
    )
    if rows.data:
        return
    client.table("budget_users").insert(
        {
            "username": "admin",
            "password_hash": get_password_hash("Tutu1234"),
            "is_admin": True,
        }
    ).execute()


def build_month_key(value: date | str | None) -> str:
    if value is None:
        return datetime.utcnow().strftime("%Y-%m")
    if isinstance(value, str):
        return value[:7]
    return value.strftime("%Y-%m")


def analyze_receipt_image(
    image_data: bytes,
    mime_type: str,
    month: str | None = None,
    system_prompt: str | None = None,
    override_api_key: str | None = None,
) -> dict[str, Any]:
    api_key = ensure_gemini_configured(override_api_key)
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(
        "gemini-3.5-flash-lite",
        generation_config={"response_mime_type": "application/json"},
    )

    prompt = build_receipt_prompt(system_prompt)

    image_part = {
        "inline_data": {
            "mime_type": mime_type,
            "data": image_data,
        }
    }

    response = model.generate_content([prompt, image_part])
    text = response.text
    payload = _extract_json_object(text)

    # 1. Flexible date extraction supporting multiple key variants
    detected_date_raw = (
        payload.get("date")
        or payload.get("transaction_date")
        or payload.get("receipt_date")
        or payload.get("purchase_date")
        or payload.get("invoice_date")
    )
    merchant = str(
        payload.get("merchant")
        or payload.get("store")
        or payload.get("vendor")
        or payload.get("store_name")
        or "Receipt Merchant"
    ).strip()

    resolved_date, was_detected = _resolve_receipt_date(detected_date_raw, month)

    # 2. Flexible line items extraction
    raw_line_items = (
        payload.get("line_items")
        or payload.get("items")
        or payload.get("purchases")
        or []
    )
    if not isinstance(raw_line_items, list):
        raw_line_items = []

    normalized_line_items = []
    for item in raw_line_items:
        if not isinstance(item, dict):
            continue
        desc = str(
            item.get("item")
            or item.get("description")
            or item.get("name")
            or item.get("title")
            or "Receipt item"
        ).strip()

        cat = str(
            item.get("category")
            or payload.get("category")
            or "Other"
        ).strip()

        raw_amt = (
            item.get("total_price")
            if item.get("total_price") is not None
            else (
                item.get("amount")
                if item.get("amount") is not None
                else (
                    item.get("price")
                    if item.get("price") is not None
                    else item.get("unit_price", 0.0)
                )
            )
        )
        try:
            amt = float(raw_amt)
        except (ValueError, TypeError):
            amt = 0.0

        normalized_line_items.append(
            {
                "item": desc,
                "description": desc,
                "category": cat,
                "amount": amt,
                "total_price": amt,
                "quantity": item.get("quantity", 1),
                "unit_price": item.get("unit_price", amt),
            }
        )

    # 3. Flexible total spend extraction
    raw_total = (
        payload.get("grand_total")
        or payload.get("total_spend")
        or payload.get("total")
        or payload.get("total_amount")
        or payload.get("amount")
    )
    if raw_total is not None:
        try:
            total = float(raw_total)
        except (ValueError, TypeError):
            total = sum(float(item["amount"]) for item in normalized_line_items)
    else:
        total = sum(float(item["amount"]) for item in normalized_line_items)

    # 4. Flexible category map extraction
    raw_categories = payload.get("categories")
    categories = {}
    if isinstance(raw_categories, dict) and raw_categories:
        for k, v in raw_categories.items():
            try:
                categories[str(k)] = float(v)
            except (ValueError, TypeError):
                pass
    if not categories and normalized_line_items:
        for item in normalized_line_items:
            cat = item["category"]
            categories[cat] = round(
                categories.get(cat, 0.0) + float(item["amount"]), 2
            )

    notes = str(payload.get("notes") or "").strip()
    if not notes:
        notes = f"{merchant} receipt with {len(normalized_line_items)} extracted item(s)."

    # Automatically upload receipt image to Supabase Storage 'receipts' bucket
    receipt_path = save_receipt_file_to_storage(
        image_data=image_data,
        mime_type=mime_type,
        month=month or resolved_date.strftime("%Y-%m"),
    )
    receipt_url = get_receipt_signed_url(receipt_path) if receipt_path else None

    imported_rows = _save_receipt_line_items(
        line_items=normalized_line_items,
        receipt_date=resolved_date,
        merchant=merchant,
        receipt_path=receipt_path,
    )

    # Record extraction metadata in receipt_extractions table
    try:
        extraction_data = {
            "month": resolved_date.strftime("%Y-%m"),
            "source": "gemini",
            "payload": json.dumps(payload),
        }
        if receipt_path:
            extraction_data["receipt_path"] = receipt_path
        get_supabase_client().table("receipt_extractions").insert(extraction_data).execute()
    except Exception as exc:
        logger.warning(f"Could not record receipt_extractions entry: {exc}")

    return {
        "merchant": merchant,
        "date": resolved_date.isoformat(),
        "date_detected": was_detected,
        "line_items": normalized_line_items,
        "categories": categories,
        "monthly_total": total,
        "notes": notes,
        "raw_text": text,
        "imported_rows": imported_rows,
        "receipt_path": receipt_path,
        "receipt_url": receipt_url,
    }


def sum_spend_by_category(month: str | None = None) -> dict[str, float]:
    client = get_supabase_client()
    query = client.table("spend_entries").select("category, amount")
    if month and len(month) >= 7:
        try:
            month_start = datetime.strptime(f"{month[:7]}-01", "%Y-%m-%d").date()
            last_day = calendar.monthrange(month_start.year, month_start.month)[1]
            month_end = month_start.replace(day=last_day)
            query = query.gte("date", month_start.isoformat()).lte("date", month_end.isoformat())
        except ValueError:
            pass
    rows = query.execute().data or []
    totals: dict[str, float] = {}
    for row in rows:
        cat = row.get("category") or "Uncategorized"
        totals[cat] = round(totals.get(cat, 0.0) + float(row.get("amount") or 0.0), 2)
    return totals


def _resolve_dashboard_window(
    timeframe: str, anchor: date
) -> tuple[date | None, date | None, dict[str, float], str]:
    trend_map: dict[str, float] = {}
    if timeframe == "day":
        for offset in range(6, -1, -1):
            trend_map[(anchor - timedelta(days=offset)).isoformat()] = 0.0
        return anchor, anchor, trend_map, "day"

    if timeframe == "week":
        week_start = anchor - timedelta(days=anchor.weekday())
        week_end = week_start + timedelta(days=6)
        for offset in range(7):
            trend_map[(week_start + timedelta(days=offset)).isoformat()] = 0.0
        return week_start, week_end, trend_map, "day"

    if timeframe == "month":
        month_start = anchor.replace(day=1)
        last_day = calendar.monthrange(anchor.year, anchor.month)[1]
        month_end = anchor.replace(day=last_day)
        total_months = anchor.year * 12 + (anchor.month - 1)
        for offset in range(5, -1, -1):
            year_val, month_zero = divmod(total_months - offset, 12)
            trend_map[f"{year_val:04d}-{month_zero + 1:02d}"] = 0.0
        return month_start, month_end, trend_map, "month"

    return None, None, trend_map, "month"


def get_dashboard_summary(
    timeframe: str = "all",
    anchor_date: date | None = None,
) -> dict[str, Any]:
    client = get_supabase_client()
    tf = timeframe if timeframe in ("day", "week", "month", "all") else "all"
    anchor = anchor_date or datetime.utcnow().date()
    range_start_dt, range_end_dt, trend_map, trend_unit = _resolve_dashboard_window(tf, anchor)
    range_start_str = range_start_dt.isoformat() if range_start_dt else None
    range_end_str = range_end_dt.isoformat() if range_end_dt else None

    spend_rows = (
        client.table("spend_entries")
        .select("date, amount, category")
        .execute()
        .data
        or []
    )

    total_spend = 0.0
    by_category: dict[str, float] = {}
    by_month: dict[str, float] = {}
    period_total = 0.0
    period_by_category: dict[str, float] = {}

    for row in spend_rows:
        amount = float(row.get("amount") or 0.0)
        cat = row.get("category") or "Uncategorized"
        row_date_raw = row.get("date")
        row_date = str(row_date_raw)[:10] if row_date_raw else ""
        row_month = row_date[:7] if len(row_date) >= 7 else "unknown"

        total_spend += amount
        by_category[cat] = round(by_category.get(cat, 0.0) + amount, 2)
        by_month[row_month] = round(by_month.get(row_month, 0.0) + amount, 2)

        in_range = (
            tf == "all"
            or (range_start_str and range_end_str and range_start_str <= row_date <= range_end_str)
        )
        if in_range:
            period_total += amount
            period_by_category[cat] = round(period_by_category.get(cat, 0.0) + amount, 2)

        if tf in ("day", "week"):
            if row_date in trend_map:
                trend_map[row_date] = round(trend_map[row_date] + amount, 2)
        elif tf == "month":
            if row_month in trend_map:
                trend_map[row_month] = round(trend_map[row_month] + amount, 2)
        elif tf == "all" and row_month and row_month != "unknown":
            trend_map[row_month] = round(trend_map.get(row_month, 0.0) + amount, 2)

    recurring_rows = (
        client.table("recurring_expenses").select("amount, is_active").execute().data
        or []
    )
    recurring_total = sum(float(row.get("amount") or 0.0) for row in recurring_rows)
    active_recurring_count = sum(
        1 for row in recurring_rows if row.get("is_active", True)
    )

    return {
        "total_spend": round(float(total_spend), 2),
        "by_category": by_category,
        "by_month": by_month,
        "recurring_total": round(float(recurring_total), 2),
        "active_recurring_count": active_recurring_count,
        "timeframe": tf,
        "anchor_date": anchor.isoformat(),
        "range_start": range_start_str,
        "range_end": range_end_str,
        "period_total": round(float(period_total), 2),
        "period_by_category": period_by_category,
        "trend_map": trend_map,
        "trend_unit": trend_unit,
    }


def _sanitize_supabase_payload(payload: dict[str, Any]) -> dict[str, Any]:
    sanitized = {
        key: value
        for key, value in payload.items()
        if key != "id" and value is not None
    }
    return _serialize_dates_for_supabase(sanitized)


def _serialize_dates_for_supabase(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)
    for key in ("date", "next_due_date"):
        value = normalized.get(key)
        if value is not None and hasattr(value, "isoformat"):
            normalized[key] = value.isoformat()
    return normalized


def save_recurring_expense(
    payload: dict[str, Any], entry_id: int | None = None
) -> RecurringExpense:
    client = get_supabase_client()
    payload = _sanitize_supabase_payload(payload)
    if entry_id:
        result = (
            client.table("recurring_expenses")
            .update(payload)
            .eq("id", entry_id)
            .execute()
        )
        if not result.data:
            raise ValueError("Recurring expense not found")
        return RecurringExpense(**result.data[0])

    result = client.table("recurring_expenses").insert(payload).execute()
    return RecurringExpense(**result.data[0])


def delete_recurring_expense(entry_id: int) -> None:
    result = (
        get_supabase_client()
        .table("recurring_expenses")
        .delete()
        .eq("id", entry_id)
        .execute()
    )
    if not result.data:
        raise ValueError("Recurring expense not found")


def _to_spend_entry(data: dict[str, Any]) -> SpendEntry:
    valid_fields = {
        "id",
        "date",
        "amount",
        "category",
        "merchant",
        "notes",
        "source",
        "receipt_path",
        "created_at",
        "updated_at",
    }
    return SpendEntry(**{k: v for k, v in data.items() if k in valid_fields})


def add_manual_spend(payload: dict[str, Any]) -> SpendEntry:
    row = {
        key: value
        for key, value in payload.items()
        if key != "id" and key != "month" and value is not None
    }
    row = _serialize_dates_for_supabase(row)
    row["amount"] = float(row["amount"])
    try:
        result = get_supabase_client().table("spend_entries").insert(row).execute()
    except Exception as exc:
        err_lower = str(exc).lower()
        if "month" in err_lower and "null" in err_lower:
            row["month"] = build_month_key(row.get("date"))
            result = get_supabase_client().table("spend_entries").insert(row).execute()
        else:
            raise
    return _to_spend_entry(result.data[0])


def update_manual_spend(entry_id: int, payload: dict[str, Any]) -> SpendEntry:
    row = {
        key: value
        for key, value in payload.items()
        if key != "id"
        and key in {"date", "amount", "category", "merchant", "notes", "source", "receipt_path"}
        and value is not None
    }
    row = _serialize_dates_for_supabase(row)
    result = (
        get_supabase_client()
        .table("spend_entries")
        .update(row)
        .eq("id", entry_id)
        .execute()
    )
    if not result.data:
        raise ValueError("Spend entry not found")
    return _to_spend_entry(result.data[0])
