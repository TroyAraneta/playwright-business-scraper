from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Iterable
from datetime import datetime
from urllib.error import HTTPError, URLError

from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

import requests
from bs4 import BeautifulSoup


EMAIL_PATTERN = re.compile(
    r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
    re.IGNORECASE,
)

CONTACT_WORDS = (
    "contact",
    "get in touch",
    "reach us",
    "support",
    "enquiry",
    "enquiries",
)

SERVICE_WORDS = (
    "service",
    "services",
    "solutions",
    "what we do",
    "expertise",
    "offerings",
    "capabilities",
)

SERVICE_HINT_WORDS = (
    "ads",
    "advertising",
    "analytics",
    "branding",
    "content",
    "creative",
    "design",
    "development",
    "email marketing",
    "growth",
    "marketing",
    "media",
    "paid media",
    "ppc",
    "reporting",
    "seo",
    "social",
    "strategy",
)

SKIP_SERVICE_LABELS = {
    "home",
    "about",
    "about us",
    "contact",
    "contact us",
    "blog",
    "news",
    "careers",
    "privacy policy",
    "terms",
    "login",
    "services",
}

SERVICE_CATEGORY_RULES = (
    ("PPC", ("ppc", "paid ads", "paid media", "advertising", "google ads", "adwords", "remarketing", "retargeting")),
    ("SEO", ("seo", "search engine optimization")),
    ("Content Marketing", ("content marketing", "content", "copywriting", "website copywriting")),
    ("Social Media", ("social", "social media", "facebook", "instagram", "linkedin", "tiktok", "reddit ads")),
    ("Websites", ("web design", "webdesign", "website", "web development", "responsive design", "accessibility services")),
    ("Digital Marketing", ("digital marketing",)),
    ("Hosting", ("hosting",)),
    ("Maintenance", ("maintenance", "site health", "performance optimization", "page speed", "page load")),
    ("Security", ("security",)),
    ("Compliance", ("compliance",)),
    ("Mobile Design", ("mobile design", "mobile app", "app design", "app development")),
    ("Branding", ("branding", "brand identity", "brand awareness", "logo design", "typography", "brand guidelines")),
    ("Graphic Design", ("graphic design", "signage", "packaging")),
    ("Analytics", ("analytics", "google analytics", "reporting", "data")),
    ("Creative", ("creative", "art direction")),
    ("Strategy", ("strategy",)),
    ("Email Marketing", ("email marketing",)),
)

SERVICE_NOISE_PHRASES = (
    "case studies",
    "case study",
    "kind words",
    "from our clients",
    "not your traditional",
    "marketing agency",
    "promo",
    "brand awareness",
    "can be increased",
    "faster on average",
    "bounce rate",
    "page load time",
    "audit",
    "healthcare",
    "dental marketing",
    "enterprise seo",
    "e-commerce seo",
    "local seo",
    "rodeo austin",
)

CTA_KEYWORDS = (
    "ready to",
    "get started",
    "let's",
    "discover",
    "explore",
    "start your",
    "learn more",
    "find out",
)

QUESTION_WORDS = ("what", "how", "why", "where", "when", "who", "which")

PERSONAL_PRONOUNS = ("your ", "our ", "we ", "my ")  # trailing space for word-boundary safety


@dataclass
class Link:
    href: str
    text: str
    in_nav_or_header: bool


@dataclass
class TextElement:
    tag: str
    text: str


@dataclass
class ParsedPage:
    url: str
    text: str
    links: list[Link] = field(default_factory=list)
    title: str | None = None
    meta: dict[str, str] = field(default_factory=dict)
    elements: list[TextElement] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)
    ld_json: list[str] = field(default_factory=list)



PHONE_PATTERN = re.compile(
    r"\+?\(?\b(?:\d{1,3}[\s.-]?)?\(?\d{2,5}\)?[\s.-]?\d{3,4}[\s.-]?\d{3,9}\b"
)

# Labels of business/tax identifier numbers that a phone-looking digit run
# must never be mistaken for (ABN, ACN, VAT, EIN, ...).  The regex is anchored
# at the end of the preceding text, and only whitespace/punctuation (plus an
# optional "No."/"Number"/"#" qualifier) may separate the label from the
# digits, so a label sitting elsewhere in a sentence is deliberately not a
# match.  Longer/layered forms are listed before the bare acronyms so the
# alternation picks the full label first.
BUSINESS_IDENTIFIER_RE = re.compile(
    r"(?i)\b(?:"
    r"abn\s*/\s*acn|acn\s*/\s*abn|"
    r"australian\s+(?:business|company)\s+number|"
    r"company\s+number|registration\s+number|business\s+number|"
    r"vat(?:\s+(?:number|id|no\.?))?|"
    r"tax(?:\s+(?:id|number|no\.?|identification\s+number))?|"
    r"abn|acn|abr|crn|duns|ein|gst"
    r")(?:\s*(?:no\.?|number|#))?[\s:#.\-()]*$"
)

SOCIAL_PATTERNS = {
    "linkedin": re.compile(r"https?://(?:www\.)?linkedin\.com/(?:company|in|school|org)/[a-zA-Z0-9-_\.]+/?", re.I),
    "facebook": re.compile(r"https?://(?:www\.)?(?:facebook|fb)\.com/[a-zA-Z0-9\.-]+/?", re.I),
    "instagram": re.compile(r"https?://(?:www\.)?instagram\.com/[a-zA-Z0-9-_\.]+/?", re.I),
    "twitter": re.compile(r"https?://(?:www\.)?(?:twitter\.com|x\.com)/[a-zA-Z0-9_]+/?", re.I),
    "youtube": re.compile(r"https?://(?:www\.)?(?:youtube\.com|youtu\.be)/(?:c/|channel/|user/|@)?[a-zA-Z0-9-_\.]+/?", re.I),
    "tiktok": re.compile(r"https?://(?:www\.)?tiktok\.com/@[a-zA-Z0-9-_\.]+/?", re.I),
}

def extract_socials(page: ParsedPage) -> dict[str, str]:
    socials = {}
    for link in page.links:
        href = link.href.strip()
        joined = urljoin(page.url, href)
        for name, pattern in SOCIAL_PATTERNS.items():
            if name not in socials:
                match = pattern.search(joined)
                if match:
                    socials[name] = match.group(0).rstrip("/")
    return socials

def extract_phones(page: ParsedPage, country: str | None = None) -> list[str]:
    """Return the phones found on ``page``, sorted, with noise removed."""
    return sorted(p for p, _, _ in _extract_phones_scored(page, country))


