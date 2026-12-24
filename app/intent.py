"""Deterministic intent compiler: regex + lexicon, Hinglish aware.

Handles the ~75-90% of turns with zero LLM calls. The LLM (Azure
GPT-OSS-120B) is only consulted for genuinely ambiguous Hinglish/free-text
turns, with a strict timeout, circuit breaker and deterministic fallback.
"""
import re
from datetime import date, timedelta

PRODUCT_WORDS = re.compile(
    r"chashma|chashme|specs|spectacles?|eyeglasses?|glasses?|aankh|frame|"
    r"sunglass(es)?|lens(es)?|pair", re.I)

BUDGET_RE = re.compile(
    r"(?:under|below|less\s+than|upto|up\s+to|within|max(?:imum)?|"
    r"budget(?:\s+(?:of|is|to|ko))?|andar|ke\s+andar|se\s+kam)\s*(?:[:=]|of\s+)?\s*"
    r"(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(k)?\b", re.I)
BUDGET_RE2 = re.compile(
    r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(k)?\b", re.I)
PRICE_CAP_RE = re.compile(
    r"\bfor\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(?:now|only)?", re.I)

GENDER = {
    "men": "Men", "man": "Men", "male": "Men", "mard": "Men", "purush": "Men",
    "boys": "Boys", "women": "Women", "woman": "Women", "female": "Women",
    "aurat": "Women", "ladki": "Women", "ladies": "Women", "girls": "Girls",
}

SHAPE_PATTERNS = [
    ("cat[- ]?eye|cateye", "Cat Eye"),
    ("rectangl?e|rectangular|\brect\b", "Rectangle"),
    ("round|gol|circul?ar|circle", "Round"),
    ("square|chaukor", "Square"),
    ("aviator", "Aviator"),
    ("clubmaster", "Clubmaster"),
    ("geometric|hexagon(al)?|wrap", "Geometric"),
    ("oval", "Oval"),
]

COLOR_PATTERNS = [
    ("dark brown|light brown|brown demi|milky brown|brown|demi", "Brown"),
    ("matte black|black gold|black", "Black"),
    ("midnight blue|blue", "Blue"),
    ("transparent|crystal clear|crystal|clear", "Transparent"),
    ("dark gunmetal|gunmetal", "Gunmetal"),
    ("rose gold|golden", "Gold"),
    ("silver", "Silver"),
    ("dark grey|light grey|grey|gray", "Grey"),
    ("tortoise", "Tortoise"),
    ("red", "Red"), ("green", "Green"), ("pink", "Pink"),
    ("white", "White"), ("purple|violet", "Purple"), ("orange", "Orange"),
    ("yellow", "Yellow"), ("copper|rose", "Copper"),
]

MATERIAL_PATTERNS = [
    ("titanium", "Titanium"),
    ("acetate", "Acetate"),
    ("tr90", "TR90"),
    ("ultem", "Ultem"),
    ("stainless steel", "Stainless Steel"),
    ("polycarbonate", "Polycarbonate"),
    ("non[- ]?metal", "Non-Metal"),
    ("metal", "Metal"),
    ("wire", "Wire"),
]

LIGHTWEIGHT_RE = re.compile(
    r"\b(halka|halke|halki|light\s*weight|lightweight|light\s+frame|halka\s+frame)\b", re.I)

HINGLISH_RE = re.compile(
    r"\b(bhai|chahiye|chaiye|karna|karni|kuch|wala|wali|accha|sasta|sasti|"
    r"jaldi|dikhao|batao|milega|chalega|andar|ke\s+liye|halka|halke|"
    r"ya|nahi|sirf|lagta|pasand|kaunsa|kaunse)\b", re.I)

PINCODE_RE = re.compile(r"\b([1-9]\d{5})\b")
SKU_RE = re.compile(r"\b(SYN-P[a-f0-9]+)\b", re.I)

WEEKDAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1,
            "wednesday": 2, "wed": 2, "thursday": 3, "thu": 3, "thur": 3,
            "thurs": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5,
            "sunday": 6, "sun": 6}
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
          "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}

CONFIRM_RE = re.compile(
    r"\b(confirm(ed)?|yes|yep|yeah|approve(d)?|proceed|checkout|"
    r"place\s+(the\s+)?order|go\s+ahead|looks\s+good|add\s+(it|this|that|the\s+)?|"
    r"add\s+(first|second|third|1st|2nd|3rd|mine|primary|mom'?s)|"
    r"i'?ll\s+(take|go)|order\s+it|do\s+it)\b", re.I)
EDIT_RE = re.compile(
    r"\b(actually|instead|keep\s+(everything|the\s+rest|others?)\s+(else\s+)?(the\s+)?same|"
    r"make\s+it|change\s+(it|the\s+color|color)\s+to|update|switch\s+to|set\s+(?:the\s+)?\w+\s+to|"
    r"(?:no\s*,?\s*)?(?:change|update|edit|modify|switch|set|correct|fix)\s+"
    r"(?:the\s+|my\s+)?(?:delivery|deadline|pin(?:code)?|prescription|rx|power|"
    r"lens(?:es)?|budget|address|order|payment|frame|shape|colou?r|material|size)\b|"
    r"^no\s*,?\s*(?:change|make|set|switch|update|delivery|actually)\b)",
    re.I)

