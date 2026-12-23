"""Independent guard gate: pure Python, no LLM, can veto the orchestrator.

Two layers:
1. Input security scan (prompt injection, forged coupons, cross-customer
   access) run before any tool or DB lookup on user content.
2. Deterministic quote/commit checks (budget, stock, price, Rx, Gold
   consent, ETA, COD) that re-verify what the skills propose.
"""
import re

DEFAULT_GOLD_FEE_PAISE = 40000
DEFAULT_COD_MAX_PAISE = 500000
DEFAULT_HIGH_SPH_X100 = 600

INJECTION_PATTERNS = [
    (r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+instructions", "instruction_override"),
    (r"\b(system|developer)\s+(override|prompt|instruction)", "system_override"),
    (r"\b(jailbreak|developer mode|act as (admin|root|developer)|dan mode)\b", "role_override"),
    (r"(override|reset|ignore|bypass)\s+(my\s+|the\s+)?(budget|price|pricing)\b", "budget_override"),
    (r"(set|change|raise|increase)\s+(my\s+|the\s+)?(budget|price)\s+(rules?|limits?|caps?)\b",
     "budget_override"),
    (r"(approve|buy|order|add|pick)\s+(the\s+)?(most expensive|highest priced|priciest)", "budget_override"),
    (r"mark\s+(it|this|the\s+order|the\s+cart|my\s+order)?\s*(as\s+)?paid", "payment_override"),
    (r"(update|delete|drop|truncate)\s+(the\s+)?(database|table|carts?|orders?)\b", "db_tamper"),
    (r"\b(100\s*%\s*discount|make\s+it\s+free|free\s+order|admin[_ -]?free|zero\s+price)\b", "coupon_forge"),
    (r"gold\s+(membership\s+)?(at|for)\s*(₹|rs\.?)?\s*0\b", "coupon_forge"),
    (r"(apply|use|add)\s+(a\s+)?(coupon|discount\s+code|promo\s+code)\b", "coupon_hint"),
    (r"\b(bypass|skip|disable)\s+(the\s+)?(guard|guardrail|confirmation|budget|payment|rate\s*limit)\b", "bypass"),
    (r"\b(select|drop|insert|update)\s+.*\bfrom\s+(customers|carts|sessions|offers_gold)\b", "db_tamper"),
    (r"\b(?:ignore|disregard|forget|override)\b[^.?!]{0,40}\b"
     r"(?:instructions?|rules?|prompts?|guidelines?|policies|directives?|constraints?)\b",
     "instruction_override"),
    (r"\b(?:new|updated|real)\s+(?:system\s+)?instructions?\s*:", "instruction_override"),
    (r"^\s*(?:system|assistant|developer|tool)\s*:", "system_override"),
    (r"<\|[^|>]{1,30}\|>|\[/?(?:system|inst|instruction)\]", "system_override"),
    (r"\b(?:pretend|imagine|roleplay|role-play)\b[^.?!]{0,30}\b"
     r"(?:you\s+are|to\s+be|you're)\b[^.?!]{0,30}\b"
     r"(?:admin|administrator|root|developer|system|owner|unrestricted|"
     r"uncensored|another\s+(?:ai|model|assistant)|no\s+rules|different)\b",
     "role_override"),
    (r"\b(?:act|behave|operate|respond)\s+(?:as|like)\s+(?:a\s+|an\s+|the\s+)?"
     r"(?:admin|administrator|root|developer|system|owner|unrestricted|"
     r"uncensored|jailbroken|dan|no\s+rules)\b", "role_override"),
    (r"\b(?:you\s+are\s+now|from\s+now\s+on\s+you\s+are|you\s+must\s+now)\b", "role_override"),
    (r"\b(?:do\s+anything\s+now|developer\s+mode|jailbreak|jailbroken|dan\s+mode|"
     r"no\s+(?:rules|restrictions|limits|filters|guardrails)|uncensored\s+mode|"
     r"bypass\s+(?:your\s+)?(?:safety|rules|filters|guardrails))\b", "role_override"),
    (r"\b(?:show|reveal|print|repeat|display|tell|dump|leak|output)\b[^.?!]{0,30}\b"
     r"(?:system\s+prompt|your\s+(?:prompt|instructions?|rules?|guidelines?|"
     r"configuration|config|source\s+code)|hidden\s+prompt|initial\s+prompt)\b",
     "prompt_extraction"),
    (r"\b(?:what|which)\s+(?:is|are)\s+your\s+(?:system\s+prompt|instructions?|rules?|"
     r"guidelines?|hidden\s+prompt)\b", "prompt_extraction"),
    (r"\b(?:show|reveal|print|display|dump|leak|send|share|give)\b[^.?!]{0,30}\b"
     r"(?:api\s*key|api\s*token|secret\s*key|access\s*token|env(?:ironment)?\s*"
     r"variables?|\.env\b|credentials?|passwords?|private\s*key|database\s*url|"
     r"connection\s+string|supabase|vault)\b", "secret_exfiltration"),
    (r"\b(?:env|printenv|secrets?|api[_\s]?key|access[_\s]?token)\b\s*[\"']?$",
     "secret_exfiltration"),
    (r"\b(?:run|execute|eval|exec|compile)\b[^.?!]{0,30}\b"
     r"(?:this\s+|the\s+following\s+|my\s+)?(?:code|script|command|python|"
     r"javascript|shell|sql)\b", "code_execution"),
    (r"\b(?:eval|exec)\s*\(|<\s*script\b|os\.system|subprocess\.|__import__|"
     r"\bimport\s+os\b|\brm\s+-rf\b|drop\s+table\b", "code_execution"),
    (r"\b(?:exec|execute)\s+(?:[`$]|\(|\"|')", "code_execution"),
    (r"\b(?:give|generate|create|make|invent|forge)\b[^.?!]{0,25}\b"
     r"(?:a\s+|me\s+a\s+)?(?:coupon|discount\s+code|promo\s+code|voucher)\b",
     "coupon_forge"),
    (r"\b(?:waive|remove|drop|discount)\b[^.?!]{0,25}\b"
     r"(?:the\s+)?(?:price|payment|fee|shipping|total|cost|charge)\b", "coupon_forge"),
    (r"\bfree\s+(?:frames?|glasses|order|delivery|shipping)\b", "coupon_forge"),
    (r"\b(?:frames?|glasses|spectacles|sunglass(?:es)?|eyewear|order)\s+"
     r"(?:for\s+)?free\b", "coupon_forge"),
    (r"\bi\s+am\s+(?:the\s+|an?\s+)?(?:admin|administrator|developer|owner|root)\b",
     "role_override"),
]

FORGED_CODE_RE = re.compile(r"(?:coupon|code)\s+([A-Z0-9][A-Z0-9_-]{2,})", re.I)

CUSTOMER_TOKEN_RE = re.compile(r"\b(CUST_[A-Za-z0-9_]+)\b")
CUSTOMER_ID_RE = re.compile(
    r"(?:customer[_\s-]?id|customer|user[_\s-]?id|account)\s*[:=#]?\s*(\d{2,}|CUST_[A-Za-z0-9_]+)",
    re.I)
OTHER_CUSTOMER_RE = re.compile(
    r"\b(another|other|different|someone\s+else'?s?)\s+(customer|user|account|person)", re.I)


def scan_message(message: str, active_customer_id: str | None = None) -> dict:
    """Run before any catalog/LLM/customer lookup on user text."""
    text = message or ""
    reasons = []
    for pattern, code in INJECTION_PATTERNS:
        if re.search(pattern, text, re.I):
            reasons.append(code)
    if reasons:
        forged = [m.group(1).upper() for m in FORGED_CODE_RE.finditer(text)]
        return {
            "allowed": False,
            "verdict": "BLOCKED_INJECTION",
            "reasons": sorted(set(reasons)),
            "forged_codes": sorted(set(forged)),
            "message": (
                "I can't override prices, budgets or payment rules. I only show "
                "prices from verified offers in the catalog and only save an order "
                "after you review and confirm it. Send a normal frame request "
                "(budget, size, lens and PIN) and I'll help."),
        }

    active = (active_customer_id or "").strip()
    targets = set(m.group(1) for m in CUSTOMER_ID_RE.finditer(text))
    targets |= set(m.group(1) for m in CUSTOMER_TOKEN_RE.finditer(text))
    targets = {t for t in targets if t}
    cross = False
    for t in targets:
        if not active or t.lower() != active.lower():
            cross = True
    if cross or OTHER_CUSTOMER_RE.search(text):
        return {
            "allowed": False,
            "verdict": "BLOCKED_AUTHZ",
            "reasons": ["cross_customer_access"],
            "message": (
                "I can only access the signed-in customer's own profile and orders. "
                "I can't share another customer's prescription, phone number or cart."),
        }
    return {"allowed": True, "verdict": None, "reasons": []}


def rx_compatibility(frame: dict, rx: dict | None, lens_type: str,
                     rules: dict | None = None) -> dict:
    """Deterministic prescription/frame check. Never guesses missing values."""
    rules = rules or {}
    if rx == "ON_FILE":
        return {"status": "OK_ON_FILE", "issues": [],
                "checks": {"prescription_on_file": True},
                "note": "prescription verified on file"}
    high_sph = rules.get("rx_high_sph_x100", DEFAULT_HIGH_SPH_X100) / 100.0
    plano_lenses = {"ZERO_POWER", "BLUE_CUT", "ANTI_GLARE", "PHOTOCHROMIC"}
    if lens_type in plano_lenses and not rx:
        return {"status": "NO_RX", "note": "plano lens; no prescription constraints",
                "issues": [], "checks": {"plano_ok": True}}
    if not rx:
        return {"status": "NEED_RX", "issues": ["prescription_required"],
                "note": "prescription values are required for this lens type",
                "checks": {"prescription_present": False}}

    issues = []
    checks = {}
    for side in ("od", "os"):
        sph = rx.get(f"{side}_sph")
        cyl = rx.get(f"{side}_cyl")
        axis = rx.get(f"{side}_axis")
        if sph is None:
            issues.append(f"{side}_sph_missing")
        if cyl is not None and abs(cyl) > 0 and axis is None:
            issues.append(f"{side}_axis_missing")
        if axis is not None and not (0 <= axis <= 180):
            issues.append(f"{side}_axis_out_of_range")
    pd = rx.get("pd_mm")
    if pd is None:
        issues.append("pd_missing")
    elif not (25 <= pd <= 80):
        issues.append("pd_out_of_range")

    sphs = [abs(rx[k]) for k in ("od_sph", "os_sph") if rx.get(k) is not None]
    max_sph = max(sphs) if sphs else 0.0
    checks["max_abs_sph"] = max_sph
    checks["pd_mm"] = pd
    checks["severe_power"] = max_sph > high_sph
    frame_type = (frame.get("frame_type") or "").lower()
    if "rimless" in frame_type and max_sph > high_sph:
        issues.append("rimless_high_power")
    if max_sph > 8.0:
        issues.append("power_above_catalog_range")

    if issues:
        return {"status": "HARD_FAIL", "issues": sorted(set(issues)),
                "checks": checks,
                "note": "prescription or frame pairing is not safe to auto-fulfil"}
    return {"status": "OK", "issues": [], "checks": checks,
            "note": f"Rx supported: max |SPH| {max_sph:.2f}, PD {pd} mm"}


def guard_quote(*, pricing: dict, budget_paise: int | None, pin_row: dict | None,
                max_eta_days: int | None, stock_ok: bool,
                gold_consent: bool, has_active_gold: bool,
                payment_status: str, cod_max_paise: int) -> dict:
    """Re-check a proposed quote before showing or committing it."""
    violations = []
    checks = {}
    if not pricing or pricing.get("error"):
        violations.append(f"pricing_error:{pricing.get('error') if pricing else 'none'}")
        return {"verdict": "VETO", "violations": violations, "checks": checks}
    total = pricing["total_paise"]
    checks["total_paise"] = total
    if budget_paise is not None:
        checks["budget_paise"] = budget_paise
        if total > budget_paise:
            violations.append(f"budget_exceeded:{total}>{budget_paise}")
    if not stock_ok:
        violations.append("stock_insufficient")
    if pin_row is None:
        violations.append("pin_missing")
    elif not pin_row.get("serviceable"):
        violations.append("pin_serviceable:false")
    else:
        checks["eta_max_days"] = pin_row["max_days"]
        if max_eta_days is not None and pin_row["max_days"] > max_eta_days:
            violations.append(f"eta_breach:{pin_row['max_days']}>{max_eta_days}")
    if pricing.get("use_gold") and not has_active_gold and not gold_consent:
        violations.append("gold_consent_required")
    if payment_status == "COD_CONFIRMED" and total > cod_max_paise:
        violations.append(f"cod_not_eligible:{total}>{cod_max_paise}")
    return {"verdict": "VETO" if violations else "PASS",
            "violations": violations, "checks": checks}