def _extract_phones_scored(
    page: ParsedPage,
    country: str | None = None,
) -> list[tuple[str, bool, bool]]:
    """Extract phones, each tagged with its source confidence.

    Returns ``(phone, from_tel, from_structured)`` triples in encounter order,
    ordered by source: ``tel:`` links first (highest confidence), then
    JSON-LD/schema.org ``telephone`` values, then visible-text regex as a
    fallback.  Every candidate is filtered by :func:`_phone_is_plausible` and
    bare trailing noise (a suite or stray number) is stripped first.
    """
    from urllib.parse import unquote

    found: list[tuple[str, bool, bool]] = []
    seen: set[str] = set()

    for link in page.links:
        if link.href.lower().startswith("tel:"):
            phone = unquote(link.href.removeprefix("tel:")).strip()
            phone = re.sub(r"\s+", " ", phone).strip()
            phone = _strip_noise_suffix(phone, country)
            if phone and _phone_is_plausible(phone, country):
                if phone not in seen:
                    seen.add(phone)
                    found.append((phone, True, False))

    for phone in _ld_json_telephones(page):
        clean = _strip_noise_suffix(phone, country)
        if clean and _phone_is_plausible(clean, country):
            if clean not in seen:
                seen.add(clean)
                found.append((clean, False, True))

    for match in PHONE_PATTERN.finditer(page.text):
        # A visible-text match preceded directly by a business/tax identifier
        # label (ABN, ACN, VAT, EIN, ...) is an identifier value, not a phone.
        if _is_business_identifier(page.text, match.start()):
            continue
        # Trim surrounding noise, but never a leading '(' or '+': both are
        # valid starts of a phone number, and stripping them would turn
        # "(310) 749-8797" into the unbalanced "310) 749-8797".
        clean = _strip_noise_suffix(match.group(0).rstrip(" .,:;-()[]").lstrip(" .,:;-)[]"), country)
        if clean and _phone_is_plausible(clean, country):
            if clean not in seen:
                seen.add(clean)
                found.append((clean, False, False))

    return found


def _iter_ld_json_telephones(node: object):
    """Yield ``telephone`` string values found anywhere in JSON-LD data."""
    if isinstance(node, dict):
        telephone = node.get("telephone")
        if isinstance(telephone, str):
            yield telephone
        for value in node.values():
            yield from _iter_ld_json_telephones(value)
    elif isinstance(node, list):
        for value in node:
            yield from _iter_ld_json_telephones(value)


def _ld_json_telephones(page: ParsedPage) -> list[str]:
    """Collect ``telephone`` values from JSON-LD/schema.org blocks."""
    found: list[str] = []
    for block in page.ld_json:
        try:
            data = json.loads(block)
        except (json.JSONDecodeError, TypeError):
            continue
        for telephone in _iter_ld_json_telephones(data):
            if telephone.strip():
                found.append(telephone.strip())
    return found


def _phone_digits(raw: str) -> str:
    """Return the digit-only form of a phone string."""
    return re.sub(r"\D", "", raw)


def _au_national_valid(national: str) -> bool:
    """Return True when *national* is a valid Australian national number.

    Australian national numbers are 10 digits: mobiles ``04XXXXXXXX``,
    landlines ``02/03/07/08 XXXXXXXX``, and service numbers ``1300/1800
    XXXXXX``.  The international form drops the leading trunk ``0``, so
    ``403454199`` and ``293511111`` are valid international shapes while
    ``73630143190`` (11 digits, no trunk) is not.
    """
    if national.startswith("0"):
        if len(national) != 10:
            return False
        return national.startswith(("02", "03", "04", "07", "08", "13", "180"))
    if national.startswith("1"):
        # Service numbers keep the leading 1 in international form
        # (``+61 1300 799 751``), so the prefix is preserved.
        return len(national) == 10 and national.startswith(("13", "180"))
    return len(national) == 9 and national[0] in "23478"


_COUNTRY_HINTS = (
    ("australia", "au"),
    ("australian", "au"),
    ("united states", "us"),
    ("usa", "us"),
    ("u.s.a.", "us"),
    ("canada", "ca"),
    ("canadian", "ca"),
    ("united kingdom", "gb"),
    ("england", "gb"),
    ("scotland", "gb"),
    ("wales", "gb"),
)


def _country_code(hint: str | None) -> str | None:
    """Return the country code hinted by a location string, or None.

    Used as the country hint for phone validation/normalization.  Only
    unambiguous country words are matched so a state like "CA" is never
    mistaken for Canada; unknown hints return None (structural fallback).
    """
    if not hint:
        return None
    lowered = hint.lower()
    for alias, code in _COUNTRY_HINTS:
        if alias in lowered:
            return code
    return None


# An explicit extension marker ("ext.", "extension", "#", "x") plus digits,
# and a bare whitespace-separated trailing digit run (a possible suite or
# stray number).  The two are handled differently: an explicit extension is a
# real dialable destination and is preserved; a bare run is ambiguous noise
# and is stripped when it can only be extra.
_PHONE_EXTENSION_RE = re.compile(
    r"\s*(?:ext\.?|extension|#|(?<!\w)x)\s*\d{1,6}\s*$",
    re.IGNORECASE,
)
_TRAILING_EXT_RE = re.compile(r"\s+\d{1,6}\s*$")


def _extract_extension(raw: str) -> str:
    """Return the digit-only extension for an explicitly-marked extension
    (``ext.``, ``extension``, ``#``, ``x``), or ``""`` when there is none."""
    match = _PHONE_EXTENSION_RE.search(raw)
    if match:
        return _phone_digits(match.group(0))
    return ""


def _extension_text(raw: str) -> str:
    """Return the raw extension suffix (``ext. 205``, ``x42``) verbatim, or
    ``""`` when there is none.  Used to keep the extension readable after the
    main number is re-formatted."""
    match = _PHONE_EXTENSION_RE.search(raw)
    if match:
        return match.group(0).strip()
    return ""