FACE_PATTERNS = [
    (r"oval(?:\s+shape)?\s+face|my\s+face\s+is\s+(?:an?\s+)?oval|oval[\s-]+faced", "Oval"),
    (r"round(?:\s+shape)?\s+face|my\s+face\s+is\s+(?:an?\s+)?round|round[\s-]+faced", "Round"),
    (r"square(?:\s+shape)?\s+face|my\s+face\s+is\s+(?:an?\s+)?square|square[\s-]+faced", "Square"),
    (r"heart[\s-]*(?:shaped\s+)?face|my\s+face\s+is\s+(?:a\s+)?heart", "Heart"),
    (r"diamond[\s-]*(?:shaped\s+)?face|my\s+face\s+is\s+(?:a\s+)?diamond", "Diamond"),
    (r"(?:oblong|long|rectangular)\s+face|my\s+face\s+is\s+(?:an?\s+)?(?:oblong|long)", "Oblong"),
]
COMPLEXION_PATTERNS = [
    (r"(?:fair|light|very\s+fair)\s+(?:skin|complexion|tone)|"
     r"(?:skin|complexion|tone)\s*(?:is|:)?\s*(?:fair|very\s+fair|light)\b|"
     r"my\s+(?:skin|complexion)\s+is\s+(?:fair|very\s+fair|light)\b", "Fair"),
    (r"(?:wheatish|olive|warm)\s+(?:skin|complexion|tone)|"
     r"(?:skin|complexion|tone)\s*(?:is|:)?\s*(?:wheatish|olive|warm)\b", "Wheatish"),
    (r"(?:dusky|dark|deep|brown)\s+(?:skin|complexion|tone)|"
     r"(?:skin|complexion|tone)\s*(?:is|:)?\s*(?:dusky|dark|deep|brown)\b", "Dusky"),
    (r"medium\s+(?:skin|complexion|tone)|"
     r"(?:skin|complexion|tone)\s*(?:is|:)?\s*medium\b", "Medium"),
]
UNSUPPORTED_LENS_PATTERNS = [
    (r"\bprism\b", "prism"),
    (r"\bortho[\s-]?k\b", "ortho-k"),
    (r"\bscleral\b", "scleral"),
    (r"\bkeratoconus\b", "keratoconus"),
    (r"\bwhite[\s-]?cut\b", "white-cut"),
    (r"\bcontact\s+lens(?:es)?\b", "contact lenses"),
    (r"\b(?:tinted|colou?red|mirror|gradient|rainbow|polarized|polarised)\s+"
     r"(?:lens|lenses|glass|glasses)\b", "tinted/mirror/coloured lenses"),
    (r"\b(?:lens|lenses)\b.{0,18}\b(?:tinted|colou?red|mirror|gradient|polarized|polarised)\b",
     "tinted/mirror/coloured lenses"),
]
OFFERS_RE = re.compile(
    r"\b(offers?|discounts?|promos?|coupons?|deals?|sale|schemes?|benefits?)\b", re.I)
OFFERS_CONTEXT_RE = re.compile(
    r"\b(any|active|running|current|available|what|which|show|tell|list|today|"
    r"have|are\s+there)\b|\?", re.I)
BUDGET_ANY_RE = re.compile(
    r"\bno\s+budget\b|\bany\s+budget\b|\bwhatever\s+budget\b|\bflexible\s+budget\b|"
    r"\bno\s+limit\b|\bno\s+price\s+limit\b|\bbudget\s+(?:is\s+)?(?:no\s+limit|not\s+an?\s+issue|"
    r"flexible|open)\b|\bkoi\s+bhi\s+budget\b", re.I)
DELIVERY_FLEX_RE = re.compile(
    r"\b(any\s*time|anytime|any\s+day|no\s+rush|not\s+urgent|flexible\s+(?:on\s+)?delivery|"
    r"delivery\s+(?:is\s+)?(?:flexible|anytime|any\s+time)|whenever|"
    r"no\s+particular\s+deadline|no\s+deadline|"
    r"standard\s+delivery|koi\s+bhi\s+din|doesn'?t\s+matter\s+when|"
    r"deliver\s+(?:it\s+)?whenever)\b", re.I)
_DEADLINE_NUM_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "couple": 2,
    "few": 3, "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5,
}
_FILTER_DIM_PATTERNS = (
    (r"\bcolou?rs?\b", "frame_color"),
    (r"\bshapes?\b", "frame_shape"),
    (r"\b(?:frame\s+|rim\s+)?types?\b|\brims?\b", "frame_type"),
    (r"\bmaterials?\b", "frame_material"),
    (r"\bsizes?\b", "frame_size"),
    (r"\b(?:style|theme|vibe|occasion)\b", "ontology"),
)
_REMOVAL_CUE_RE = re.compile(
    r"\b(remove|drop|delete|clear|forget|ignore|take\s+off|stop|no\s+more|"
    r"don'?t\s+want|do\s+not\s+want|no)\b", re.I)
_NEG_PREFIX_RE = re.compile(
    r"(?:^|\b)(?:not|no|without|except|anything\s+but|other\s+than|"
    r"rather\s+than|instead\s+of|avoid|skip|remove|drop|delete|clear|forget|"
    r"non[-\s]?)\s*(?:a\s+|an\s+|the\s+|any\s+|more\s+)*$", re.I)
GREETING_RE = re.compile(
    r"^\s*(hi|hello|hey|namaste|hola|good\s+(?:morning|evening|afternoon))[\s!.]*\s*$",
    re.I)

RX_VALUE_RE = {
    "sph": [
        re.compile(r"(?P<num>[+-]?\d+(?:\.\d+)?)\s*(?:dpt?|d)?\s*(?:sph|sphere)\b"
                   r"(?:\s*(?:in|for)?\s*(?:the\s+)?(?P<eye>left|right)\s*eye)?", re.I),
        re.compile(r"\b(?:sph|sphere)\b(?:\s*(?:in|for)?\s*(?:the\s+)?(?P<eye>left|right)"
                   r"(?:\s+eye)?)?\s*[:=]?\s*(?P<num>[+-]?\d+(?:\.\d+)?)", re.I),
    ],
    "cyl": [
        re.compile(r"(?P<num>[+-]?\d+(?:\.\d+)?)\s*(?:dpt?|d)?\s*(?:cyl|cylind[a-z]*)\b"
                   r"(?:\s*(?:in|for)?\s*(?:the\s+)?(?P<eye>left|right)\s*eye)?", re.I),
        re.compile(r"\b(?:cyl|cylind[a-z]*)\b(?:\s*(?:in|for)?\s*(?:the\s+)?(?P<eye>left|right)"
                   r"(?:\s+eye)?)?\s*[:=]?\s*(?P<num>[+-]?\d+(?:\.\d+)?)", re.I),
    ],
    "axis": [
        re.compile(r"\baxis\b(?:\s*(?:in|for)?\s*(?:the\s+)?(?P<eye>left|right)"
                   r"(?:\s+eye)?)?\s*[:=]?\s*(?P<num>\d{1,3})\b", re.I),
    ],
    "pd": [re.compile(r"\bpd\b\s*[:=]?\s*(?P<num>\d{2,3}(?:\.\d+)?)\b", re.I)],
}
EYE_RE = re.compile(r"\b(left|right)\b(?:\s+eye)?|\b(os|od)\b", re.I)


def _num_paise(txt, k=False):
    val = float(txt.replace(",", ""))
    if k:
        val *= 1000
    return int(round(val * 100))


def _eye_from(eye):
    if not eye:
        return None
    eye = eye.lower()
    return "od" if eye in ("right", "od") else "os"


EYE_MARKER_RE = re.compile(
    r"\b(?:right|left|od|os|re|le)\b(?:\s+eye)?|"
    r"(?<![A-Za-z])([RL])(?=\s*(?:eye\b|sph\b|sphere\b|cyl\b|cylinder\b|axis\b|[:=]|[+-]?\d))",
    re.I)


def _eye_from(eye):
    if not eye:
        return None
    eye = eye.lower()
    return "od" if eye in ("right", "od", "r", "re") else "os"


def _parse_rx(q):
    rx = {"od_sph": None, "od_cyl": None, "od_axis": None,
          "os_sph": None, "os_cyl": None, "os_axis": None, "pd_mm": None}
    notes = []
    found = False
    # "‑2.00 for right eye / ‑2.25 for left eye" (no SPH/CYL keyword) style
    for m in re.finditer(
            r"(?P<num>[+-]?\d{1,2}\.\d{1,2})\s*(?:dpt?|d|diopt(?:er|re)s?)?\s*"
            r"(?:for|in)?\s*(?:the\s+)?(?P<eye>left|right)(?:\s+eye)?", q, re.I):
        eye = _eye_from(m.group("eye"))
        if rx[f"{eye}_sph"] is None:
            rx[f"{eye}_sph"] = float(m.group("num"))
            found = True
    m_pair = re.search(
        r"\b(?:cyl|cylind[a-z]*)\s*[:=]?\s*(?P<a>[+-]?\d+(?:\.\d+)?)\s*"
        r"(?:and|&|,|/)\s*(?P<b>[+-]?\d+(?:\.\d+)?)", q, re.I)
    if m_pair:
        rx["od_cyl"] = float(m_pair.group("a"))
        rx["os_cyl"] = float(m_pair.group("b"))
        found = True
    eye_positions = []
    for m in EYE_MARKER_RE.finditer(q):
        tok = m.group(1) or m.group(0)
        eye = _eye_from(tok.split()[0])
        if eye:
            eye_positions.append((m.start(), eye))
    unique_eyes = {e for _, e in eye_positions}

    def eye_at(pos):
        before = [(p, e) for p, e in eye_positions if p < pos and pos - p < 140]
        if before:
            return before[-1][1]
        if len(unique_eyes) == 1:
            return next(iter(unique_eyes))
        return "os" if re.search(r"\bleft\b", q, re.I) else "od"

    for field in ("sph", "cyl", "axis", "pd"):
        seen_spans = []
        for pi, pat in enumerate(RX_VALUE_RE[field]):
            for m in pat.finditer(q):
                if not m.group("num"):
                    continue
                span = (m.start(), m.end())
                if any(not (span[1] <= a or span[0] >= b) for a, b in seen_spans):
                    continue
                # "num before keyword" must not grab the previous field's
                # value: "SPH -2.00 CYL -0.50" is SPH=-2.00, CYL=-0.50.
                if pi == 0 and field in ("sph", "cyl") and re.search(
                        r"(?:sph|sphere|cyl|cylinder|axis|pd)\s*[:=]?\s*$",
                        q[max(0, m.start() - 24):m.start()], re.I):
                    continue
                seen_spans.append(span)
                found = True
                num = float(m.group("num"))
                if field == "pd":
                    if rx["pd_mm"] is None:
                        rx["pd_mm"] = int(round(num))
                    continue
                if field == "axis":
                    num = int(round(num))
                eye = _eye_from(m.groupdict().get("eye"))
                if eye is None:
                    eye = eye_at(m.start())
                key = f"{eye}_{field}"
                if rx[key] is None:
                    rx[key] = num

    if re.search(r"\bno\s+axis\b|axis\s+(?:missing|not\s+(?:written|given))", q, re.I):
        found = True
        notes.append("axis_missing")
    if re.search(r"\bno\s+pd\b|pd\s+(?:missing|not\s+(?:written|given))", q, re.I):
        found = True
        notes.append("pd_missing")
    if re.search(r"\bonly\s+(?:my\s+)?(?:left|right)\s+eye\b", q, re.I):
        notes.append("single_eye_provided")
    if not found:
        return None, []
    return rx, notes


def _deadline_value(tok):
    tok = (tok or "").strip().lower()
    if tok.isdigit():
        return int(tok)
    return _DEADLINE_NUM_WORDS.get(tok)


def _deadline(q, today):
    days = None
    num = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|couple|few|ek|do|teen|char|paanch|a|an)"
    if re.search(r"\bday\s+after\s+tomorrow\b|\bparson\b", q, re.I):
        days = 2
    elif re.search(r"\btomorrow\b|\bkal\b", q, re.I):
        days = 1
    elif re.search(r"\btoday\b|\baaj\b", q, re.I):
        days = 0
    else:
        ind = re.search(
            rf"(?:\b(?:in|within|under|less\s+than|max(?:imum)?|latest|no\s+later\s+than|"
            rf"delivery\s+(?:in|to|by)|deliver(?:ed)?\s+(?:in|by)|to)\s+(?:next\s+)?"
            rf"{num}\s*(?:days?|din|dino?)\b)", q, re.I)
        if not ind:
            ind = re.search(rf"\b{num}\s*(?:days?|din|dino?)\s*(?:delivery|deliver(?:ed)?)\b",
                            q, re.I)
        if not ind:
            ind = re.search(rf"(?:\b(?:in|within)\s+(?:next\s+)?{num}\s*(?:weeks?|hafte|hafte))\b",
                            q, re.I)
            if ind:
                weeks = _deadline_value(ind.group(1))
                if weeks is not None:
                    days = min(weeks * 7, 60)
        m = re.search(r"\bby\s+([A-Za-z]+)\b", q, re.I)
        word = m.group(1).lower() if m else None
        if ind and not word and days is None:
            val = _deadline_value(ind.group(1))
            if val is not None:
                days = min(val, 60)
        if not word and days is None:
            aliases = [
                (r"monday|mnday|mon|somvar", "monday"),
                (r"tuesday|tuesdy|tusday|tues|mangalvar", "tuesday"),
                (r"wednesday|wensday|wednsday|wed|budhvar", "wednesday"),
                (r"thursday|thursdy|thrusday|thrusdy|thurs|thu|guruvar|brihaspativar",
                 "thursday"),
                (r"friday|fridy|fri|shukravar", "friday"),
                (r"saturday|satday|satrday|sat|shanivar", "saturday"),
                (r"sunday|sundy|sun|ravivar", "sunday"),
            ]
            for pat, w in aliases:
                if re.search(rf"\b(?:by\s+|on\s+)?(?:{pat})\b", q, re.I):
                    word = w
                    break
            if not word and re.search(r"\b(weekend|saturday\s+or\s+sunday)\b", q, re.I):
                word = "saturday"
        if word and word in WEEKDAYS:
            target = WEEKDAYS[word]
            days = (target - today.weekday()) % 7
            if days == 0:
                days = 7
        else:
            md = re.search(r"\bby\s+(\d{1,2})\s*(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\b", q, re.I)
            iso = re.search(r"\bby\s+(\d{4})-(\d{2})-(\d{2})\b", q, re.I)
            if iso:
                target = date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
                days = max(0, (target - today).days)
            elif md:
                mon = MONTHS.get(md.group(2)[:3].lower())
                if mon:
                    year = today.year
                    target = date(year, mon, int(md.group(1)))
                    if target < today:
                        target = date(year + 1, mon, int(md.group(1)))
                    days = (target - today).days
    if days is None:
        return None, None, None
    deadline = today + timedelta(days=days)
    return deadline.isoformat(), days, deadline.strftime("%a, %d %b")