def _strip_noise_suffix(raw: str, country: str | None = None) -> str:
    """Remove a trailing bare digit-run (``323-346-9393 3000`` -> ``323-346-9393``).

    A bare run is only removed when what remains is a complete 10/11-digit
    US/Canada number (or, with a ``country`` hint, a complete Australian
    number), so it can only be an extension, suite or stray number.  Numbers
    with an explicit extension marker are left untouched, and international
    numbers are never truncated because dropping their last group would not
    leave a complete local number.
    """
    if _extract_extension(raw):
        return raw  # explicit extension — a real destination, keep it intact
    match = _TRAILING_EXT_RE.search(raw)
    if match:
        remainder = _phone_digits(raw[: match.start()])
        if len(remainder) == 10 or (len(remainder) == 11 and remainder.startswith("1")):
            return raw[: match.start()].rstrip()
        if country == "au" and (
            _au_national_valid(remainder)
            or (remainder.startswith("61") and _au_national_valid(remainder[2:]))
        ):
            return raw[: match.start()].rstrip()
    return raw


def _main_number_digits(raw: str, country: str | None = None) -> str:
    """Digit-only dialable main number, excluding extensions and noise."""
    stripped = _strip_noise_suffix(raw, country)
    stripped = _PHONE_EXTENSION_RE.sub("", stripped)
    return _phone_digits(stripped)


def _looks_like_year_sequence(raw: str) -> bool:
    """Return True when every digit-run in ``raw`` is a consecutive year.

    Catches the "Established 2006 2007 2008 2009 2010 2011" false positive,
    which the structural checks see as a plausible 12-digit number.  All runs
    must be 4-digit years and each must be exactly one more than the previous.
    """
    runs = re.findall(r"\d+", raw)
    if len(runs) < 2:
        return False
    if not all(len(run) == 4 for run in runs):
        return False
    years = []
    for run in runs:
        year = int(run)
        if not (1000 <= year <= 2099):
            return False
        years.append(year)
    return all(hi == lo + 1 for lo, hi in zip(years, years[1:]))


def _au_active(country: str | None, raw: str, main: str) -> bool:
    """Return True when Australia-specific handling should apply to *raw*.

    The AU rules fire with an explicit ``"au"`` hint, or when the number
    itself is unambiguously Australian: an international ``+61`` form, or a
    bare national mobile/service shape (``04``/``13``/``180``) that no other
    country's dialing plan starts with.  Bare shapes must be exactly 10 digits
    because AU nationals are 10-digit numbers — this keeps the US 11-digit
    ``1-800`` toll-free form (also ``1800``-prefixed) out of the AU branch.
    Bare landlines (``02``/``03``/``07``/``08``) are left out because UK
    numbers share those prefixes — they only get AU treatment under an
    explicit hint.
    """
    return (
        country == "au"
        or (raw.startswith("+") and main.startswith("61"))
        or (
            not raw.startswith("+")
            and len(main) == 10
            and main.startswith(("04", "13", "180"))
        )
    )


def _phone_is_plausible(raw: str, country: str | None = None) -> bool:
    """Return True when ``raw`` looks like a real phone number.

    The dialable main number must be 7-13 digits (every common international
    business number fits; 14+ digit strings are where ZIP codes or glued
    double numbers live).  Placeholder runs (``0000000000``, ``1111111111``),
    ``0000`` prefixes, the known 8-digit ``202`` false positive, short
    unformatted digit-runs (the page-ID / code shape), a 5-digit leading run
    that does not start with ``0`` (a ZIP code, not a phone prefix), and a
    sequence of consecutive years are rejected.  Two structural shapes are
    also impossible as dialable numbers: a ``+`` prefix whose first digits are
    ``0`` (``00`` is the international access prefix, never a country code)
    and a first local digit-run of exactly 4 non-zero digits totalling 10
    digits (no phone format uses a 4-digit area code, country code, or
    non-zero trunk prefix).

    With a ``country`` hint, the structural checks are replaced by that
    country's rules: for ``au``, numbers must be a valid Australian national
    number (bare 10-digit ``0``-prefixed shapes or ``+61`` international
    forms), while an explicit non-AU country code (``+44 ...``) is kept as a
    real international number.  Without a hint, the US/Canada structural
    heuristics below apply unchanged.
    """
    main = _main_number_digits(raw, country)
    if not (7 <= len(main) <= 13):
        return False
    if len(set(main)) == 1:
        return False  # all-same-digit placeholder
    if main.startswith("0000"):
        return False
    if len(main) == 8 and main.startswith("202"):
        return False  # existing false-positive filter
    if raw.startswith("+") and main.startswith("0"):
        return False  # "00" is the access prefix, not a country code
    if _looks_like_year_sequence(raw):
        return False  # "2006 2007 2008" — a run of years, not a phone
    if _au_active(country, raw, main):
        if raw.startswith("+"):
            if not main.startswith("61"):
                return True  # explicit non-AU country code: keep it
            return _au_national_valid(main[2:])
        # ``_au_national_valid`` already covers every bare national form: the
        # 0-trunk mobiles/landlines, and the 13/180 service numbers whose
        # leading ``1`` must not be dropped.
        return _au_national_valid(main)
    if not any(ch in raw for ch in "()-.+ "):
        if 7 <= len(main) <= 9:
            return False  # bare short run is likely an ID or code, not a phone
    runs = re.findall(r"\d+", raw)
    local = runs[1:] if raw.startswith("+") and runs and runs[0] == "1" else runs
    if (
        local
        and len(local[0]) == 4
        and not local[0].startswith("0")
        and sum(len(r) for r in local) == 10
    ):
        return False  # "3000 600 375" — a 4-digit first run is not a phone prefix
    lead = re.match(r"\D*(\d+)", raw)
    if lead:
        lead_digits = lead.group(1)
        if len(lead_digits) == 5 and not lead_digits.startswith("0"):
            return False  # "90027 323-741" — a ZIP glued to a phone, not a number
    return True


def _is_business_identifier(text: str, start: int) -> bool:
    """Return True when the digit match beginning at ``start`` in ``text`` is
    immediately preceded by a business/tax identifier label.

    ``ABN 73 630 143 190`` is an identifier value, never a phone.  Only the
    visible-text fallback uses this: ``tel:`` links and JSON-LD ``telephone``
    fields are explicit phone declarations and carry no label context.  The
    label must be directly adjacent — only whitespace/punctuation (plus an
    optional ``No.``/``Number``/``#`` qualifier) may sit between it and the
    digits — so a sentence like "our ABN is listed below 73 630 143 190" is
    deliberately left alone.
    """
    return BUSINESS_IDENTIFIER_RE.search(text[:start]) is not None