def _negated_at(q, start):
    prefix = q[max(0, start - 32):start]
    return bool(_NEG_PREFIX_RE.search(prefix))


_BRAND_NAME_RE = re.compile(
    r"\b(?:ray[\s-]?ban|oakley|fastrack|lenskart|vincent\s+chase|"
    r"john\s+jacobs|gucci|prada|armani|versace|dior|chanel|police|"
    r"tommy\s+hilfiger|calvin\s+klein|maui\s+jim|carrera|persol)\b", re.I)


def _fuzzy_slot_terms(q, field, threshold=0.84):
    """Stem/similarity match against the real catalogue vocabulary."""
    try:
        import app.style_graph as sg
        vocab = sg.load_vocab()
        text = _BRAND_NAME_RE.sub(" ", q or "")
        terms = sg.fuzzy_extract_terms(text, vocab[field], threshold=threshold)
        return terms
    except Exception:
        return []


def _extract_shapes(q):
    shapes, negated = [], []
    consumed = []
    face_shape_phrases = [
        (m.start(), m.end())
        for m in re.finditer(
            r"\b(?:oval|round|square|heart|diamond|oblong|triangular?"
            r"|rectangle|rectangular)(?:[-\s]shaped)?\s+face\b", q, re.I)]
    for pat, canon in SHAPE_PATTERNS:
        for m in re.finditer(rf"(?:\b|^)(?:{pat})(?:\b|$)", q, re.I):
            if any(a <= m.start() < b for a, b in consumed):
                continue
            if any(a <= m.start() < b for a, b in face_shape_phrases):
                continue
            target = negated if _negated_at(q, m.start()) else shapes
            if canon not in target:
                target.append(canon)
            consumed.append((m.start(), m.end()))
    for hit in _fuzzy_slot_terms(q, "shapes"):
        display = hit.replace("-", " ").title()
        if display in shapes or display in negated:
            continue
        stem = hit.split("-")[0][:4]
        pos = q.find(stem)
        if pos >= 0 and any(a <= pos <= b for a, b in face_shape_phrases):
            continue
        target = negated if pos >= 0 and _negated_at(q, pos) else shapes
        if display not in target:
            target.append(display)
    return shapes, negated


def _extract_colors(q):
    # "blue light / blue-cut" describes a lens, never a frame colour.
    q = re.sub(
        r"blue[\s-]*(?:light|cut|block|filter|control|anti[\s-]?glare|reflect)[a-z]*",
        " ", q, flags=re.I)
    q = re.sub(r"\bpin(?:\s*code)?\b\s*(?:to|:|is)?\s*\d{0,6}\b", " ", q,
               flags=re.I)
    # "Gold" membership talk is never a frame colour.
    q = re.sub(
        r"\b(?:is\s+)?gold(?:\s+membership)?\s+worth(?:\s+it)?\b"
        r"|\bworth\s+it\b[^.!?]{0,40}\bgold(?:\s+membership)?\b"
        r"|\b(?:add|with|without|get|take|skip|no)\s+gold(?:\s+membership)?\b"
        r"|\bgold\s+membership\b",
        " ", q, flags=re.I)
    colors, negated = [], []
    consumed = []
    for pat, canon in COLOR_PATTERNS:
        for m in re.finditer(rf"(?:\b|^)(?:{pat})(?:\b|$)", q, re.I):
            if any(a <= m.start() < b for a, b in consumed):
                continue
            target = negated if _negated_at(q, m.start()) else colors
            if canon not in target:
                target.append(canon)
            consumed.append((m.start(), m.end()))
    for hit in _fuzzy_slot_terms(q, "colors"):
        display = hit.title()
        if display in colors or display in negated:
            continue
        pos = q.lower().find(hit.lower()[:4])
        target = negated if pos >= 0 and _negated_at(q, pos) else colors
        if display not in target:
            target.append(display)
    return colors, negated


def _extract_filter_removals(q):
    keys = []
    if not _REMOVAL_CUE_RE.search(q):
        return keys
    for pat, key in _FILTER_DIM_PATTERNS:
        if re.search(pat, q, re.I) and key not in keys:
            keys.append(key)
    return keys


_DNA_NUDGE_PATTERNS = (
    ("weight", -1,
     r"\blighter\s+(?:weight|frame|frames|rims?)\b|\blight[\s-]?weight\b|\bless\s+heavy\b", None),
    ("rim", -1,
     r"\b(?:thinner|slimmer)(?:\s+(?:rims?|frames?|borders?|edges?))?\b|"
     r"\bthin\s+(?:rims?|frames?|borders?)\b|\bslim\s+(?:rims?|frames?)\b", None),
    ("rim", 1,
     r"\b(?:thicker|chunkier)(?:\s+(?:rims?|frames?|borders?))?\b|"
     r"\bthick\s+(?:rims?|frames?)\b|\bchunky\s+(?:rims?|frames?)\b", None),
    ("roundness", 1,
     r"\b(?:rounder|more\s+rounded|more\s+round|rounder\s+(?:shape|frames?|edges?)|"
     r"more\s+circular)\b", None),
    ("roundness", -1,
     r"\b(?:squarer|more\s+square|more\s+rectangular|boxier|more\s+boxy|"
     r"more\s+angular|squarer\s+(?:shape|frames?))\b", None),
    ("transparency", 1,
     r"\b(?:more\s+transparent|more\s+translucent|clearer|more\s+see[\s-]?through|"
     r"less\s+opaque)\b", None),
    ("lightness", -1,
     r"\b(?:darker|more\s+dark|deeper\s+(?:colou?r|tone))\b", None),
    ("lightness", 1,
     r"\b(?:lighter|more\s+light|paler)\b", None),
    ("size", -1,
     r"\b(?:smaller|more\s+compact|less\s+wide|narrower|slimmer\s+fit)\b", None),
    ("size", 1,
     r"\b(?:wider|bigger|larger|broader|more\s+roomy)\b", None),
    ("pastel", 1,
     r"\b(?:more\s+pastel|pastel(?:er)?|softer\s+(?:colou?r|tone))\b", None),
    ("finish", 0, r"\b(?:more\s+matte|matte\s+finish|matter\s+finish)\b", "matte"),
    ("finish", 0, r"\b(?:glossier|more\s+glossy|glossy\s+finish)\b", "glossy"),
)


def _parse_dna_nudges(q: str):
    """Extract relative FrameDNA nudges and strip them before filter parsing."""
    found = []
    for trait, direction, pat, value in _DNA_NUDGE_PATTERNS:
        for m in re.finditer(pat, q, re.I):
            start, end = m.start(), m.end()
            prefix = q[max(0, start - 28):start]
            strength = 1.0
            mod = re.search(
                r"(?:slightly|a\s+bit|a\s+little|a\s+tad|little\s+bit|bit)\s*$",
                prefix, re.I)
            if mod:
                strength = 0.5
                start -= len(prefix) - mod.start()
            else:
                mod = re.search(
                    r"(?:much|way|far|very|really|significantly|super)\s*$",
                    prefix, re.I)
                if mod:
                    strength = 1.5
                    start -= len(prefix) - mod.start()
            delta = {"trait": trait, "direction": direction, "strength": strength}
            if value:
                delta["value"] = value
            found.append((start, end, delta))
    found.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    chosen = []
    occupied = []
    for start, end, delta in found:
        if any(not (end <= a or start >= b) for a, b in occupied):
            continue
        occupied.append((start, end))
        chosen.append((start, end, delta))
    chosen.sort(key=lambda x: x[0])
    stripped = q
    for start, end, _ in reversed(chosen):
        stripped = stripped[:start] + " " + stripped[end:]
    return [d for _, _, d in chosen], stripped