def _phone_dedup_key(raw: str, country: str | None = None) -> str:
    """Return a normalized key used to recognize one number in many formats.

    For US/Canada, an 11-digit string starting with '1' is a number with its
    country code (e.g. ``+13107498797`` == ``(310) 749-8797``), so the leading
    '1' is dropped for comparison.  For Australia, the international ``+61``
    form is folded onto its national equivalent (``+61 403 454 199`` ==
    ``0403 454 199``).  The country code is still kept in the exported text —
    only the comparison key drops it.

    An explicitly-marked extension (``+1 213-382-5888 ext 205``) is a different
    dialable destination, so its digits are part of the key and a main line
    with and without an extension stay separate.  Bare trailing noise
    (``323-346-9393 3000`` == ``323-346-9393``) is removed first.
    """
    main = _main_number_digits(raw, country)
    if _au_active(country, raw, main):
        if len(main) == 11 and main.startswith("61") and main[2] not in "0":
            main = "0" + main[2:]  # +61 403 454 199 -> 0403 454 199
        elif len(main) == 12 and main.startswith("61"):
            main = main[2:]  # +61 1300 799 751 -> 1300 799 751
    elif len(main) == 11 and main.startswith("1"):
        main = main[1:]
    return main + _extract_extension(raw)


def _is_malformed(raw: str) -> bool:
    """Return True for shapes that look like a botched phone capture."""
    if raw.count("(") != raw.count(")"):
        return True  # unbalanced parens, e.g. "310) 749-8797"
    if ")(" in raw or "()" in raw:
        return True
    return False


def _phone_format_score(raw: str) -> tuple[int, int]:
    """Rank how human-readable a phone's formatting is.  Higher is better.

    Used to pick the best copy when several formats of the same number exist:
    grouped/separated beats a bare digit run, balanced parens (area-code
    grouping) and an explicit '+' country code add extra weight.
    """
    score = 0
    if any(ch in raw for ch in "()-. "):
        score += 10  # grouped/separated format beats a bare digit run
    if "(" in raw and ")" in raw:
        score += 3  # balanced area-code grouping
    if raw.startswith("+"):
        score += 3  # explicit country code
    return (score, len(raw))


def _phone_quality(
    raw: str,
    from_tel: bool = False,
    on_contact: bool = False,
    from_structured: bool = False,
) -> tuple[int, int]:
    """Rank how worth exporting a phone number is.  Higher is better.

    Source reliability dominates: a clickable ``tel:`` link is the strongest
    signal, then a number from structured data (JSON-LD/schema.org), then a
    number found on a Contact page, then an explicit country code, then nice
    formatting.  Malformed captures are penalized.
    """
    score = 0
    if on_contact:
        score += 15  # Contact-page numbers are the most relevant
    if from_tel:
        score += 40  # a tel: link is a reliable, dialable signal
    if from_structured:
        score += 20  # structured data is authoritative when present
    if raw.startswith("+"):
        score += 6  # explicit country code
    if _extract_extension(raw):
        score += 2  # an extension is a specific, dialable destination
    score += _phone_format_score(raw)[0]
    if _is_malformed(raw):
        score -= 8  # unbalanced-paren captures are unreliable
    return (score, len(raw))


def _normalize_phone_entry(
    entry: tuple[str, bool, bool] | tuple[str, bool, bool, bool],
) -> tuple[str, bool, bool, bool]:
    """Fill in the structured-data flag for legacy 3-field phone entries."""
    if len(entry) == 3:
        phone, from_tel, on_contact = entry
        return (phone, from_tel, on_contact, False)
    return entry


def _dedupe_best(
    entries: Iterable[tuple[str, bool, bool] | tuple[str, bool, bool, bool]],
    country: str | None = None,
) -> list[tuple[str, bool, bool, bool]]:
    """Keep the single best copy of each distinct number, in first-seen order.

    ``entries`` are ``(phone, from_tel, on_contact[, from_structured])``
    tuples; legacy 3-field entries are treated as non-structured.  The best
    copy of a number is the one with the most readable formatting; ties are
    broken by source quality.  Source signals (tel: link, Contact page,
    structured data) are facts about the destination, so they are aggregated
    across every copy even when a different, more readable copy gets
    displayed.
    """

    def _entry_key(
        entry: tuple[str, bool, bool, bool],
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        phone, from_tel, on_contact, from_structured = entry
        return (
            _phone_format_score(phone),
            _phone_quality(phone, from_tel, on_contact, from_structured),
        )

    best: dict[str, tuple[str, bool, bool, bool]] = {}
    order: list[str] = []
    for raw_entry in entries:
        phone, from_tel, on_contact, from_structured = _normalize_phone_entry(raw_entry)
        phone = _strip_noise_suffix(phone, country)
        key = _phone_dedup_key(phone, country)
        if key not in best:
            best[key] = (phone, from_tel, on_contact, from_structured)
            order.append(key)
        else:
            shown, tel, contact, structured = best[key]
            # A more readable copy can take over the display slot, but the
            # source signals (tel: link, Contact page, structured data) are
            # facts about the destination and always accumulate across its
            # copies.
            if _entry_key((phone, from_tel, on_contact, from_structured)) > _entry_key(
                (shown, tel, contact, structured)
            ):
                shown = phone
            best[key] = (
                shown,
                tel or from_tel,
                contact or on_contact,
                structured or from_structured,
            )
    return [best[key] for key in order]


def dedupe_phones(phones: Iterable[str], country: str | None = None) -> list[str]:
    """Collapse duplicate phone formats to one readable copy per number.

    Multiple formats of the same number (e.g. ``(310) 749-8797``,
    ``3107498797``, ``+13107498797``) are recognized via a digit-only
    comparison key and reduced to the most human-readable format, while
    genuinely different numbers (different departments/lines) are preserved.
    First-seen order is kept; only the format upgrades to the most readable.
    """
    entries = ((p, False, False) for p in phones)
    return [p for p, _, _, _ in _dedupe_best(entries, country)]


def _format_au(raw: str, main: str) -> str:
    """Return the export form of an Australian number.

    Geographic and mobile numbers normalize to the international ``+61`` form
    (``0403 454 199`` -> ``+61 403 454 199``, ``02 9351 1111`` ->
    ``+61 2 9351 1111``), while 1300/1800 service numbers stay in their
    domestic form (``1300 799 751``).  Unknown AU shapes are returned raw.
    """
    if main.startswith("0"):
        national = main
    elif main.startswith("61"):
        national = main[2:] if len(main) == 12 else "0" + main[2:]
    elif main.startswith(("13", "180")):
        national = main  # bare domestic service number: 1300799751
    else:
        return raw  # not an AU shape we recognize
    if national.startswith(("13", "180")):
        # Service numbers keep their domestic form: 1300 799 751.
        return f"{national[:4]} {national[4:7]} {national[7:]}"
    if national.startswith("04"):
        intl = national[1:]  # drop the trunk 0: 0403 454 199 -> 403 454 199
        return f"+61 {intl[:3]} {intl[3:6]} {intl[6:]}"
    if national.startswith(("02", "03", "07", "08")):
        return f"+61 {national[1]} {national[2:6]} {national[6:]}"
    return raw


def format_phone(raw: str, country: str | None = None) -> str:
    """Normalize a phone for export, keeping it internationally dialable.

    US/Canada numbers (with or without a leading ``1`` or ``+1``) are
    normalized to ``+1 (AAA) BBB-CCCC`` so exported sheets show one clean
    format.  Australian numbers (with an ``au`` hint, a ``+61`` prefix, or a
    bare ``04``/``13``/``180`` national shape) normalize geographic and mobile
    numbers to the international ``+61`` form while 1300/1800 service numbers
    stay domestic.  Numbers that already carry a non-US, non-AU country code
    (``+44 ...``, ``+63 ...``) and bare local numbers without a country code
    are preserved exactly as written; an extension suffix is kept verbatim.
    Runs after dedup and ranking, so it only shapes the exported copy.
    """
    main = _main_number_digits(raw, country)
    ext = _extension_text(raw)
    if _au_active(country, raw, main):
        formatted = _format_au(raw, main)
    elif len(main) == 11 and main.startswith("1") and main[1] not in "01":
        national = main[1:]  # +1 / 1-... US or Canada number
        formatted = f"+1 ({national[:3]}) {national[3:6]}-{national[6:]}"
    elif not raw.startswith("+") and len(main) == 10 and main[0] not in "01":
        national = main  # bare US local number
        formatted = f"+1 ({national[:3]}) {national[3:6]}-{national[6:]}"
    else:
        return raw  # non-US country code, or an unknown local shape
    return formatted + (f" {ext}" if ext else "")


def rank_phones(
    entries: Iterable[tuple[str, bool, bool] | tuple[str, bool, bool, bool]],
    limit: int = 2,
    country: str | None = None,
) -> list[str]:
    """Dedup, rank, format, and cap the phone numbers to export for one business.

    Distinct numbers are sorted by :func:`_phone_quality` (best first), at
    most ``limit`` are returned, and each is normalized by
    :func:`format_phone` for a consistent export format.  ``entries`` are
    ``(phone, from_tel, on_contact)`` triples (or 4-tuples with a
    ``from_structured`` flag), e.g. from :func:`_extract_phones_scored` with
    the contact-page flag set.
    """
    deduped = _dedupe_best(entries, country)
    deduped.sort(key=lambda e: _phone_quality(*e), reverse=True)
    return [format_phone(p, country) for p, _, _, _ in deduped[:limit]]

def extract_location(page: ParsedPage) -> str | None:
    for key, val in page.meta.items():
        if any(w in key for w in ("address", "locality", "region", "postal-code", "country")):
            if val.strip():
                return val.strip()
    address_keywords = {"street", "st.", "road", "rd.", "avenue", "ave.", "boulevard", "blvd.", "drive", "dr.", "way", "lane", "ln.", "suite", "ste.", "floor", "fl.", "zip code", "postal code"}
    
    chunks = getattr(page, "text_parts", [])
    if not chunks:
        chunks = re.split(r'[;•|]|\. |\s{3,}', page.text)
        
    for chunk in chunks:
        clean = chunk.strip()
        text_lower = clean.lower()
        if any(word in text_lower for word in address_keywords):
            if re.search(r"\d+", clean):
                if 10 < len(clean) < 150:
                    return clean
    return None



class HeuristicHTMLParser(HTMLParser):
    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.url = url
        self.links: list[Link] = []
        self.meta: dict[str, str] = {}
        self.elements: list[TextElement] = []
        self.text_parts: list[str] = []
        self.title_parts: list[str] = []
        self.current_link: dict[str, object] | None = None
        self.current_text_tag: str | None = None
        self.current_text_parts: list[str] = []
        self.skip_depth = 0
        self.in_title = False
        self.nav_or_header_depth = 0
        self.ld_json_parts: list[str] = []
        self._in_ld_json = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {name.lower(): value or "" for name, value in attrs}
        tag = tag.lower()

        if tag in {"script", "style", "noscript", "template", "svg"}:
            if tag == "script" and attr_map.get("type", "").lower().startswith(
                "application/ld+json"
            ):
                self._in_ld_json = True
                return
            self.skip_depth += 1
            return

        if tag in {"nav", "header"}:
            self.nav_or_header_depth += 1

        if tag == "title":
            self.in_title = True
            self.current_text_tag = tag
            self.current_text_parts = []

        if tag == "meta":
            key = attr_map.get("property") or attr_map.get("name")
            content = attr_map.get("content")
            if key and content:
                self.meta[key.lower()] = normalize_space(content)

        if tag == "a" and attr_map.get("href"):
            self.current_link = {
                "href": attr_map["href"],
                "parts": [],
                "in_nav_or_header": self.nav_or_header_depth > 0,
            }

        if tag in {"h1", "h2", "h3", "h4", "li"}:
            self.current_text_tag = tag
            self.current_text_parts = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()

        if tag in {"script", "style", "noscript", "template", "svg"} and self.skip_depth:
            self.skip_depth -= 1
            return

        if tag == "script" and self._in_ld_json:
            self._in_ld_json = False
            return

        if tag == "a" and self.current_link:
            parts = self.current_link.get("parts", [])
            self.links.append(
                Link(
                    href=str(self.current_link["href"]),
                    text=normalize_space(" ".join(str(part) for part in parts)),
                    in_nav_or_header=bool(self.current_link["in_nav_or_header"]),
                )
            )
            self.current_link = None

        if tag == "title":
            self.in_title = False
            title = normalize_space(" ".join(self.title_parts))
            if title:
                self.elements.append(TextElement("title", title))

        if tag == self.current_text_tag:
            text = normalize_space(" ".join(self.current_text_parts))
            if text:
                self.elements.append(TextElement(tag, text))
            self.current_text_tag = None
            self.current_text_parts = []

        if tag in {"nav", "header"} and self.nav_or_header_depth:
            self.nav_or_header_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return

        if self._in_ld_json:
            self.ld_json_parts.append(data)
            return

        text = unescape(data).strip()
        if not text:
            return

        self.text_parts.append(text)

        if self.in_title:
            self.title_parts.append(text)

        if self.current_link:
            parts = self.current_link["parts"]
            assert isinstance(parts, list)
            parts.append(text)

        if self.current_text_tag:
            self.current_text_parts.append(text)

    def page(self) -> ParsedPage:
        title = normalize_space(" ".join(self.title_parts)) or None
        return ParsedPage(
            url=self.url,
            text=normalize_space(" ".join(self.text_parts)),
            links=self.links,
            title=title,
            meta=self.meta,
            elements=self.elements,
            text_parts=self.text_parts,
            ld_json=self.ld_json_parts,
        )



def normalize_url(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    if not parsed.scheme:
        return f"https://{raw_url}"
    return raw_url


def candidate_urls(raw_url: str) -> list[str]:
    normalized = normalize_url(raw_url)
    parsed = urlparse(normalized)
    if parsed.scheme != "https":
        return [normalized]
    return [normalized, parsed._replace(scheme="http").geturl()]


def fetch_page(url: str, timeout: int = 15) -> ParsedPage:
    request = Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        final_url = response.geturl()
        charset = response.headers.get_content_charset() or "utf-8"
        html = response.read().decode(charset, errors="replace")

    return parse_html(html, final_url)


def parse_html(html: str, url: str) -> ParsedPage:
    parser = HeuristicHTMLParser(url)
    parser.feed(html)
    parser.close()
    return parser.page()


def extract_emails(page: ParsedPage) -> list[str]:
    text = page.text
    text = re.sub(r"\s*\[\s*at\s*\]\s*", "@", text, flags=re.I)
    text = re.sub(r"\s*\(\s*at\s*\)\s*", "@", text, flags=re.I)
    text = re.sub(r"\s+at\s+", "@", text, flags=re.I)
    text = re.sub(r"\s*\[\s*dot\s*\]\s*", ".", text, flags=re.I)
    text = re.sub(r"\s*\(\s*dot\s*\)\s*", ".", text, flags=re.I)
    text = re.sub(r"\s+dot\s+", ".", text, flags=re.I)

    hrefs = " ".join(link.href for link in page.links)
    emails = set(EMAIL_PATTERN.findall(f"{text} {hrefs}"))
    return sorted(clean_email(email) for email in emails if clean_email(email))



def clean_email(email: str) -> str:
    return email.removeprefix("mailto:").strip(" .,:;").lower()


def extract_company_name(page: ParsedPage) -> str | None:
    if page.meta.get("og:site_name"):
        return clean_company_name(page.meta["og:site_name"])

    if page.meta.get("application-name"):
        return clean_company_name(page.meta["application-name"])

    if page.title:
        return clean_company_name(page.title)

    for element in page.elements:
        if element.tag == "h1":
            return clean_company_name(element.text)

    host = urlparse(page.url).netloc.replace("www.", "")
    return host.split(".")[0].replace("-", " ").title() if host else None


def clean_company_name(name: str) -> str:
    cleaned = normalize_space(name)
    for separator in (" | ", " - ", " :: "):
        if separator in cleaned:
            cleaned = cleaned.split(separator)[0].strip()
    return cleaned


def same_site(base_url: str, target_url: str) -> bool:
    base_host = urlparse(base_url).netloc.lower().removeprefix("www.")
    target_host = urlparse(target_url).netloc.lower().removeprefix("www.")
    return base_host == target_host


def find_contact_links(page: ParsedPage) -> list[str]:
    links: list[str] = []
    for link in page.links:
        joined = urljoin(page.url, link.href.strip())
        haystack = f"{link.text} {link.href}".lower()
        if any(word in haystack for word in CONTACT_WORDS) and same_site(page.url, joined):
            links.append(joined)
    return unique_in_order(links)


def extract_services(page: ParsedPage) -> list[str]:
    candidates: list[str] = []
    candidates.extend(service_like_nav_labels(page))
    candidates.extend(service_section_labels(page))
    candidates.extend(service_like_headings(page))
    raw_services = unique_in_order(
        label
        for label in (normalize_label(candidate) for candidate in candidates)
        if label and is_likely_service(label)
    )
    return categorize_services(raw_services)


def service_like_nav_labels(page: ParsedPage) -> Iterable[str]:
    for link in page.links:
        haystack = f"{link.text} {link.href}".lower()
        if not link.in_nav_or_header:
            continue
        if any(word in haystack for word in SERVICE_WORDS) or is_service_hint(link.text):
            yield link.text


def service_section_labels(page: ParsedPage) -> Iterable[str]:
    in_service_section = False
    for element in page.elements:
        text_lower = element.text.lower()

        if element.tag in {"h1", "h2", "h3", "h4"} and any(
            word in text_lower for word in SERVICE_WORDS
        ):
            in_service_section = True
            continue

        if in_service_section and element.tag in {"h1", "h2"}:
            in_service_section = False

        if in_service_section and element.tag in {"h3", "h4", "li"}:
            yield element.text


def service_like_headings(page: ParsedPage) -> Iterable[str]:
    for element in page.elements:
        if element.tag not in {"h2", "h3", "h4"}:
            continue
        if is_service_hint(element.text) and _looks_like_service_noun(element.text):
            yield element.text


_HINT_PATTERNS = [
    re.compile(r'\b' + re.escape(word) + r'\b', re.IGNORECASE)
    for word in SERVICE_HINT_WORDS
]


def _looks_like_service_noun(label: str) -> bool:
    """Return True if the heading reads like a service name, not a slogan or CTA."""
    stripped = label.strip()
    if '?' in stripped:
        return False
    if re.match(r"^(Ready|Get started|Let's|Discover|Explore|Start your|Learn more|Find out)", stripped, re.IGNORECASE):
        return False
    return True


def is_service_hint(label: str) -> bool:
    lowered = label.lower()
    if lowered in SKIP_SERVICE_LABELS:
        return False
    return any(pattern.search(label) for pattern in _HINT_PATTERNS)


def normalize_label(label: str) -> str:
    label = re.sub(r"\s+", " ", label).strip(" -:|")
    label = re.sub(r"\b(Learn More|Read More|View More|More)\b", "", label, flags=re.I)
    return re.sub(r"\s+", " ", label).strip(" -:|")


def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def is_likely_service(label: str) -> bool:
    lowered = label.lower()
    if lowered in SKIP_SERVICE_LABELS:
        return False
    if any(phrase in lowered for phrase in SERVICE_NOISE_PHRASES):
        return False
    if "copyright" in lowered or "(c)" in lowered or "©" in label:
        return False
    if len(label) < 3 or len(label) > 80:
        return False
    if EMAIL_PATTERN.search(label):
        return False
    return bool(re.search(r"[A-Za-z]{3,}", label))


def categorize_services(services: Iterable[str]) -> list[str]:
    categorized: set[str] = set()
    uncategorized: list[str] = []

    for service in services:
        categories = service_categories(service)
        if categories:
            categorized.update(categories)
        else:
            uncategorized.append(service)

    ordered_categories = [
        category
        for category, _keywords in SERVICE_CATEGORY_RULES
        if category in categorized
    ]
    return unique_in_order([*ordered_categories, *uncategorized])


def service_categories(service: str) -> list[str]:
    lowered = service.lower()
    matches: list[str] = []
    for category, keywords in SERVICE_CATEGORY_RULES:
        if any(keyword in lowered for keyword in keywords):
            matches.append(category)
    return matches


def unique_in_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    results: list[str] = []
    for item in items:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            results.append(item)
    return results


def fetch_homepage(raw_url: str) -> ParsedPage:
    last_error: Exception | None = None
    for url in candidate_urls(raw_url):
        try:
            return fetch_page(url)
        except (HTTPError, OSError, URLError) as error:
            last_error = error

    if last_error:
        raise last_error
    raise ValueError("No URL was provided.")


def scrape_company(
    url: str,
    include_contact_pages: bool = True,
    country: str | None = None,
) -> dict[str, object]:
    home = fetch_homepage(url)
    contact_links = find_contact_links(home)

    emails = extract_emails(home)
    services = extract_services(home)
    # Scored phone entries: (phone, from_tel, on_contact, from_structured).
    # Contact-page numbers are flagged so ranking prefers them over
    # homepage-only numbers.
    phone_entries = [(p, ft, False, fs) for p, ft, fs in _extract_phones_scored(home, country)]
    location = extract_location(home)
    # A caller-supplied country hint wins; otherwise derive one from the page
    # location so phone validation/normalization matches the region.
    if not country:
        country = _country_code(location)
    socials = extract_socials(home)

    if include_contact_pages:
        for contact_url in contact_links[:3]:
            try:
                contact_page = fetch_page(contact_url)
            except (OSError, URLError):
                continue
            emails.extend(extract_emails(contact_page))
            services.extend(extract_services(contact_page))
            phone_entries.extend(
                (p, ft, True, fs) for p, ft, fs in _extract_phones_scored(contact_page, country)
            )
            
            contact_socials = extract_socials(contact_page)
            for k, v in contact_socials.items():
                if k not in socials or not socials[k]:
                    socials[k] = v
            
            if not location:
                location = extract_location(contact_page)

    # -- Multi-source email fallback ----------------------------------------------------
    # If no email was found on the website, try the Facebook page, then LinkedIn.
    if not emails:
        fb_email = extract_email_from_facebook(socials.get("facebook", ""))
        if fb_email:
            emails.append(fb_email)

    if not emails:
        li_email = extract_email_from_linkedin(socials.get("linkedin", ""))
        if li_email:
            emails.append(li_email)

    unique_emails = unique_in_order(emails)
    unique_services = unique_in_order(services)
    # Export at most the two highest-quality numbers for cleaner lead sheets.
    unique_phones = rank_phones(phone_entries, limit=2, country=country)

    social_values = [v for v in socials.values() if v]
    all_socials_str = ", ".join(social_values)

    return {
        "company_name": extract_company_name(home),
        "email": unique_emails,
        "services": unique_services,
        "phone": unique_phones,
        "location": location or "",
        "linkedin": socials.get("linkedin", ""),
        "facebook": socials.get("facebook", ""),
        "instagram": socials.get("instagram", ""),
        "twitter": socials.get("twitter", ""),
        "youtube": socials.get("youtube", ""),
        "tiktok": socials.get("tiktok", ""),
        "all_socials": all_socials_str,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }





# -- New: BS4 + requests email extraction and Google Sheets pipeline ---

EMAIL_BS4_PATTERN = re.compile(
    r"[a-zA-Z0-9_.-]+@[a-zA-Z0-9_.-]+[.][a-zA-Z0-9_]+", re.IGNORECASE
)


def _normalize_obfuscated_emails(text: str) -> str:
    """Replace common email obfuscation patterns with normal @ and . characters."""
    text = re.sub(r"\s*\[\s*at\s*\]\s*", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\(\s*at\s*\)\s*", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+at\s+", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\[\s*dot\s*\]\s*", ".", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\(\s*dot\s*\)\s*", ".", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+dot\s+", ".", text, flags=re.IGNORECASE)
    return text


def _first_email_from_html(html: str) -> str | None:
    """Return the first valid email address found in HTML text, or None."""
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(separator=" ")
    text = _normalize_obfuscated_emails(text)
    matches = EMAIL_BS4_PATTERN.findall(text)
    for match in matches:
        email = match.lower().strip().rstrip(".,;")
        if email:
            return email
    return None


def _normalize_facebook_url(raw_url: str) -> str | None:
    """Clean a Facebook URL and return its /about variant, or None if invalid."""
    if not raw_url:
        return None
    url = raw_url.strip().rstrip("/")
    # Strip query parameters and fragments
    parsed = urlparse(url)
    clean = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    # Build the about-page URL
    about = clean.rstrip("/") + "/about"
    return about


def extract_email_from_facebook(facebook_url: str) -> str | None:
    """Try to extract an email address from a Facebook business page About section.

    Fetches ``{facebook_url}/about`` using ``requests`` + BeautifulSoup and
    looks for email addresses with ``EMAIL_BS4_PATTERN``.

    Facebook's public business pages (not profiles) render enough HTML without
    JavaScript for the About tab to contain contact info.  If the page redirects
    to a login wall, returns ``None``.

    Parameters
    ----------
    facebook_url:
        The full Facebook page URL, e.g. ``https://www.facebook.com/businessname``.

    Returns
    -------
    str | None
        The first email address found, or ``None``.
    """
    about_url = _normalize_facebook_url(facebook_url)
    if not about_url:
        return None

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml",
    }

    try:
        response = requests.get(about_url, headers=headers, timeout=10, allow_redirects=True)
        response.raise_for_status()
    except requests.exceptions.RequestException:
        return None

    # Facebook redirects unauthenticated visitors to a login page — detect it.
    if "login" in response.url.lower():
        return None

    return _first_email_from_html(response.text)


def extract_email_from_linkedin(linkedin_url: str) -> str | None:
    """Try to extract an email address from a LinkedIn company page.

    Fetches ``{linkedin_url}/about`` using ``requests`` + BeautifulSoup and
    looks for email addresses with ``EMAIL_BS4_PATTERN``.

    Many LinkedIn company pages render contact info in the page meta / JSON-LD
    that is visible without JavaScript.  If the page redirects to a login wall,
    returns ``None``.

    Parameters
    ----------
    linkedin_url:
        The full LinkedIn company URL, e.g. ``https://www.linkedin.com/company/name``.

    Returns
    -------
    str | None
        The first email address found, or ``None``.
    """
    if not linkedin_url:
        return None

    url = linkedin_url.strip().rstrip("/")
    # Try the main page first, then /about
    for candidate in (url, url + "/about"):
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
            "Accept": "text/html,application/xhtml+xml",
        }
        try:
            response = requests.get(candidate, headers=headers, timeout=10, allow_redirects=True)
            response.raise_for_status()
        except requests.exceptions.RequestException:
            continue

        # LinkedIn also redirects to a login wall.
        if "login" in response.url.lower() or "authwall" in response.url.lower():
            continue

        email = _first_email_from_html(response.text)
        if email:
            return email

    return None


def extract_emails_with_bs4(url: str, timeout: int = 15) -> list[str]:
    """Visit a website and extract email addresses using BeautifulSoup4 + requests.

    Uses the exact regex: r'[\\w.-]+@[\\w.-]+\\.\\w+'
    Handles sites that block requests, missing emails, and missing websites.

    Returns
    -------
    list[str]
        Sorted list of unique, normalized email addresses.
        Empty list if the site blocks requests, the URL is empty, or no emails
        are found.
    """
    if not url:
        return []

    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        response = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        response.raise_for_status()
    except (requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.HTTPError,
            requests.exceptions.TooManyRedirects,
            requests.exceptions.RequestException):
        # Site blocks requests or is unreachable
        return []

    soup = BeautifulSoup(response.text, "html.parser")

    # Extract emails from mailto: links
    mailto_links = soup.find_all("a", href=re.compile(r"^mailto:", re.IGNORECASE))
    mailto_emails: set[str] = set()
    for link in mailto_links:
        href = link.get("href", "")
        email = href.removeprefix("mailto:").strip().lower()
        if email and "@" in email:
            mailto_emails.add(email)

    # Extract emails from visible text using the specified regex
    text = soup.get_text(separator=" ")
    text = re.sub(r"\s*\[\s*at\s*\]\s*", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\(\s*at\s*\)\s*", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+at\s+", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\[\s*dot\s*\]\s*", ".", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*\(\s*dot\s*\)\s*", ".", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+dot\s+", ".", text, flags=re.IGNORECASE)

    found_emails = EMAIL_BS4_PATTERN.findall(text)

    # Combine, deduplicate, and normalize
    all_emails = set(found_emails) | mailto_emails
    valid_emails = [
        email.lower().strip().rstrip(".,;")
        for email in all_emails
        if "@" in email
    ]

    return sorted(set(valid_emails))


def process_businesses(
    businesses: list[dict[str, str]],
    credentials_path: str,
    spreadsheet_id: str,
    sheet_name: str = "Sheet1",
) -> list[dict]:
    """Visit each business website, extract emails, and write results to Google Sheets.

    Handles missing websites, missing emails, and sites that block requests.

    When the website yields no email, falls back to the Facebook About page
    (if ``facebook_url`` is provided in the business dict) and then the
    LinkedIn company page (if ``linkedin_url`` is provided).

    Parameters
    ----------
    businesses:
        List of dicts with keys: business_name, rating, website,
        and optionally facebook_url, linkedin_url.
    credentials_path:
        Path to the service account JSON key file.
    spreadsheet_id:
        The Google Sheets document ID (found in the URL).
    sheet_name:
        Name of the worksheet tab to write to.

    Returns
    -------
    list[dict]
        Enriched results with keys: business_name, rating, website, email,
        email_source.
    """
    from sheets import write_results_to_sheet

    results: list[dict] = []
    for business in businesses:
        website = business.get("website", "").strip()
        email_source = "not found"

        # Handle missing websites
        if not website:
            results.append({
                "business_name": business.get("business_name", ""),
                "rating": business.get("rating", ""),
                "website": website,
                "email": "N/A",
                "email_source": "no website",
            })
            continue

        # Step 1 — try the website itself
        found_emails = extract_emails_with_bs4(website)

        # Step 2 — try the /contact page
        if not found_emails:
            try:
                contact_url = urljoin(website, "/contact")
                found_emails = extract_emails_with_bs4(contact_url)
            except Exception:
                pass

        # Step 3 — try Facebook About page
        if not found_emails:
            fb_url = business.get("facebook_url", "").strip()
            if fb_url:
                fb_email = extract_email_from_facebook(fb_url)
                if fb_email:
                    found_emails = [fb_email]
                    email_source = "facebook"

        # Step 4 — try LinkedIn company page
        if not found_emails:
            li_url = business.get("linkedin_url", "").strip()
            if li_url:
                li_email = extract_email_from_linkedin(li_url)
                if li_email:
                    found_emails = [li_email]
                    email_source = "linkedin"

        if found_emails and email_source == "not found":
            email_source = "website"

        results.append({
            "business_name": business.get("business_name", ""),
            "rating": business.get("rating", ""),
            "website": website,
            "email": found_emails[0] if found_emails else "N/A",
            "email_source": email_source,
        })

    write_results_to_sheet(
        credentials_path=credentials_path,
        spreadsheet_id=spreadsheet_id,
        results=results,
        sheet_name=sheet_name,
    )

    return results

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract company name, visible emails, and likely services from a website."
    )
    parser.add_argument("url", help="Website URL, for example https://example.com")
    parser.add_argument(
        "--homepage-only",
        action="store_true",
        help="Do not follow contact page links.",
    )
    args = parser.parse_args()

    try:
        result = scrape_company(args.url, include_contact_pages=not args.homepage_only)
    except HTTPError as error:
        result = {
            "company_name": None,
            "email": [],
            "services": [],
            "error": f"HTTP {error.code}: {error.reason}",
        }
    except (OSError, URLError, ValueError) as error:
        result = {
            "company_name": None,
            "email": [],
            "services": [],
            "error": str(error),
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