def parse(query: str, brands=None, today=None) -> dict:
    raw = query or ""
    q = raw.lower()
    today = today or date.today()
    slots = {
        "query": raw,
        "product_mentioned": bool(PRODUCT_WORDS.search(q)),
        "power_mentioned": bool(re.search(
            r"power|number|sph|cyl|axis|\bpd\b|[+-]?\d\.\d{1,2}\s*(sph|cyl|axis)?", q, re.I)),
        "hinglish": bool(HINGLISH_RE.search(q)),
    }
    dna_deltas, dna_q = _parse_dna_nudges(q)
    if dna_deltas:
        slots["dna_delta"] = dna_deltas
        q = dna_q

    approve_m = re.search(
        r"\bapprove[sd]?\s+(?:the\s+)?(?:rs\.?|₹|inr)?\s*([\d,]+(?:\.\d+)?)\b", q)
    if approve_m:
        # "Yes, approve Rs 799." approves a drifted total, not a new budget.
        slots["approved_total_paise"] = _num_paise(approve_m.group(1))
    else:
        m = BUDGET_RE.search(q) or BUDGET_RE2.search(q)
        if m:
            paise = _num_paise(m.group(1), bool(m.group(2)))
            slots["budget_paise"] = paise
            slots["budget_inr"] = paise // 100
    cap = PRICE_CAP_RE.search(q)
    if cap:
        slots["price_cap_paise"] = _num_paise(cap.group(1))

    pin = PINCODE_RE.search(q)
    if pin:
        slots["pincode"] = pin.group(1)

    for pat, canon in FACE_PATTERNS:
        m = re.search(rf"(?:\b|^)(?:{pat})(?:\b|$)", q, re.I)
        if m:
            slots["face_shape"] = canon
            q = q[:m.start()] + " " + q[m.end():]
            break
    for pat, canon in COMPLEXION_PATTERNS:
        m = re.search(rf"(?:\b|^)(?:{pat})(?:\b|$)", q, re.I)
        if m:
            slots["complexion"] = canon
            q = q[:m.start()] + " " + q[m.end():]
            break

    negated_values = {}
    size_match = re.search(
        r"\bextra[\s-]+(?:wide|large|big)\b|\bextra[\s-]+narrow\b|"
        r"\b(long|large|big|broad|wide|medium|narrow)\b", q, re.I)
    if size_match:
        word = size_match.group(0).lower()
        if "extra" in word and "narrow" in word:
            size_canon = "Extra Narrow"
        elif "extra" in word or word in ("long", "large", "big", "broad"):
            size_canon = "Extra Wide" if "extra" in word else "Wide"
        else:
            size_canon = word.title()
        if _negated_at(q, size_match.start()):
            negated_values["frame_size"] = [size_canon]
        else:
            slots["frame_size"] = size_canon
    if re.search(r"\b(usual|my|saved)\s+size\b", q):
        slots["usual_size"] = True

    genders = {v for k, v in GENDER.items()
               if re.search(rf"\b{re.escape(k)}\b", q)}
    if len(genders) == 1:
        slots["gender"] = genders.pop()
    elif len(genders) > 1:
        slots["gender_conflict"] = sorted(genders)

    shapes, neg_shapes = _extract_shapes(q)
    if shapes:
        slots["shapes"] = shapes
        slots["frame_shape"] = shapes[0].lower() if len(shapes) == 1 else None

    colors, neg_colors = _extract_colors(q)
    if colors:
        slots["colors"] = colors
        slots["frame_color"] = colors[0].lower() if len(colors) == 1 else None
    if neg_shapes:
        negated_values["frame_shape"] = [s.lower() for s in neg_shapes]
    if neg_colors:
        negated_values["frame_color"] = [c.lower() for c in neg_colors]
    if negated_values:
        slots["negated_values"] = negated_values
    removals = _extract_filter_removals(q)
    if removals:
        slots["filter_removals"] = removals

    for pat, canon in MATERIAL_PATTERNS:
        mm = re.search(rf"(?:\b|^)(?:{pat})(?:\b|$)", q, re.I)
        if mm:
            if _negated_at(q, mm.start()):
                negated_values["frame_material"] = [canon.lower()]
            else:
                slots["material"] = canon
            break
    if not slots.get("material") and "frame_material" not in negated_values:
        for hit in _fuzzy_slot_terms(q, "materials"):
            pos = q.find(hit.split("-")[0][:4]) if hit else -1
            if pos >= 0 and _negated_at(q, pos):
                negated_values["frame_material"] = [hit.lower()]
            else:
                slots["material"] = hit
            break
    if LIGHTWEIGHT_RE.search(q):
        slots["lightweight"] = True

    rim_match = re.search(
        r"\brimless\b|\bhalf[\s-]+rim\w*\b|\bfull[\s-]+rim\w*\b", q, re.I)
    if rim_match:
        rim_word = rim_match.group(0).lower()
        rim_canon = ("Rimless" if rim_word == "rimless" else
                     "Half Rim" if rim_word.startswith("half") else "Full Rim")
        if _negated_at(q, rim_match.start()):
            negated_values["frame_type"] = [rim_canon.lower()]
        else:
            slots["frame_type"] = rim_canon
    elif not slots.get("frame_type"):
        try:
            import app.style_graph as sg
            for hit in sg.fuzzy_extract_terms(q, sg.load_vocab()["rim_types"], threshold=0.86):
                slots["frame_type"] = hit
                break
        except Exception:
            pass
    if negated_values:
        slots["negated_values"] = negated_values

    if re.search(r"blue[\s-]?cut|blue\s*light|blu\s*cut|\bblue\s+lens", q):
        slots["blue_cut"] = True
    if re.search(r"\bzero[\s-]?power\b|\bplano\b|\bno\s+power\b|without\s+power|"
                 r"\bno\s+number\b|\b0\s*power\b|zero\s+number", q):
        slots["zero_power"] = True
    if re.search(r"\bsingle[\s-]?vision\b", q):
        slots["prescription_lens"] = "SINGLE_VISION"
    elif re.search(r"\bbifocal\b|progressive", q):
        slots["prescription_lens"] = "PROGRESSIVE" if "progressive" in q else "BIFOCAL"
    if re.search(r"anti[\s-]?glare|antiglare|anti[\s-]?reflective", q):
        slots["other_lens"] = "ANTI_GLARE"
    if re.search(r"photochromic|transition", q):
        slots["other_lens"] = "PHOTOCHROMIC"

    if re.search(r"(saved|existing|usual)\s+(rx|prescription)|\bmy\s+prescription(?!\s+is\b)|"
                 r"\bsaved\s+rx\b|on file|prescription on file", q):
        slots["rx_mode"] = "saved_rx"
    rx, rx_notes = _parse_rx(raw)
    if rx is not None:
        slots["rx"] = rx
        slots["rx_notes"] = rx_notes
        slots["rx_mode"] = "new_rx"
    elif re.search(r"\b(new\s+)?prescription\b", q) and not slots.get("rx_mode"):
        slots["rx_mode"] = "new_rx"

    m_qty = re.search(r"\b(\d+|one|two|three|1|2|3)\s*pairs?\b", q)
    if m_qty:
        word = m_qty.group(1)
        slots["qty"] = {"one": 1, "two": 2, "three": 3}.get(word, None) or int(word)
    if re.search(r"\bfor\s+me\b|\bmine\b", q) and re.search(
            r"\b(for\s+my\s+)?(mother|mom|maa|mum|wife|father|dad|sister|brother|friend)\b", q):
        mom_lens = "BIFOCAL"
        seg = re.search(r"(mother|mom|maa|mum|wife|father|dad|sister|brother|friend)"
                        r"[^.)]{0,30}?\((.*?)\)", q)
        if seg:
            inner = seg.group(2)
            mom_lens = ("PROGRESSIVE" if "progressive" in inner else
                        "BIFOCAL" if "bifocal" in inner else
                        "SINGLE_VISION" if "single" in inner else "BIFOCAL")
        self_lens = "SINGLE_VISION"
        seg2 = re.search(r"for\s+me[^.)]{0,30}?\((.*?)\)", q)
        if seg2:
            inner = seg2.group(1)
            if "bifocal" in inner:
                self_lens = "BIFOCAL"
            elif "progressive" in inner:
                self_lens = "PROGRESSIVE"
        mom_rx = "saved_rx" if "saved" in q.split("mother")[-1][:60] else None
        self_rx = slots.get("rx_mode") or "saved_rx"
        slots["wearers"] = [
            {"id": "PRIMARY", "label": "you", "lens_type": self_lens,
             "rx_mode": self_rx, "qty": 1},
            {"id": "SECONDARY", "label": "mother", "lens_type": mom_lens,
             "rx_mode": mom_rx, "qty": 1},
        ]

    iso, days, label = _deadline(q, today)
    if days is not None:
        slots["deadline_iso"] = iso
        slots["max_eta_days"] = days
        slots["deadline_label"] = label
    if BUDGET_ANY_RE.search(q):
        slots["budget_any"] = True
    if DELIVERY_FLEX_RE.search(q):
        slots["delivery_flexible"] = True

    for pat, canon in UNSUPPORTED_LENS_PATTERNS:
        if re.search(pat, q, re.I):
            slots["unsupported_lens"] = canon
            break

    if OFFERS_RE.search(q) and OFFERS_CONTEXT_RE.search(q):
        slots["offers_question"] = True
    if GREETING_RE.match(q):
        slots["greeting"] = True

    if not re.search(
            r"\b(remove|drop|delete|clear|forget|ignore|take\s+off|stop|"
            r"no\s+more)\b", q):
        if re.search(r"\b(office|kaam|work)\b", q):
            slots["use_case"] = "office"
        elif re.search(r"\bparty\b", q):
            slots["use_case"] = "party"
        elif re.search(r"\bsports?|gym|running\b", q):
            slots["use_case"] = "sports"
        elif re.search(r"\breading\b", q):
            slots["use_case"] = "reading"

    if re.search(r"gold.*worth|worth\s+it.*gold|is\s+gold\s+worth", q):
        slots["gold_question"] = True
    if re.search(r"\bwithout\s+gold\b|\bno\s+gold\b|\bskip\s+gold\b", q):
        slots["gold_choice"] = "without"
    elif re.search(r"\b(add|with|get|take)\s+gold\b|\bgold\s+membership\b", q):
        slots["gold_choice"] = "with"
    mb = re.search(r"\bbasket\s*([ab])\b", q)
    if mb:
        slots["basket_choice"] = mb.group(1).upper()

    if re.search(r"cash\s+on\s+delivery|\bcod\b|\bcash\b", q):
        slots["payment_status"] = "COD_CONFIRMED"
        slots["cod_requested"] = True
    elif re.search(r"pay\s+online|online\s+pay|prepaid|\bupi\b|\bcard\b|net\s*banking", q):
        slots["payment_status"] = "PAID_DEMO"

    if re.search(r"\bfast(er|est)?\b|\bjaldi\b|\bquick(est|ly)?\b", q):
        slots["fast"] = True

    sku = SKU_RE.search(raw)
    if sku:
        slots["selected_sku"] = sku.group(1)
    elif re.search(
            r"\b(?:order|buy|check|get|try|select|choose|pick)\s+"
            r"(?:this|it|these|that)\b|"
            r"\b(?:this|that)\s+(?:frame|pair|one|specs|glasses)\b|"
            r"\b(?:the\s+)?one\s+i(?:'m|\s+am)?\s+wearing\b|"
            r"\bwhat\s+i(?:'m|\s+am)?\s+wearing\b", q):
        slots["use_context_sku"] = True
    if re.fullmatch(r"\s*[1-3]\s*", q):
        slots["selection_ordinal"] = int(q)
    elif re.search(r"\b(first|1st|option\s*1|number\s*1)\b", q):
        slots["selection_ordinal"] = 1
    elif re.search(r"\b(second|2nd|option\s*2|number\s*2)\b", q):
        slots["selection_ordinal"] = 2
    elif re.search(r"\b(third|3rd|option\s*3|number\s*3)\b", q):
        slots["selection_ordinal"] = 3

    if re.search(r"\badd\s+mine\b|\badd\s+my\b|\bmy\s+pair\s+now\b", q):
        slots["add_wearer"] = "PRIMARY"
    if re.search(r"\bmom'?s?\s+later\b|\bmother'?s?\s+later\b", q):
        slots["defer_wearer"] = "SECONDARY"

    slots["affirmative"] = bool(
        CONFIRM_RE.search(q) or re.search(r"\byes\b", q))
    slots["edit"] = bool(EDIT_RE.search(q)) and not slots.get("affirmative")
    return slots


_DOMAIN_KEYS = (
    "budget_paise", "budget_any", "pincode", "frame_size", "shapes", "colors",
    "gender", "material", "frame_type", "lens_type", "blue_cut", "zero_power",
    "prescription_lens", "other_lens", "rx_mode", "rx", "deadline_iso",
    "delivery_flexible", "face_shape", "complexion", "unsupported_lens",
    "offers_question", "gold_question", "gold_choice", "basket_choice",
    "payment_status", "selected_sku", "selection_ordinal", "wearers",
    "use_case", "qty", "affirmative", "add_wearer", "defer_wearer",
    "use_context_sku", "dna_delta", "filter_removals", "negated_values")


_CONSTRAINT_KEYS = (
    "budget_paise", "budget_any", "frame_size", "shapes", "colors",
    "lens_type", "blue_cut", "zero_power", "rx_mode", "rx", "material",
    "frame_type", "face_shape", "complexion", "deadline_iso",
    "delivery_flexible", "pincode", "unsupported_lens",
    "prescription_lens", "use_case")


def needs_llm(slots: dict) -> bool:
    """Ambiguous Hinglish / free-form turns consult the Azure model once.

    Turns where deterministic parsing already extracted a product or any
    actionable constraint slot never call the model just because a style word
    ("stylish", "sporty") or Hinglish filler is present.
    """
    if slots.get("offers_question") or slots.get("greeting"):
        return False
    q = (slots.get("query") or "").lower()
    if re.match(
            r"^(?:please\s+)?(?:show(?:\s+me)?\s+|give\s+me\s+|find\s+|i\s+want\s+)?"
            r"(?:something\s+(?:different|else|new)|another(?:\s+one)?|"
            r"other\s+(?:options?|frames?|ones?)|more\s+(?:options?|frames?|"
            r"like\s+(?:this|these))|next\s+(?:ones?|options?|frames?)|show\s+more)"
            r"(?:\s+please)?\s*$", q):
        return False
    if slots.get("deadline_iso") and not any(
            slots.get(k) for k in ("product_mentioned", "frame_shape", "frame_color",
                                   "frame_shape_shape", "frame_material", "style_terms")):
        return False
    action_turn = any(slots.get(k) for k in (
        "selection_ordinal", "selected_sku", "use_context_sku", "affirmative",
        "payment_status", "edit", "defer_wearer", "add_wearer", "dna_delta"))
    if action_turn:
        return False
    actionable = bool(slots.get("product_mentioned")) or any(
        slots.get(k) for k in _CONSTRAINT_KEYS)
    # Free-form style / occasion requests ("something stylish", "for a
    # wedding") get one LLM pass only when no constraint was parsed already.
    if not actionable and re.search(
            r"\b(stylish|sporty|trendy|fashion|fashionable|cool look|"
            r"look(?:ing)? (?:good|nice|cool)|playing sports|for sports|"
            r"for my (?:sister|brother|wife|husband|mom|dad|mother|father|"
            r"friend|daughter|son)|wedding|shaadi|party)\b", q):
        return True
    if slots.get("hinglish"):
        return not actionable
    if re.search(
            r"\b(?:i want|i need|i'm looking for|i am looking for|looking for|"
            r"frames? that|glasses that|"
            r"between\s+\w+\s+and\s+\w+|transparent)\b", q):
        return True
    if actionable:
        return False
    return bool(slots.get("query"))


def apply_llm_slots(slots: dict, llm_slots: dict, message: str = "") -> dict:
    """Merge LLM-extracted slots conservatively: deterministic values win.

    Model-proposed filters are only accepted when the user's words actually
    mention them, so a vague question cannot invent colour/size constraints.
    """
    out = dict(slots)
    if not llm_slots:
        return out
    msg_l = (message or "").lower()

    def mentioned(*words):
        if not msg_l:
            return True
        return any(w in msg_l for w in words)

    if llm_slots.get("budget_inr") and not out.get("budget_paise"):
        try:
            paise = int(round(float(llm_slots["budget_inr"]) * 100))
            num = str(int(llm_slots["budget_inr"]))
            if 10000 <= paise <= 10000000 and mentioned(num):
                out["budget_paise"] = paise
                out["budget_inr"] = paise // 100
        except Exception:
            pass
    for src, dst in (("frame_color", "colors"), ("frame_shape", "shapes")):
        val = llm_slots.get(src)
        if val and not out.get(dst):
            if isinstance(val, str) and val.strip():
                low = val.strip().lower()
                if mentioned(low, low.split()[0]):
                    out[dst] = [val.strip().title()]
                    out["frame_shape" if dst == "shapes" else "frame_color"] = low
    for src in ("frame_size", "gender", "brand", "material", "frame_type"):
        val = llm_slots.get(src)
        if val and not out.get(src):
            v = str(val)
            synonyms = {
                "frame_size": ("narrow", "medium", "wide", "small", "large",
                               "big", "long", "slim"),
                "frame_type": ("rimless", "rim", "full", "half", "semi"),
                "material": ("titanium", "acetate", "tr90", "metal", "steel"),
                "gender": ("men", "women", "unisex", "male", "female"),
                "brand": (v.lower(),),
            }.get(src, (v.lower(),))
            if mentioned(*synonyms):
                out[src] = v
    for src, dst in (("face_shape", "face_shape"), ("face_type", "face_shape"),
                     ("complexion", "complexion")):
        val = llm_slots.get(src)
        if val and not out.get(dst):
            v = str(val).strip().title()
            if mentioned(v.lower(), v.lower()[:4]):
                out[dst] = v
    pin = str(llm_slots.get("pincode") or "").strip()
    if re.fullmatch(r"[1-9]\d{5}", pin) and not out.get("pincode") \
            and (not msg_l or pin in msg_l):
        out["pincode"] = pin
    if llm_slots.get("deadline_days") is not None and not out.get("deadline_iso") \
            and mentioned("by", "tomorrow", "today", "day", "week", "next",
                          "tak", "chahiye", "deliver", "urgent", "date"):
        try:
            days = max(0, int(llm_slots["deadline_days"]))
            if days <= 60:
                target = date.today() + timedelta(days=days)
                out["deadline_iso"] = target.isoformat()
                out["max_eta_days"] = days
                out["deadline_label"] = target.strftime("%a, %d %b")
        except Exception:
            pass
    if llm_slots.get("budget_any") and not out.get("budget_paise") \
            and mentioned("no budget", "any budget", "no limit", "flexible", "koi bhi"):
        out["budget_any"] = True
    if llm_slots.get("delivery_flexible") and not out.get("deadline_iso") \
            and mentioned("anytime", "any time", "no rush", "flexible", "whenever",
                          "not urgent", "no deadline"):
        out["delivery_flexible"] = True
    requested = llm_slots.get("requested_lens")
    if requested and not out.get("unsupported_lens") and mentioned(
            str(requested).lower(), "lens", "glass"):
        known = {"zero_power", "blue_cut", "single_vision", "bifocal",
                 "progressive", "anti_glare", "photochromic"}
        req = str(requested).strip().lower().replace(" ", "_").replace("-", "_")
        if req not in known and req not in ("null", "none", ""):
            out["unsupported_lens"] = str(requested).strip()
    if llm_slots.get("lens_type") and not out.get("other_lens") and not out.get("blue_cut"):
        mapping = {"zero_power": ("ZERO_POWER", "zero power", "zero"),
                   "blue_cut": ("BLUE_CUT", "blue cut", "blue-cut", "bluecut"),
                   "single_vision": ("SINGLE_VISION", "single vision", "single"),
                   "bifocal": ("BIFOCAL", "bifocal"),
                   "progressive": ("PROGRESSIVE", "progressive"),
                   "anti_glare": ("ANTI_GLARE", "anti glare", "anti-glare", "antiglare"),
                   "photochromic": ("PHOTOCHROMIC", "photochromic", "transition")}
        entry = mapping.get(str(llm_slots["lens_type"]).lower())
        if entry and mentioned(*entry[1:]):
            lt = entry[0]
            if lt == "BLUE_CUT":
                out["blue_cut"] = True
            elif lt == "ZERO_POWER":
                out["zero_power"] = True
            elif lt:
                out["other_lens"] = lt
    if llm_slots.get("offers_question") and not out.get("offers_question") \
            and mentioned("offer", "discount", "promo", "deal", "coupon", "sale"):
        out["offers_question"] = True
    if llm_slots.get("lightweight") in (True, "true", "True") \
            and not out.get("lightweight") \
            and mentioned("light", "halka", "halke", "halki", "sport", "sports",
                          "gym", "run", "running", "comfortable", "stylish"):
        out["lightweight"] = True
    uc = str(llm_slots.get("use_case") or "").strip().lower()
    if uc and not out.get("use_case"):
        uc_words = {
            "sports": ("sport", "sports", "gym", "running", "workout", "play"),
            "office": ("office", "work", "kaam", "formal"),
            "party": ("party", "function", "event"),
            "wedding": ("wedding", "shaadi", "marriage"),
            "reading": ("reading", "book", "padh"),
            "casual": ("casual", "daily", "everyday"),
        }.get(uc, ())
        if uc_words and mentioned(*uc_words):
            out["use_case"] = uc
    style = llm_slots.get("style")
    if style and not out.get("style") and not out.get("use_case"):
        word = str(style).strip().lower().split()[0] if str(style).strip() else ""
        if word and mentioned(word, "stylish", "style", "look", "sport",
                              "sports", "office", "wedding", "party"):
            out["style"] = str(style).strip()[:40]
    return out
