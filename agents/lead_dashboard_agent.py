from pathlib import Path
import csv
import sys
import json

# Allow LeadBot to read newer exports with very large scraped fields.
# Without this, CSV reads can fail with: field larger than field limit (131072).
csv.field_size_limit(sys.maxsize)
import html
from agents.lead_query_tracking_agent import normalize_query_tracking
from agents.lead_confidence_agent import calculate_contact_confidence
from urllib.parse import quote
from agents.lead_email_cleaner_agent import clean_email_field
from app import seo_meta


EXPORT_DIR = Path("exports")

MARKET_REQUIRED_MESSAGE = "Enter a city, state, or ZIP code."


def is_valid_market(value):
    """
    True if value is non-blank after stripping whitespace.

    No format/geocoding validation is applied here on purpose -- the
    existing search flow already accepts free-text city/state or ZIP input
    (e.g. "Albany, NY", "10001", "Hoboken, NJ 07030") by passing it straight
    through as a query/location string, so presence is the only thing that
    needs to be enforced client- and server-side.
    """
    return bool(str(value or "").strip())




# === LEADBOT CLEAN EXPORT DISPLAY NAME START ===
def leadbot_clean_export_display_name(name):
    import re

    display = str(name or "")
    display = display.replace("leads___", "leads_general_search_")
    display = display.replace("leads__", "leads_general_")
    display = display.replace("_manual_", "_")
    display = re.sub(r"_+", "_", display)
    display = display.replace("leads_", "")
    display = display.replace("_", " ")
    return display
# === LEADBOT CLEAN EXPORT DISPLAY NAME END ===

def exports_dir():
    EXPORT_DIR.mkdir(exist_ok=True)
    return EXPORT_DIR


# === LEADBOT EXPORT OWNER VISIBILITY START ===
def _leadbot_user_role(user):
    if isinstance(user, dict):
        return str(user.get("role") or "").strip().lower()
    return str(getattr(user, "role", "") or "").strip().lower()


def _leadbot_user_keys(user):
    keys = set()
    if not user:
        return keys

    if isinstance(user, dict):
        values = [user.get("username"), user.get("email"), user.get("id"), user.get("user_id")]
    else:
        values = [
            getattr(user, "username", None),
            getattr(user, "email", None),
            getattr(user, "id", None),
            getattr(user, "user_id", None),
        ]

    for value in values:
        clean = str(value or "").strip().lower()
        if clean:
            keys.add(clean)

    return keys


def _leadbot_collect_owner_values(value):
    out = set()

    if isinstance(value, dict):
        for key, item in value.items():
            k = str(key or "").strip().lower()
            if k in {"owner", "owner_email", "owner_username", "username", "email", "user", "user_id", "created_by", "created_by_email"}:
                clean = str(item or "").strip().lower()
                if clean:
                    out.add(clean)
            out |= _leadbot_collect_owner_values(item)

    elif isinstance(value, (list, tuple, set)):
        for item in value:
            out |= _leadbot_collect_owner_values(item)

    else:
        clean = str(value or "").strip().lower()
        if clean and ("@" in clean or clean.isdigit()):
            out.add(clean)

    return out


def _leadbot_export_owner_values(filename):
    import json
    import re
    from pathlib import Path

    name = Path(str(filename or "")).name
    out = set()

    candidate_names = [name]

    # Link base/enriched siblings:
    # leads_x.csv -> leads_x_enriched.csv or leads_x_enriched_YYYYMMDD_HHMMSS.csv
    # leads_x_enriched.csv -> leads_x.csv
    if name.endswith(".csv"):
        if "_enriched" in name:
            base_name = re.sub(r"_enriched(?:_\d{8}_\d{6})?\.csv$", ".csv", name)
            if base_name and base_name not in candidate_names:
                candidate_names.append(base_name)
        else:
            stem = name[:-4]
            candidate_names.append(f"{stem}_enriched.csv")
            try:
                for p in Path("exports").glob(f"{stem}_enriched*.csv"):
                    if p.name not in candidate_names:
                        candidate_names.append(p.name)
            except Exception:
                pass

    owner_map_path = Path("data/leadbot_export_owners.json")
    try:
        if owner_map_path.exists():
            data = json.loads(owner_map_path.read_text(encoding="utf-8") or "{}")
            if isinstance(data, dict):
                for candidate in candidate_names:
                    if candidate in data:
                        out |= _leadbot_collect_owner_values(data.get(candidate))
    except Exception:
        pass

    for candidate in candidate_names:
        sidecar = Path("exports") / f"{candidate}.owner.json"
        try:
            if sidecar.exists():
                data = json.loads(sidecar.read_text(encoding="utf-8") or "{}")
                out |= _leadbot_collect_owner_values(data)
        except Exception:
            pass

    return out


def _leadbot_export_exact_owner_values(filename):
    """Return ownership values recorded for exactly one export filename."""
    import json

    name = Path(str(filename or "")).name
    out = set()
    if not name:
        return out

    owner_map_path = Path("data/leadbot_export_owners.json")
    try:
        if owner_map_path.exists():
            data = json.loads(owner_map_path.read_text(encoding="utf-8") or "{}")
            if isinstance(data, dict) and name in data:
                out |= _leadbot_collect_owner_values(data.get(name))
    except Exception:
        pass

    sidecar = Path("exports") / f"{name}.owner.json"
    try:
        if sidecar.exists():
            out |= _leadbot_collect_owner_values(
                json.loads(sidecar.read_text(encoding="utf-8") or "{}")
            )
    except Exception:
        pass

    return out


def _leadbot_exact_export_owned_by_user(path, current_user=None):
    """Strict per-file ownership check used by destructive operations."""
    if not current_user:
        return False
    if _leadbot_user_role(current_user) == "admin":
        return True
    user_keys = _leadbot_user_keys(current_user)
    owner_values = _leadbot_export_exact_owner_values(Path(path).name)
    return bool(user_keys and owner_values and user_keys & owner_values)


def record_export_owner(filename, owner_email="", owner_username="", is_partial=False):
    """
    Write the export-ownership record for a completed scan, using the same
    data/leadbot_export_owners.json format already read by
    _leadbot_export_owner_values()/_leadbot_export_visible_to_user() (and
    written by app.main.leadbot_mark_export_owner() for HTTP-driven export
    paths). Takes explicit owner identity instead of an HTTP request so it
    can be called from a background thread (e.g. a live scan job) that has
    no request object.

    is_partial: whether this export was produced by a scan where at least
    one query variant succeeded and at least one other genuinely failed at
    the provider (agents.lead_live_job_agent.run_job()'s partial-results
    handling). Stored here rather than in a new file/system, since this is
    already the one existing per-export metadata record. Read back by
    _leadbot_export_is_partial(). Defaults to False, so this call only ever
    marks an export partial when the caller explicitly says so -- it never
    needs to be threaded through the many existing non-partial call sites.
    """
    import json
    from datetime import datetime

    filename = str(filename or "").strip()
    if not filename:
        return False

    email = str(owner_email or "").strip()
    username = str(owner_username or "").strip()

    if not email and not username:
        return False

    try:
        owner_dir = Path("data")
        owner_dir.mkdir(parents=True, exist_ok=True)
        owner_file = owner_dir / "leadbot_export_owners.json"

        if owner_file.exists():
            try:
                data = json.loads(owner_file.read_text(encoding="utf-8") or "{}")
            except Exception:
                data = {}
        else:
            data = {}

        data[filename] = {
            "email": email,
            "owner_username": username,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "partial": bool(is_partial),
        }

        owner_file.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        return True
    except Exception as exc:
        print(f"LEADBOT EXPORT OWNER RECORD ERROR: {exc}", flush=True)
        return False


def _leadbot_export_is_partial(filename):
    """True only if this export's ownership record explicitly says
    partial=true. Any export with no record at all, an unreadable record,
    or an older record predating this field defaults to False -- existing
    complete exports are never relabeled."""
    import json

    name = Path(str(filename or "")).name
    if not name:
        return False

    owner_map_path = Path("data/leadbot_export_owners.json")
    try:
        if not owner_map_path.exists():
            return False
        data = json.loads(owner_map_path.read_text(encoding="utf-8") or "{}")
        if not isinstance(data, dict):
            return False
        entry = data.get(name)
        if not isinstance(entry, dict):
            return False
        return bool(entry.get("partial", False))
    except Exception:
        return False


def _leadbot_export_visible_to_user(path, current_user=None):
    if not current_user:
        return False

    if _leadbot_user_role(current_user) == "admin":
        return True

    user_keys = _leadbot_user_keys(current_user)
    if not user_keys:
        return False

    # Visibility is intentionally exact per file. Base/enriched exports may
    # share a display group, but one file's ownership must never grant access
    # to a differently owned sibling.
    owner_values = _leadbot_export_exact_owner_values(Path(path).name)

    # Important privacy rule:
    # Standard users do NOT see legacy/unowned exports.
    if not owner_values:
        return False

    return bool(user_keys & owner_values)


def latest_csvs(current_user=None):
    """
    Return recent export CSVs visible to this user.

    Admin sees all exports.
    Standard users see only exports owned by them.
    Legacy/unowned exports are hidden from standard users.
    """
    import re

    files = sorted(
        exports_dir().glob("*.csv"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    files = [
        p for p in files
        if _leadbot_export_visible_to_user(p, current_user=current_user)
    ]

    chosen = {}
    ordered = []

    for path in files:
        stem = path.stem
        key = re.sub(r"_enriched_\d{8}_\d{6}$", "", stem)

        if key not in chosen:
            chosen[key] = path
            ordered.append(path)

    return ordered
# === LEADBOT EXPORT OWNER VISIBILITY END ===


def safe_export_file(filename):
    export_dir = exports_dir().resolve()
    candidate = (export_dir / Path(filename).name).resolve()

    if export_dir not in candidate.parents:
        return None

    if not candidate.exists() or candidate.suffix.lower() != ".csv":
        return None

    return candidate


def read_csv_rows(path, limit=100):
    if not path or not path.exists():
        return []

    rows = []

    try:
        with path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for i, row in enumerate(reader):
                if i >= limit:
                    break
                rows.append(normalize_query_tracking(row, selected_name=path.name))
    except Exception:
        return []

    return rows


def get_value(row, *keys):
    for key in keys:
        value = row.get(key)
        if value:
            return str(value)
    return ""


LEADBOT_WHY_NOTE_FALLBACK_LINE = "Found during this Lead Finder scan."
LEADBOT_WHY_NOTE_NO_CONTACT_LINE = "No direct contact details were found yet."
LEADBOT_WHY_NOTE_META_MISSING_LINE = "Meta description is missing."
LEADBOT_WHY_NOTE_TITLE_MISSING_LINE = "Page title information is missing."
LEADBOT_WHY_NOTE_TITLE_META_PRESENT_LINE = "Title and meta description are both present."
LEADBOT_WHY_NOTE_PHONE_ONLY_LINE = "Phone found, but no email was located."
LEADBOT_WHY_NOTE_EMAIL_ONLY_LINE = "Email found, but no phone number was located."
LEADBOT_WHY_NOTE_BOTH_CONTACT_LINE = "Phone and email are available for outreach."
LEADBOT_WHY_NOTE_ADDRESS_LINE = "A verified business address is available to help confirm the prospect."
LEADBOT_WHY_NOTE_CONTACT_PAGE_LINE = "A contact page was found for further review."
LEADBOT_WHY_NOTE_REVIEW_FALLBACK_LINE = "Review the website to confirm fit before outreach."

_LEADBOT_WHY_NOTE_BAD_VALUES = {"", "none", "null", "nan", "undefined", "unknown", "n/a", "manual", "not found", "?"}


def _leadbot_why_note_clean(value):
    value = str(value or "").strip()
    if value.lower() in _LEADBOT_WHY_NOTE_BAD_VALUES:
        return ""
    return value


def _leadbot_why_note_position(value):
    value = _leadbot_why_note_clean(value)
    if not value.isdigit() or int(value) <= 0:
        return ""
    return value


def leadbot_why_note_lines(
    keyword,
    market,
    serp_position,
    has_phone,
    has_email,
    meta_description_missing,
    page_title_missing,
    has_address,
    has_contact_page,
):
    """
    Builds the four short "Why this lead" body lines from data already
    verified elsewhere on the row/job -- never invents, scores, or
    fabricates a position/value. Falls back to a safe generic line
    rather than ever showing a blank/None/malformed keyword, market, or
    SERP position.

    Each line has a distinct category: search context, contactability,
    website/search data, and business verification or next review step.
    """
    keyword_clean = _leadbot_why_note_clean(keyword)
    market_clean = _leadbot_why_note_clean(market)
    position_clean = _leadbot_why_note_position(serp_position)

    if keyword_clean and market_clean and position_clean:
        line1 = f'Found for "{keyword_clean}" in {market_clean} at position {position_clean}.'
    elif keyword_clean and market_clean:
        line1 = f'Found in your "{keyword_clean}" search for {market_clean}.'
    else:
        line1 = LEADBOT_WHY_NOTE_FALLBACK_LINE

    if has_phone and has_email:
        line2 = LEADBOT_WHY_NOTE_BOTH_CONTACT_LINE
    elif has_phone:
        line2 = LEADBOT_WHY_NOTE_PHONE_ONLY_LINE
    elif has_email:
        line2 = LEADBOT_WHY_NOTE_EMAIL_ONLY_LINE
    else:
        line2 = LEADBOT_WHY_NOTE_NO_CONTACT_LINE

    if meta_description_missing:
        line3 = LEADBOT_WHY_NOTE_META_MISSING_LINE
    elif page_title_missing:
        line3 = LEADBOT_WHY_NOTE_TITLE_MISSING_LINE
    else:
        line3 = LEADBOT_WHY_NOTE_TITLE_META_PRESENT_LINE

    if has_address:
        line4 = LEADBOT_WHY_NOTE_ADDRESS_LINE
    elif has_contact_page:
        line4 = LEADBOT_WHY_NOTE_CONTACT_PAGE_LINE
    else:
        line4 = LEADBOT_WHY_NOTE_REVIEW_FALLBACK_LINE

    return line1, line2, line3, line4


def clean_seo_snapshot_title(value):
    """
    Display cleanup only.

    DataForSEO/SERP titles can sometimes contain phrases like:
    "Pearl's Bagels - There is no meta description"

    That phrase is not a page title. Keep the business/title part only.
    """
    import re as _re

    value = str(value or "").strip()
    value = _re.sub(r"\s+", " ", value).strip()

    patterns = [
        r"\s+[-–—]\s+there is no meta description\.?$",
        r"\s+[-–—]\s+no meta description\.?$",
        r"\s+[-–—]\s+missing meta description\.?$",
    ]

    for pattern in patterns:
        value = _re.sub(pattern, "", value, flags=_re.I).strip()

    return value


def is_missing_meta_description(value):
    import re as _re

    value = str(value or "").strip()
    if not value:
        return True

    normalized = _re.sub(r"\s+", " ", value).strip().lower()

    return normalized in {
        "no meta description",
        "there is no meta description",
        "missing meta description",
        "meta description missing",
        "none",
        "null",
        "nan",
        "not found",
    }


def link_html(url):
    safe = html.escape(url or "")
    if url and url.startswith(("http://", "https://")):
        return f'<a href="{safe}" target="_blank" rel="noopener">{safe}</a>'
    return safe or "Not found"


def export_display_label(path):
    """
    Show a human-friendly export label using CSV data when available.
    The href still uses the real filename.
    """
    import re

    rows = read_csv_rows(path, limit=1)
    row = rows[0] if rows else {}

    industry = get_value(row, "industry", "service", "service_keyword", "keyword")
    market = get_value(row, "market", "location", "city", "state", "region")
    parts = []
    if industry:
        parts.append(industry.replace("_", " ").title())
    if market:
        market_label = market.replace("_", " ").title()
        market_label = re.sub(
            r",\s*([A-Za-z]{2})(?=\s|$)",
            lambda match: f", {match.group(1).upper()}",
            market_label,
        )
        parts.append(market_label)

    if parts:
        return " · ".join(parts)

    # Clean ugly legacy filenames for display only.
    name = path.name
    name = name.replace("leads_", "")
    name = name.replace("_manual_lead_", "_")
    name = name.replace("_manual_", "_")
    name = name.replace("_long_island_", "_")
    name = name.replace("_", " ")
    return name


def export_created_label(path):
    """Return a compact local created/modified timestamp for an export."""
    from datetime import datetime

    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%b %-d, %Y · %-I:%M %p")
    except (OSError, ValueError):
        return ""





# === LEADBOT SEARCH SUMMARY ROW START ===
def leadbot_search_summary_row(rows, selected_name=""):
    if not rows:
        return ""

    row = rows[0] if isinstance(rows[0], dict) else {}
    row = normalize_query_tracking(row, selected_name=selected_name)

    industry = get_value(row, "industry", "service", "business_type") or "—"
    keyword = get_value(row, "base_keyword", "keyword", "service_keyword") or "—"
    market = get_value(row, "market", "location", "city", "region") or "—"

    def clean_words(value):
        import re
        value = str(value or "").replace("_", " ").replace("-", " ")
        value = re.sub(r"\.csv$", "", value, flags=re.I)
        value = re.sub(r"\b(leads|desktop|enriched)\b", " ", value, flags=re.I)
        value = re.sub(r"\s+20\d{6}\s+\d{6}\s*$", "", value)
        value = re.sub(r"\s+", " ", value).strip()
        return value

    def pretty_market(value):
        value = clean_words(value)
        if not value or value == "—":
            return value or "—"

        parts = []
        for part in value.split():
            if len(part) == 2 and part.isalpha():
                parts.append(part.upper())
            else:
                parts.append(part[:1].upper() + part[1:].lower())
        return " ".join(parts)

    def strip_market_from_keyword(keyword_value, market_value):
        import re
        kw = clean_words(keyword_value)
        mk = clean_words(market_value)

        if mk and mk != "—":
            kw = re.sub(r"\s+" + re.escape(mk) + r"$", "", kw, flags=re.I).strip()

        return kw or keyword_value or "—"

    # Main fix:
    # keyword may arrive as "cake madison wi 20260612 173024"
    # market may arrive as "madison wi"
    # final should be keyword="cake", market="Madison WI"
    market = pretty_market(market)
    keyword = strip_market_from_keyword(keyword, market)

    serp_pages = []
    for item in rows:
        if not isinstance(item, dict):
            continue

        page = get_value(item, "serp_page", "page", "page_number", "result_page", "google_page", "rank_page")
        page = str(page or "").strip()

        if page and page.lower() not in {"manual", "?", "not found", "none", "null", "nan"} and page not in serp_pages:
            serp_pages.append(page)

    def page_sort_key(value):
        try:
            return int(value)
        except Exception:
            return 9999

    serp_pages = sorted(serp_pages, key=page_sort_key)
    pages_label = " + ".join(serp_pages) if serp_pages else "—"

    return f"""
    <div class="leadbot-search-summary-row">
        <div class="leadbot-search-summary-title">Current Search</div>
        <div class="leadbot-search-summary-line">
            <span><b>Keyword</b> {html.escape(str(keyword))}</span>
            <span><b>Market</b> {html.escape(str(market))}</span>
            <span><b>Leads</b> {html.escape(str(len(rows)))}</span>
            <span><b>Pages</b> {html.escape(str(pages_label))}</span>
        </div>
    </div>
    """
# === LEADBOT SEARCH SUMMARY ROW END ===



def lead_cards(rows, selected_name="", csrf_token="", owner_key=""):
    # Per-user Block/Delete state (agents/lead_card_actions_agent.py): leads the
    # signed-in user deleted from this export, or blocked, are not rendered. The
    # hidden keys are emitted so the Live Scan page can hide its own copies too.
    hidden_keys_html = ""
    manage_enabled = bool(owner_key and selected_name and selected_name != "leadbot_master.csv")
    if owner_key and rows:
        from agents.lead_card_actions_agent import row_lead_key, visible_rows
        kept = visible_rows(rows, owner_key, selected_name)
        kept_ids = {id(r) for r in kept}
        hidden = sorted({row_lead_key(r) for r in rows if id(r) not in kept_ids} - {""})
        if hidden:
            hidden_keys_html = (
                '<div class="lead-hidden-keys" hidden data-keys="'
                + html.escape(json.dumps(hidden), quote=True) + '"></div>'
            )
        rows = kept

    if not rows:
        return hidden_keys_html + '<div class="empty">No leads found yet. Start a scan or select an export.</div>'

    cards = [hidden_keys_html] if hidden_keys_html else []

    # Google Maps exports can hold several locations of one chain sharing a
    # website; website-keyed actions (CRM/Compare) would be ambiguous there.
    maps_domain_counts = {}
    for _row in rows:
        if isinstance(_row, dict) and "website_status" in _row and get_value(_row, "domain"):
            _d = get_value(_row, "domain").lower()
            maps_domain_counts[_d] = maps_domain_counts.get(_d, 0) + 1

    for row in rows:
        title = get_value(row, "business", "title", "domain") or "Unknown Business"
        domain = get_value(row, "domain")
        website = get_value(row, "website", "url")
        phone = get_value(row, "best_phone")

        emails = get_value(row, "emails")
        if not emails:
            emails = ", ".join(
                x for x in [get_value(row, "email_1"), get_value(row, "email_2")]
                if x
            )

        emails = clean_email_field(emails)

        contact_page = get_value(row, "contact_page", "contact_page_url")

        address = (
            get_value(row, "address")
            or get_value(row, "full_address")
            or get_value(row, "business_address")
            or get_value(row, "formatted_address")
            or get_value(row, "street_address")
            or get_value(row, "place_address")
            or get_value(row, "location")
            or "Not found"
        )
        outreach = get_value(row, "outreach_status").replace("_", " ").title() or "Unknown"

        serp_page = get_value(
            row,
            "serp_page",
            "page",
            "page_number",
            "result_page",
            "google_page",
            "rank_page",
        )
        serp_pos = get_value(
            row,
            "serp_position",
            "position",
            "pos",
            "rank",
            "rank_position",
            "google_position",
            "result_position",
        )

        def real_serp_value(value):
            value = str(value or "").strip()
            if not value:
                return ""
            if value.lower() in {"manual", "?", "not found", "none", "null", "nan"}:
                return ""
            return value

        serp_page = real_serp_value(serp_page)
        serp_pos = real_serp_value(serp_pos)

        def real_serp_value(value):
            value = str(value or "").strip()
            if not value:
                return ""
            if value.lower() in {"manual", "?", "not found", "none", "null", "nan"}:
                return ""
            return value

        serp_page = real_serp_value(serp_page)
        serp_pos = real_serp_value(serp_pos)

        serp_badge_html = ""
        if serp_page and serp_pos:
            serp_badge_html = f"<span>Page {html.escape(serp_page)} · Position {html.escape(serp_pos)}</span>"

        score = get_value(row, "final_lead_score", "seo_opportunity_score", "score") or "—"
        confidence = str(calculate_contact_confidence(row))
        address = get_value(row, "address", "business_address", "street_address", "full_address", "formatted_address") or ""

        page_title_raw = get_value(row, "page_title", "meta_title")
        page_title = page_title_raw or title
        meta_description = get_value(
            row,
            "meta_description",
            "page_description",
            "meta_desc",
            "description",
            "og_description",
            "twitter_description",
        )
        h1 = get_value(row, "h1", "h1_text", "page_h1")

        # Google Maps exports (agents/lead_maps_discovery_agent.py) carry a
        # website_status column. Only a website we fetched ourselves counts as
        # verified; a business without one is labeled "No Website" and never
        # offered Compare/CRM actions (those are keyed by a verified domain).
        is_maps_row = "website_status" in row
        maps_website_status = get_value(row, "website_status") if is_maps_row else ""
        maps_website_verified = is_maps_row and get_value(row, "website_verified").lower() == "true"
        actions_domain = domain if (not is_maps_row or maps_website_verified) else ""
        if is_maps_row and maps_domain_counts.get(domain.lower(), 0) > 1:
            actions_domain = ""
        maps_category = get_value(row, "category") if is_maps_row else ""
        # Per-lead actions on a Maps export are keyed by the listing's stable
        # Google ID (agents/lead_row_identity.py), never by domain.
        from agents.lead_row_identity import row_listing_key
        listing_key = row_listing_key(row) if is_maps_row else ""
        listing_key_attr = html.escape(listing_key, quote=True)
        listing_key_input = (
            f'<input type="hidden" name="listing_key" value="{listing_key_attr}">' if listing_key else ""
        )

        why_keyword = get_value(row, "keyword")
        why_market = get_value(row, "market")
        why_line1, why_line2, why_line3, why_line4 = leadbot_why_note_lines(
            keyword=why_keyword,
            market=why_market,
            serp_position=serp_pos,
            has_phone=bool(phone),
            has_email=bool(emails),
            meta_description_missing=is_missing_meta_description(meta_description),
            page_title_missing=not bool(page_title_raw),
            has_address=bool(_leadbot_why_note_clean(address)),
            has_contact_page=bool(_leadbot_why_note_clean(contact_page)),
        )

        seo_snapshot_items = []

        if page_title:
            page_title = clean_seo_snapshot_title(page_title)
            seo_snapshot_items.append(
                '<div class="leadbot-seo-snapshot-item">'
                '<b>Site Title</b>'
                f'<p>{html.escape(page_title)}</p>'
                '</div>'
            )

        if is_missing_meta_description(meta_description):
            seo_snapshot_items.append(
                '<div class="leadbot-seo-snapshot-item leadbot-seo-snapshot-missing-item">'
                '<b>Meta Description</b>'
                '<p><span class="leadbot-missing-pill">Missing</span></p>'
                '</div>'
            )
        else:
            seo_snapshot_items.append(
                '<div class="leadbot-seo-snapshot-item">'
                '<b>Meta Description</b>'
                f'<p>{html.escape(meta_description)}</p>'
                '</div>'
            )

        if h1:
            seo_snapshot_items.append(
                '<div class="leadbot-seo-snapshot-item">'
                '<b>H1</b>'
                f'<p>{html.escape(h1)}</p>'
                '</div>'
            )

        if is_maps_row:
            if not website:
                maps_note = "No website is listed for this business, so website checks do not apply."
            elif maps_website_verified:
                maps_note = "Website verified. Page title and meta description were not checked during Google Maps discovery."
            else:
                maps_note = "Website listed on Google Maps but not verified, so website checks were skipped."
            seo_snapshot_items = [
                '<div class="leadbot-seo-snapshot-item leadbot-maps-website-note">'
                f'<p>{html.escape(maps_note)}</p>'
                '</div>'
            ]

        if seo_snapshot_items:
            seo_snapshot_html = (
                '<div class="leadbot-seo-snapshot">'
                '<strong>SEO Snapshot</strong>'
                + ''.join(seo_snapshot_items)
                + '</div>'
            )
        else:
            seo_snapshot_html = ""

        from agents.actii_integration_agent import lead_payload
        crm_payload = lead_payload(row, selected_name)
        crm_data = html.escape(json.dumps(crm_payload), quote=True)
        crm_button = ""
        if is_maps_row and selected_name and listing_key:
            # Google Maps listing: identified by place ID/CID, so it can be added
            # to the CRM with or without a website (a missing one stays missing).
            crm_button = (
                f'<button type="button" class="lead-add-crm" data-lead="{crm_data}" '
                f'data-source-file="{html.escape(selected_name, quote=True)}" '
                f'data-source-domain="{html.escape(actions_domain, quote=True)}" '
                f'data-listing-key="{listing_key_attr}">Add to CRM</button>'
            )
        elif selected_name and actions_domain and not is_maps_row:
            crm_button = (
                f'<button type="button" class="lead-add-crm" data-lead="{crm_data}" '
                f'data-source-file="{html.escape(selected_name, quote=True)}" '
                f'data-source-domain="{html.escape(domain, quote=True)}">Add to CRM</button>'
            )
        compare_link = ""
        if selected_name and actions_domain:
            from urllib.parse import urlencode as _urlencode
            compare_query = _urlencode({"source_file": selected_name, "source_domain": domain})
            compare_link = (
                f'<a class="lead-top-competitor" href="/lead-bot/compare-top-competitor?{html.escape(compare_query, quote=True)}" '
                f'data-source-file="{html.escape(selected_name, quote=True)}" '
                f'data-source-domain="{html.escape(domain, quote=True)}" '
                f'title="Pre-fills Compare with the top competitor from this saved search. No scan runs until you click Analyze.">'
                f'Compare with Top Competitor</a>'
            )

        if is_maps_row and selected_name and not actions_domain:
            # Website-dependent actions (Compare) shown disabled, with the reason,
            # when this Maps business has no single verified website.
            if not website:
                why_disabled = "Compare needs a verified website: this business has no website."
            elif not maps_website_verified:
                why_disabled = "Compare needs a verified website: the listed website could not be verified."
            else:
                why_disabled = "Compare is unavailable: several locations share this website."
            why_attr = html.escape(why_disabled, quote=True)
            if not listing_key:
                crm_button = (
                    f'<button type="button" class="lead-action-disabled" disabled aria-disabled="true" '
                    f'title="This listing has no Google place ID.">Add to CRM</button>'
                )
            compare_link = (
                f'<button type="button" class="lead-action-disabled" disabled aria-disabled="true" '
                f'title="{why_attr}">Compare with Top Competitor</button>'
                f'<small class="lead-action-disabled-why">{html.escape(why_disabled)}</small>'
            )

        from agents.lead_snapshot_agent import snapshot_html
        # Block / Delete (agents/lead_card_actions_agent.py), keyed by the
        # lead's stable identity: Maps listing ID, else the organic domain.
        manage_html = ""
        from agents.lead_card_actions_agent import row_lead_key
        lead_key = row_lead_key(row)
        if manage_enabled and lead_key:
            if is_maps_row:
                block_title = "Hide this Google Maps listing from your future scans (other locations are not affected)"
            else:
                block_title = "Hide this website from your future scans"
            manage_html = (
                '<div class="lead-card-manage" role="group" aria-label="Manage lead" '
                f'data-lead-key="{html.escape(lead_key, quote=True)}" '
                f'data-source-file="{html.escape(selected_name, quote=True)}" '
                f'data-title="{html.escape(title, quote=True)}">'
                f'<button type="button" class="lead-card-block" title="{html.escape(block_title, quote=True)}">Block</button>'
                '<button type="button" class="lead-card-delete" title="Remove this lead from these saved results">Delete</button>'
                '</div>'
            )

        if is_maps_row:
            maps_bits = ['<span class="leadbot-source-badge">Google Maps</span>']
            if maps_category:
                maps_bits.append(f'<span>{html.escape(maps_category)}</span>')
            if not website:
                maps_bits.append('<span class="leadbot-no-website-badge" style="background:#fef3c7;color:#92400e;border:1px solid #f59e0b;">No Website</span>')
            elif not maps_website_verified:
                maps_bits.append('<span class="leadbot-unverified-website-badge" style="background:#f1f5f9;color:#475569;border:1px solid #94a3b8;">Website not verified</span>')
            maps_badges_html = "".join(maps_bits)
        else:
            maps_badges_html = serp_badge_html

        cards.append(f"""
        <article class="lead-card"{(' data-listing-key="' + listing_key_attr + '"') if listing_key else ''}>
            <div class="lead-head">
                <div>
                    <h3>{html.escape(title)}</h3>
                    <p class="domain">{html.escape(domain)}</p>
                </div>
                <div class="score">{html.escape(score)}</div>
                {snapshot_html(row)}
            </div>

            <div class="badges">
                <span>{html.escape(outreach)}</span>
                {maps_badges_html}
                <span>Contact Confidence {html.escape(confidence)}</span>
                <span>Lead Score {html.escape(score)}</span>
            </div>

            <form class="lead-contact-edit-form" method="post" action="/lead-bot/save-details">
                <input type="hidden" name="filename" value="{html.escape(selected_name or '')}">
                <input type="hidden" name="domain" value="{html.escape(domain or '')}">
                {listing_key_input}

                <div class="info-grid lead-edit-grid">
                    <div>
                        <b>Phone</b>
                        <input name="phone" value="{html.escape((row.get('phone') or row.get('phones') or row.get('phone_number') or row.get('phone_numbers') or row.get('primary_phone') or row.get('telephone') or row.get('tel') or phone or ''))}" placeholder="Phone">
                    </div>
                    <div>
                        <b>Email</b>
                        <input name="email" value="{html.escape((emails or row.get('email') or row.get('emails') or ''))}" placeholder="Email">
                    </div>
                    <div>
                        <b>Website</b>
                        <input name="website" value="{html.escape(website or '')}" placeholder="Website URL">
                    </div>
                    <div>
                        <b>Contact Page</b>
                        <input name="contact_page" value="{html.escape(contact_page or '')}" placeholder="Contact page or mailto link">
                    </div>
                </div>

                <div class="leadbot-save-details-row"><button class="lead-contact-save" type="submit">Save Details</button>{crm_button}{compare_link}</div>
            </form>

            <div class="lead-address-box">
                <b>Address</b>
                <form method="post" action="/lead-bot/update-address">
                    <input type="hidden" name="filename" value="{html.escape(selected_name or '')}">
                    <input type="hidden" name="domain" value="{html.escape(domain or '')}">
                    {listing_key_input}
                    <input name="address" value="{html.escape((row.get('address') or row.get('full_address') or row.get('business_address') or row.get('formatted_address') or row.get('street_address') or row.get('mailing_address') or (address if address != 'Not found' else '') or ''))}" placeholder="Add street address, city, state, ZIP">
                    <button type="submit">Save Address</button>
                </form>
            </div>

            {seo_snapshot_html}

            <div class="leadbot-why-note">
                <b>Why this lead</b>
                <p>{html.escape(why_line1)}</p>
                <p>{html.escape(why_line2)}</p>
                <p>{html.escape(why_line3)}</p>
                <p>{html.escape(why_line4)}</p>
            </div>
            {manage_html}
        </article>
        """)

    return "".join(cards)






# === LEADBOT DATAFORSEO ADMIN UI FILTER START ===
def _leadbot_user_is_admin(current_user=None):
    if isinstance(current_user, dict):
        return str(current_user.get("role") or "").strip().lower() == "admin"
    return str(getattr(current_user, "role", "") or "").strip().lower() == "admin"


def _leadbot_remove_dataforseo_ui_for_non_admin(page, current_user=None):
    """
    Remove DataForSEO sidebar controls from rendered LeadBot HTML for non-admins.
    Backend admin checks still remain the real security control.
    """
    if _leadbot_user_is_admin(current_user):
        return page

    import re

    text = str(page or "")

    # Remove the exact official DataForSEO widget block.
    text = re.sub(
        r'\s*<!--\s*LEADBOT SINGLE DATAFORSEO BUTTON START\s*-->.*?<!--\s*LEADBOT SINGLE DATAFORSEO BUTTON END\s*-->\s*',
        '\n',
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )

    # Backup cleanup for the actual IDs/classes in the widget.
    text = re.sub(
        r'\s*<div[^>]*id="leadbotDataForSeoSingleWrap"[^>]*>.*?</div>\s*',
        '\n',
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )

    text = re.sub(
        r'\s*<button[^>]*id="leadbotDataForSeoSingleBtn"[^>]*>.*?</button>\s*',
        '\n',
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )

    text = re.sub(
        r'\s*<[^>]+class="[^"]*leadbot-dataforseo[^"]*"[^>]*>.*?</[^>]+>\s*',
        '\n',
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )

    return text
# === LEADBOT DATAFORSEO ADMIN UI FILTER END ===


# === LEADBOT ADVANCED SCAN CONTROLS ADMIN FILTER START ===
def _leadbot_remove_advanced_scan_controls_for_non_admin(page, current_user=None):
    """
    Remove the "Internal scan controls" (Limit / Per Query Limit / Max
    Queries) panel from rendered LeadBot HTML for guests and standard
    users. These fields are cosmetic only in the current UI -- the Scan
    Size preset dropdown always overwrites limit/per_query_limit/
    max_queries at submit time (see buildLiveStartFormData), and the real
    ceiling is enforced server-side regardless of what any client field
    contains (agents.lead_live_job_agent.run_job()'s clean_int() clamp for
    every user, plus agents.guest_session_agent.clamp_guest_scan_params()
    for guests). Removing the markup here is a UX simplification, not the
    security boundary -- that stays server-side and is unchanged.
    """
    if _leadbot_user_is_admin(current_user):
        return page

    import re

    text = str(page or "")

    text = re.sub(
        r'\s*<!--\s*LEADBOT ADVANCED SCAN CONTROLS START\s*-->.*?<!--\s*LEADBOT ADVANCED SCAN CONTROLS END\s*-->\s*',
        '\n',
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )

    return text
# === LEADBOT ADVANCED SCAN CONTROLS ADMIN FILTER END ===


def render_blocklist_panel(current_user=None, csrf_token=""):
    if not current_user:
        return ""

    from agents.leadbot_block_gate import (
        DEFAULT_HARD_BLOCKS,
        blocklist_owner_key,
        load_main_blocked_domains,
        load_user_blocked_domains,
    )

    token = html.escape(str(csrf_token or ""), quote=True)
    personal = sorted(load_user_blocked_domains(blocklist_owner_key(current_user)))

    def item_rows(domains, action):
        if not domains:
            return '<p class="help">No blocked domains yet.</p>'
        return '<div class="leadbot-blocklist-items">' + "".join(
            '<div class="leadbot-blocklist-item">'
            f"<span>{html.escape(domain)}</span>"
            f'<form action="{action}" method="post">'
            f'<input type="hidden" name="csrf_token" value="{token}">'
            f'<input type="hidden" name="domain" value="{html.escape(domain, quote=True)}">'
            '<button type="submit" class="leadbot-blocklist-remove">Unblock</button>'
            "</form></div>"
            for domain in domains
        ) + "</div>"

    personal_html = f"""
    <div class="leadbot-block-domains-box">
      <h2>Your Blocked Domains</h2>
      <form action="/lead-bot/blocklist/user/add" method="post">
        <input type="hidden" name="csrf_token" value="{token}">
        <label for="leadbotPersonalBlockDomain">Domain or URL</label>
        <input id="leadbotPersonalBlockDomain" name="domain" placeholder="example.com" required>
        <button type="submit" class="leadbot-secondary-btn">Block Domain</button>
      </form>
      {item_rows(personal, "/lead-bot/blocklist/user/remove")}
      <p class="help">These domains are excluded only from your future scans.</p>
    </div>
    """

    if _leadbot_user_role(current_user) != "admin":
        return personal_html

    fixed = {str(item).lower() for item in DEFAULT_HARD_BLOCKS}
    global_domains = sorted(
        domain for domain in load_main_blocked_domains() if domain not in fixed
    )
    return personal_html + f"""
    <div class="leadbot-block-domains-box leadbot-master-blocklist">
      <h2>Master Blocklist</h2>
      <form action="/lead-bot/blocklist/global/add" method="post">
        <input type="hidden" name="csrf_token" value="{token}">
        <label for="leadbotGlobalBlockDomain">Domain or URL</label>
        <input id="leadbotGlobalBlockDomain" name="domain" placeholder="example.com" required>
        <button type="submit" class="leadbot-secondary-btn">Add Global Block</button>
      </form>
      {item_rows(global_domains, "/lead-bot/blocklist/global/remove")}
      <p class="help">Master entries are excluded from every user's future scans.</p>
    </div>
    """


def render_lead_dashboard(file="", current_user=None, csrf_token=""):
    files = latest_csvs(current_user=current_user)

    selected = safe_export_file(file) if file else None
    if selected and not _leadbot_export_visible_to_user(selected, current_user=current_user):
        selected = None
        file = ""

    if not selected and files:
        selected = files[0]

    rows = read_csv_rows(selected) if selected else []

    file_links = []
    for f in files[:20]:
        active = " active" if selected and selected.name == f.name else ""
        label = export_display_label(f)
        safe_name = html.escape(f.name)
        safe_label = html.escape(label)
        created_label = html.escape(export_created_label(f))
        encoded_name = quote(f.name)
        partial_badge = (
            ' <span class="export-partial-badge" title="Some search requests for this scan could not be completed.">Partial</span>'
            if _leadbot_export_is_partial(f.name)
            else ""
        )

        file_links.append(
            f'<div class="export-file-row{active}">'
            f'<a class="file-link{active}" title="{safe_name}" href="/lead-bot?file={encoded_name}">'
            f'<span class="export-file-label">{safe_label}{partial_badge}</span>'
            f'<span class="export-file-date">{created_label}</span>'
            f'</a>'
            f'<a class="export-csv-link" title="Download CSV" href="/lead-bot/export/{encoded_name}">CSV</a>'
            f'</div>'
        )

    selected_name = selected.name if selected else "No export selected"

    download = ""
    append_button_html = ""
    if selected:
        if selected.name != "leadbot_master.csv":
            append_button_html = f'<button type="submit" name="append_to" value="{html.escape(selected.name)}">Append 8 More</button>' 
        download = (
        f'<a class="btn dark" href="/lead-bot/export/{html.escape(selected.name)}">Download CSV</a>'
    )

    page = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
__SEO_META__
__WEBAPP_JSONLD__
<style>
* { box-sizing: border-box; }
body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
    background: #eef3fb;
    color: #0f172a;
}
.container {
    max-width: 1440px;
    margin: auto;
    padding: 28px;
}
.hero {
    background: linear-gradient(135deg, #07152f, #1e3a8a);
    color: white;
    border-radius: 24px;
    padding: 30px;
    margin-bottom: 22px;
    box-shadow: 0 18px 48px rgba(15,23,42,.18);
}

.leadbot-brand {
    display: flex;
    align-items: center;
    gap: 18px;
}

.leadbot-logo-wrap {
    background: rgba(255,255,255,.08);
    border: 1px solid rgba(255,255,255,.18);
    border-radius: 16px;
    padding: 10px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
}

.leadbot-logo {
    height: 64px;
    width: auto;
    display: block;
}


.leadbot-brand {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 22px;
    flex-wrap: wrap;
}

.leadbot-brand-left {
    display: flex;
    align-items: center;
    gap: 20px;
}

.leadbot-logo-link {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 0;
    border-radius: 0;
    background: transparent;
    border: none;
    box-shadow: none;
    text-decoration: none;
}

.leadbot-logo {
    height: 72px;
    width: auto;
    display: block;
}

.leadbot-nav {
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
    align-items: center;
}

.leadbot-nav a {
    color: white;
    text-decoration: none;
    font-weight: 900;
    background: rgba(255,255,255,.14);
    border: 1px solid rgba(255,255,255,.22);
    padding: 10px 14px;
    border-radius: 999px;
}

.leadbot-nav a:hover {
    background: rgba(255,255,255,.25);
}

html {
    scroll-behavior: smooth;
}

.hero h1 {
    margin: 0 0 8px;
    font-size: 36px;
    letter-spacing: -.03em;
}
.hero p {
    margin: 0;
    opacity: .88;
}
.layout {
    display: grid;
    grid-template-columns: 340px minmax(0, 1fr);
    gap: 20px;
}
.panel {
    background: white;
    border: 1px solid #dbe4f0;
    border-radius: 20px;
    padding: 20px;
    box-shadow: 0 10px 28px rgba(15,23,42,.07);
}
.panel h2 {
    margin: 0 0 14px;
}
label {
    display: block;
    margin: 13px 0 6px;
    font-size: 12px;
    font-weight: 900;
    color: #475569;
    text-transform: uppercase;
    letter-spacing: .06em;
}
input {
    width: 100%;
    border: 1px solid #cbd5e1;
    border-radius: 12px;
    padding: 11px 12px;
    font-size: 15px;
}
.btn, button {
    display: inline-block;
    border: 0;
    border-radius: 12px;
    background: #1e3a8a;
    color: white;
    padding: 12px 15px;
    margin-top: 16px;
    font-weight: 900;
    text-decoration: none;
    cursor: pointer;
}
.btn.dark {
    background: #0f172a;
}
.help {
    color: #64748b;
    font-size: 13px;
    line-height: 1.45;
}
.leadbot-value-explanation {
    margin: 0 0 18px;
    max-width: 900px;
    color: #475569;
    font-size: 13px;
    line-height: 1.45;
}

.leadbot-education-link {
    margin: -8px auto 16px;
    text-align: center;
    font-size: 13px;
    color: #475569;
}

.leadbot-education-link a {
    color: #1e3a8a;
    font-weight: 800;
}
.leadbot-field-error {
    color: #dc2626;
    font-size: 12px;
    font-weight: 700;
    margin: -3px 0 6px;
}
.leadbot-start-scan-message {
    margin: 10px 0 0;
    padding: 10px 12px;
    border-radius: 10px;
    font-size: 13px;
    font-weight: 700;
    line-height: 1.4;
}
.leadbot-start-scan-message[data-kind="rate-limit"],
.leadbot-start-scan-message[data-kind="session-expired"] {
    color: #92400e;
    background: #fef3c7;
    border: 1px solid #fde68a;
}
.leadbot-start-scan-message[data-kind="validation"],
.leadbot-start-scan-message[data-kind="server-error"],
.leadbot-start-scan-message[data-kind="network-error"] {
    color: #991b1b;
    background: #fee2e2;
    border: 1px solid #fecaca;
}
.file-list {
    display: grid;
    gap: 8px;
    max-height: 360px;
    overflow: auto;
}
.file-link {
    display: block;
    padding: 10px;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
    background: #f8fafc;
    color: #1e3a8a;
    text-decoration: none;
    font-weight: 800;
    font-size: 13px;
    word-break: break-all;
}
.file-link.active {
    background: #eaf2ff;
    border-color: #93c5fd;
}
.results-top {
    display: flex;
    justify-content: space-between;
    gap: 16px;
    align-items: flex-start;
    margin-bottom: 16px;
}
.results-top h2 {
    margin: 0;
    font-size: 22px;
}
.leads {
    display: grid;
    gap: 16px;
}
.lead-card {
    border: 1px solid #dbe4f0;
    border-radius: 18px;
    background: white;
    padding: 20px;
    box-shadow: 0 8px 22px rgba(15,23,42,.06);
}
.lead-head {
    display: flex;
    justify-content: space-between;
    gap: 18px;
}
.lead-card h3 {
    margin: 0;
    font-size: 21px;
    line-height: 1.25;
}
.domain {
    margin: 6px 0 0;
    color: #64748b;
    font-weight: 800;
}
.score {
    min-width: 58px;
    height: 58px;
    border-radius: 999px;
    display: grid;
    place-items: center;
    background: #dcfce7;
    color: #166534;
    font-size: 19px;
    font-weight: 950;
}
.badges {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin: 16px 0;
}
.badges span {
    background: #eaf2ff;
    color: #1e3a8a;
    border: 1px solid #bfdbfe;
    padding: 7px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 900;
}
.info-grid {
    display: grid;
    grid-template-columns: 150px 230px minmax(240px, 1fr) minmax(240px, 1fr);
    gap: 12px;
}
.info-grid div {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 14px;
    padding: 12px;
    min-width: 0;
}
.info-grid b {
    display: block;
    margin-bottom: 6px;
    color: #334155;
    font-size: 12px;
    text-transform: uppercase;
    letter-spacing: .05em;
}
.info-grid p {
    margin: 0;
    overflow-wrap: anywhere;
}
.info-grid a {
    color: #1e3a8a;
    font-weight: 800;
}
.leadbot-why-note {
    margin-top: 12px;
    padding-top: 10px;
    border-top: 1px solid #e2e8f0;
}
.leadbot-why-note b {
    display: block;
    margin-bottom: 3px;
    font-size: 12px;
    font-weight: 800;
    color: #64748b;
}
.leadbot-why-note p {
    margin: 0;
    font-size: 13px;
    line-height: 1.4;
    color: #475569;
}
.empty {
    padding: 28px;
    border: 1px dashed #cbd5e1;
    background: #f8fafc;
    border-radius: 14px;
    color: #64748b;
}
@media (max-width: 1100px) {
    .layout { grid-template-columns: 1fr; }
    .info-grid { grid-template-columns: 1fr 1fr; }
}
@media (max-width: 720px) {
    .lead-head { flex-direction: column; }
    .info-grid { grid-template-columns: 1fr; }
}

.leadbot-logo-link {
    display: inline-flex !important;
    align-items: center !important;
    gap: 10px !important;
    padding: 0 !important;
    border: none !important;
    background: transparent !important;
    box-shadow: none !important;
    text-decoration: none !important;
}

.leadbot-logo-icon {
    width: 34px;
    height: 34px;
    display: block;
}

.leadbot-logo-text {
    color: #ffffff;
    font-size: 28px;
    font-weight: 950;
    letter-spacing: -.04em;
    line-height: 1;
}

.leadbot-logo-text strong {
    color: #a78bfa;
}


/* === LEAD BOT HEADER / NAV / SCORE CLEANUP === */
.leadbot-brand {
    display: flex !important;
    align-items: center !important;
    justify-content: space-between !important;
    gap: 22px !important;
    flex-wrap: wrap !important;
}

.leadbot-brand-left {
    display: flex !important;
    align-items: center !important;
    gap: 20px !important;
}

.leadbot-logo-wrap {
    display: none !important;
}

.leadbot-logo-link {
    display: inline-flex !important;
    align-items: center !important;
    gap: 10px !important;
    padding: 0 !important;
    border: none !important;
    background: transparent !important;
    box-shadow: none !important;
    text-decoration: none !important;
}

.leadbot-logo-icon {
    width: 34px !important;
    height: 34px !important;
    display: block !important;
}

.leadbot-logo-text {
    color: #ffffff !important;
    font-size: 28px !important;
    font-weight: 950 !important;
    letter-spacing: -.04em !important;
    line-height: 1 !important;
}

.leadbot-logo-text strong {
    color: #a78bfa !important;
}

.leadbot-nav {
    display: flex !important;
    gap: 10px !important;
    flex-wrap: wrap !important;
    align-items: center !important;
}

.leadbot-nav a {
    color: white !important;
    text-decoration: none !important;
    font-weight: 900 !important;
    background: rgba(255,255,255,.14) !important;
    border: 1px solid rgba(255,255,255,.22) !important;
    padding: 10px 14px !important;
    border-radius: 999px !important;
}

.leadbot-nav a:hover {
    background: rgba(255,255,255,.25) !important;
}

.score {
    display: none !important;
}

html {
    scroll-behavior: smooth;
}


/* === STANDARD LEAD BOT LOGO RESET === */
.leadbot-logo-wrap {
    display: none !important;
}

.leadbot-logo-link {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    padding: 0 !important;
    margin: 0 !important;
    border: none !important;
    border-radius: 0 !important;
    background: transparent !important;
    box-shadow: none !important;
    text-decoration: none !important;
}

.leadbot-logo {
    height: 72px !important;
    width: auto !important;
    display: block !important;
}

.leadbot-logo-icon,
.leadbot-logo-text {
    display: none !important;
}



/* === LEADBOT CSS SCANNER LOADER START === */
.leadbot-wait-video {
    position: fixed;
    right: 22px;
    bottom: 22px;
    width: 340px;
    background: #07152f;
    color: #ffffff;
    border: 1px solid rgba(255,255,255,.18);
    border-radius: 20px;
    box-shadow: 0 22px 55px rgba(15,23,42,.42);
    overflow: hidden;
    z-index: 9999;
    display: none;
}

.leadbot-wait-video.is-active {
    display: block;
}

.leadbot-scanner {
    position: relative;
    height: 180px;
    overflow: hidden;
    background:
        radial-gradient(circle at 18% 20%, rgba(96,165,250,.36), transparent 28%),
        radial-gradient(circle at 82% 78%, rgba(167,139,250,.30), transparent 32%),
        linear-gradient(135deg, #07152f, #0f172a 48%, #1e3a8a);
}

.leadbot-grid {
    position: absolute;
    inset: 0;
    background-image:
        linear-gradient(rgba(255,255,255,.08) 1px, transparent 1px),
        linear-gradient(90deg, rgba(255,255,255,.08) 1px, transparent 1px);
    background-size: 26px 26px;
    opacity: .32;
    animation: leadbotGridMove 4s linear infinite;
}

.leadbot-scan-line {
    position: absolute;
    left: -20%;
    top: 0;
    width: 34%;
    height: 100%;
    background: linear-gradient(90deg, transparent, rgba(96,165,250,.34), rgba(255,255,255,.48), transparent);
    transform: skewX(-14deg);
    animation: leadbotSweep 2.2s ease-in-out infinite;
}

.leadbot-node {
    position: absolute;
    width: 10px;
    height: 10px;
    border-radius: 999px;
    background: #93c5fd;
    box-shadow: 0 0 18px rgba(147,197,253,.95);
    animation: leadbotPulse 1.4s ease-in-out infinite;
}

.leadbot-node.one { left: 58px; top: 48px; animation-delay: 0s; }
.leadbot-node.two { left: 166px; top: 92px; animation-delay: .22s; }
.leadbot-node.three { right: 54px; top: 56px; animation-delay: .44s; }
.leadbot-node.four { right: 92px; bottom: 40px; animation-delay: .66s; }

.leadbot-connection {
    position: absolute;
    height: 2px;
    width: 180px;
    left: 72px;
    top: 76px;
    background: linear-gradient(90deg, transparent, rgba(147,197,253,.8), transparent);
    transform: rotate(15deg);
    opacity: .75;
    animation: leadbotConnection 1.8s ease-in-out infinite;
}

.leadbot-mini-card {
    position: absolute;
    left: 28px;
    bottom: 24px;
    width: 118px;
    padding: 10px;
    border-radius: 14px;
    background: rgba(255,255,255,.10);
    border: 1px solid rgba(255,255,255,.18);
    backdrop-filter: blur(8px);
}

.leadbot-mini-card span {
    display: block;
    height: 7px;
    border-radius: 999px;
    background: rgba(255,255,255,.72);
    margin-bottom: 7px;
}

.leadbot-mini-card span:nth-child(2) {
    width: 72%;
    opacity: .7;
}

.leadbot-mini-card span:nth-child(3) {
    width: 46%;
    opacity: .55;
    margin-bottom: 0;
}

.leadbot-wait-copy {
    padding: 15px 17px 17px;
    background: rgba(15,23,42,.82);
}

.leadbot-wait-copy strong {
    display: block;
    font-size: 16px;
    margin-bottom: 6px;
}

.leadbot-wait-copy span {
    display: block;
    font-size: 13px;
    color: rgba(255,255,255,.78);
    line-height: 1.45;
}

@keyframes leadbotSweep {
    0% { left: -38%; opacity: .15; }
    35% { opacity: .9; }
    100% { left: 104%; opacity: .2; }
}

@keyframes leadbotPulse {
    0%, 100% { transform: scale(.88); opacity: .55; }
    50% { transform: scale(1.55); opacity: 1; }
}

@keyframes leadbotGridMove {
    from { background-position: 0 0; }
    to { background-position: 26px 26px; }
}

@keyframes leadbotConnection {
    0%, 100% { opacity: .28; transform: rotate(15deg) scaleX(.7); }
    50% { opacity: .9; transform: rotate(15deg) scaleX(1); }
}

@media (max-width: 720px) {
    .leadbot-wait-video {
        left: 14px;
        right: 14px;
        width: auto;
    }
}
/* === LEADBOT CSS SCANNER LOADER END === */



/* === LEAD BOT EXPORT TITLE CLEANUP START === */
.results-top h2 {
    font-size: 16px !important;
    line-height: 1.35 !important;
    font-weight: 850 !important;
    max-width: 680px !important;
    overflow-wrap: anywhere !important;
    color: #0f172a !important;
}

.results-top .help {
    margin-top: 6px !important;
}

.btn.dark {
    white-space: nowrap !important;
}
/* === LEAD BOT EXPORT TITLE CLEANUP END === */


/* === LEADBOT MASTER EXPORT UI START === */
.results-top .btn,
.results-top a.btn {
    font-size: 13px !important;
    padding: 10px 13px !important;
}

.results-top h2 {
    font-size: 16px !important;
    overflow-wrap: anywhere !important;
}
/* === LEADBOT MASTER EXPORT UI END === */



/* === LEADBOT SIMPLE FORM UI START === */
.leadbot-select {
    width: 100%;
    border: 1px solid #cbd5e1;
    border-radius: 12px;
    padding: 11px 12px;
    font-size: 15px;
    background: white;
}

.leadbot-advanced {
    margin-top: 14px;
    padding: 12px;
    border-radius: 14px;
    background: #f8fafc;
    border: 1px solid #e2e8f0;
}

.leadbot-advanced summary {
    cursor: pointer;
    font-weight: 900;
    color: #1e3a8a;
    font-size: 13px;
}

.leadbot-start-btn {
    width: 100%;
    background: linear-gradient(135deg, #0f172a, #1e3a8a) !important;
    font-size: 15px !important;
}
/* === LEADBOT SIMPLE FORM UI END === */


/* === LEADBOT SIDEBAR ACTION CLEANUP START === */
.panel button,
.panel .btn,
.panel a.btn {
    background: #1e3a8a !important;
    color: #ffffff !important;
}

.leadbot-start-btn {
    width: 100%;
    background: linear-gradient(135deg, #1e3a8a, #2563eb) !important;
    color: #ffffff !important;
    font-size: 15px !important;
    box-shadow: 0 10px 22px rgba(30, 58, 138, .20);
}

.leadbot-add-domain-tool {
    margin-top: 18px;
    padding: 13px;
    border-radius: 14px;
    background: #f8fafc;
    border: 1px solid #dbe4f0;
}



.leadbot-add-domain-tool form {
    margin-top: 10px;
}

.leadbot-add-domain-tool label {
    margin-top: 10px;
}

.leadbot-secondary-btn {
    width: 100%;
    margin-top: 12px !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    padding: 10px 12px !important;
    font-size: 13px !important;
    border-radius: 11px !important;
}

.leadbot-add-domain-tool .help {
    margin: 10px 0 0;
    font-size: 12px;
}
/* === LEADBOT SIDEBAR ACTION CLEANUP END === */















/* === LEADBOT JS DELETE + BLOCK BUTTON CSS START === */
.lead-card {
    position: relative !important;
}

.lead-delete-one-js,
.lead-block-one-js {
    position: absolute !important;
    top: 14px !important;
    width: auto !important;
    min-width: 44px !important;
    height: 26px !important;
    padding: 0 10px !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    border-radius: 999px !important;
    color: #ffffff !important;
    text-decoration: none !important;
    font-size: 10px !important;
    font-weight: 950 !important;
    line-height: 1 !important;
    letter-spacing: .01em !important;
    z-index: 30 !important;
    box-shadow: 0 6px 14px rgba(15, 23, 42, .16) !important;
}

.lead-delete-one-js {
    right: 70px !important;
    background: #b91c1c !important;
}

.lead-block-one-js {
    right: 14px !important;
    background: #7f1d1d !important;
}

.lead-delete-one-js:hover,
.lead-block-one-js:hover {
    background: #991b1b !important;
}

.lead-head {
    padding-right: 128px !important;
}
/* === LEADBOT JS DELETE + BLOCK BUTTON CSS END === */

/* === LEADBOT JS ONE DELETE BUTTON START === */
.lead-card {
    position: relative;
}

.lead-delete-one-js {
    position: absolute;
    top: 10px;
    right: 10px;
    padding: 5px 8px;
    border-radius: 999px;
    background: #b91c1c !important;
    color: #ffffff !important;
    text-decoration: none;
    font-size: 10px;
    font-weight: 950;
    line-height: 1;
    opacity: .86;
    z-index: 4;
    box-shadow: 0 6px 14px rgba(185, 28, 28, .18);
}

.lead-delete-one-js:hover {
    opacity: 1;
    background: #991b1b !important;
}
/* === LEADBOT JS ONE DELETE BUTTON END === */


/* === LEADBOT BLOCK DOMAINS BOX START === */
.leadbot-block-domains-box {
    margin-top: 18px;
    padding: 13px;
    border-radius: 14px;
    background: #f8fafc;
    border: 1px solid #dbe4f0;
}
.leadbot-block-domains-box h2 {
    margin: 0 0 10px !important;
    font-size: 17px !important;
}
.leadbot-block-domains-box textarea {
    width: 100%;
    min-height: 74px;
    resize: vertical;
    border: 1px solid #cbd5e1;
    border-radius: 12px;
    padding: 11px 12px;
    font-size: 14px;
    font-family: inherit;
}
/* === LEADBOT BLOCK DOMAINS BOX END === */


/* === LEADBOT COMPACT ADD DOMAIN BOX START === */
.leadbot-add-domain-tool {
    margin-top: 12px !important;
    padding: 9px !important;
    border-radius: 12px !important;
}

.leadbot-add-domain-tool h2 {
    font-size: 15px !important;
    margin: 0 0 7px !important;
    line-height: 1.15 !important;
}

.leadbot-add-domain-tool form {
    margin-top: 6px !important;
}

.leadbot-add-domain-tool label {
    margin-top: 6px !important;
    margin-bottom: 4px !important;
    font-size: 10px !important;
    letter-spacing: .045em !important;
}

.leadbot-add-domain-tool input {
    padding: 8px 10px !important;
    font-size: 13px !important;
    border-radius: 10px !important;
}

.leadbot-add-domain-tool .leadbot-secondary-btn {
    margin-top: 8px !important;
    padding: 8px 10px !important;
    font-size: 12px !important;
    border-radius: 10px !important;
}

.leadbot-add-domain-tool .help {
    margin-top: 7px !important;
    font-size: 10.5px !important;
    line-height: 1.3 !important;
}
/* === LEADBOT COMPACT ADD DOMAIN BOX END === */


/* === LEADBOT SIDEBAR SPACING + BLOCK DOMAIN SIZE START === */

/* More breathing room after Start LeadBot/help text before Add Domain */
#run-lead-bot > p.help {
    margin-bottom: 18px !important;
}

.leadbot-add-domain-tool {
    margin-top: 18px !important;
}

/* Make Block Domain feel smaller than Add Domain */
.leadbot-block-domains-box {
    margin-top: 12px !important;
    padding: 8px !important;
    border-radius: 11px !important;
}

.leadbot-block-domains-box h2 {
    font-size: 14px !important;
    margin: 0 0 5px !important;
    line-height: 1.1 !important;
}

.leadbot-block-domains-box form {
    margin-top: 5px !important;
}

.leadbot-block-domains-box label {
    margin-top: 5px !important;
    margin-bottom: 3px !important;
    font-size: 9.5px !important;
    letter-spacing: .04em !important;
}

.leadbot-block-domains-box textarea {
    min-height: 46px !important;
    padding: 7px 9px !important;
    font-size: 12px !important;
    border-radius: 9px !important;
}

.leadbot-block-domains-box .leadbot-secondary-btn {
    margin-top: 7px !important;
    padding: 6px 10px !important;
    font-size: 13px !important;
    line-height: 1.05 !important;
    font-weight: 950 !important;
    border-radius: 999px !important;
}

.leadbot-block-domains-box .help {
    margin-top: 6px !important;
    font-size: 10px !important;
    line-height: 1.25 !important;
}

.leadbot-blocklist-items {
    display: grid;
    gap: 7px;
    margin-top: 12px;
}

.leadbot-blocklist-item {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: 8px;
    overflow-wrap: anywhere;
}

.leadbot-blocklist-item form {
    margin: 0;
}

.leadbot-blocklist-remove {
    min-height: 36px;
    margin: 0;
    padding: 7px 9px;
    background: #fee2e2;
    color: #991b1b;
    font-size: 11px;
}

/* === LEADBOT SIDEBAR SPACING + BLOCK DOMAIN SIZE END === */


/* === LEADBOT EXPORTS TITLE MATCH SIDEBAR TOOLS START === */
#exports {
    font-size: 14px !important;
    margin-top: 16px !important;
    margin-bottom: 8px !important;
    line-height: 1.1 !important;
}

.file-list {
    gap: 6px !important;
}

.file-link {
    padding: 8px 9px !important;
    font-size: 12px !important;
    border-radius: 10px !important;
}

.export-delete {
    min-height: 30px !important;
    font-size: 16px !important;
    border-radius: 9px !important;
}
/* === LEADBOT EXPORTS TITLE MATCH SIDEBAR TOOLS END === */


/* === LEADBOT HEADER FINAL POLISH START === */
.hero {
    padding: 26px 28px !important;
}

.hero > div:first-child {
    display: grid !important;
    grid-template-columns: minmax(0, 1fr) auto !important;
    align-items: center !important;
    gap: 26px !important;
}

.leadbot-logo-wrap {
    display: flex !important;
    align-items: center !important;
    gap: 18px !important;
    min-width: 0 !important;
}

.leadbot-logo-link {
    display: flex !important;
    align-items: center !important;
    flex: 0 0 auto !important;
    background: transparent !important;
    border: 0 !important;
    padding: 0 !important;
    box-shadow: none !important;
}

.leadbot-logo {
    height: 52px !important;
    width: auto !important;
    display: block !important;
}

.leadbot-logo-wrap h1 {
    margin: 0 0 6px !important;
    font-size: 25px !important;
    line-height: 1.05 !important;
    letter-spacing: -0.035em !important;
}

.leadbot-logo-wrap p {
    margin: 0 !important;
    max-width: 620px !important;
    font-size: 13px !important;
    line-height: 1.35 !important;
    color: rgba(255,255,255,.82) !important;
}

.leadbot-nav {
    display: flex !important;
    justify-content: flex-end !important;
    align-items: center !important;
    gap: 8px !important;
    flex-wrap: nowrap !important;
    margin: 0 !important;
    white-space: nowrap !important;
}

.leadbot-nav a {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    min-height: 34px !important;
    padding: 8px 12px !important;
    border-radius: 999px !important;
    font-size: 12px !important;
    line-height: 1 !important;
    font-weight: 850 !important;
    letter-spacing: -0.015em !important;
    background: rgba(255,255,255,.13) !important;
    border: 1px solid rgba(255,255,255,.22) !important;
    box-shadow: none !important;
}

.leadbot-nav a:hover {
    background: rgba(255,255,255,.22) !important;
    transform: translateY(-1px) !important;
}

@media (max-width: 980px) {
    .hero > div:first-child {
        grid-template-columns: 1fr !important;
    }

    .leadbot-nav {
        justify-content: flex-start !important;
        flex-wrap: wrap !important;
    }

    .leadbot-logo-wrap {
        align-items: flex-start !important;
    }
}
/* === LEADBOT HEADER FINAL POLISH END === */
/* === DIRECT CURRENT SCAN BOX START === */
.leadbot-current-scan-direct {
    display: none;
    margin: 14px 0 12px;
    padding: 10px;
    border-radius: 12px;
    background: #f8fafc;
    border: 1px solid #dbe4f0;
}

.leadbot-current-scan-direct.is-active {
    display: block;
}

.leadbot-current-scan-direct h2 {
    margin: 0 0 7px !important;
    font-size: 14px !important;
    line-height: 1.1 !important;
}

.leadbot-current-scan-direct-name {
    font-size: 11px;
    font-weight: 850;
    line-height: 1.25;
    overflow-wrap: anywhere;
    color: #0f172a;
    margin-bottom: 5px;
}

.leadbot-current-scan-direct-count {
    font-size: 10px;
    color: #64748b;
    margin: 0 0 8px;
}

.leadbot-current-scan-direct-actions {
    display: grid;
    grid-template-columns: 1fr;
    gap: 6px;
}

.leadbot-current-scan-direct-actions a {
    display: inline-flex;
    justify-content: center;
    align-items: center;
    margin: 0 !important;
    padding: 8px 9px !important;
    border-radius: 9px !important;
    font-size: 11px !important;
    font-weight: 900 !important;
    text-decoration: none !important;
    color: #ffffff !important;
}

.leadbot-current-download {
    background: #1e3a8a !important;
}
/* === DIRECT CURRENT SCAN BOX END === */




/* === FINAL KILL RESULTS TITLE ROW === */
.results-top,
#results .results-top,
main#results .results-top {
    display: none !important;
    height: 0 !important;
    min-height: 0 !important;
    margin: 0 !important;
    padding: 0 !important;
    overflow: hidden !important;
}

#results.panel {
    padding-top: 20px !important;
}

#results .leads {
    margin-top: 0 !important;
}
/* === END FINAL KILL RESULTS TITLE ROW === */




/* === LEADBOT LEAD CARD TOP CLEANUP START === */
.lead-card {
    position: relative !important;
    padding-top: 18px !important;
}

.lead-head {
    align-items: flex-start !important;
    padding-right: 58px !important;
}

.lead-card h3 {
    font-size: 20px !important;
    line-height: 1.2 !important;
    letter-spacing: -0.025em !important;
    color: #0f172a !important;
}

.domain {
    margin-top: 5px !important;
    font-size: 13px !important;
    color: #64748b !important;
}

.lead-delete-one-js {
    top: 14px !important;
    right: 14px !important;
    width: auto !important;
    min-width: 44px !important;
    height: 26px !important;
    padding: 0 10px !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    border-radius: 999px !important;
    font-size: 10px !important;
    font-weight: 950 !important;
    letter-spacing: .01em !important;
}

.badges {
    margin: 13px 0 14px !important;
    gap: 7px !important;
}

.badges span {
    padding: 6px 9px !important;
    font-size: 11px !important;
    border-radius: 999px !important;
}
/* === LEADBOT LEAD CARD TOP CLEANUP END === */


/* === LEADBOT DOMAIN BIGGER START === */
.domain {
    margin: 8px 0 2px !important;
    font-size: 17px !important;
    line-height: 1.2 !important;
    font-weight: 900 !important;
    color: #1e3a8a !important;
    letter-spacing: -0.02em !important;
}

.domain a {
    font-size: 17px !important;
    font-weight: 900 !important;
    color: #1e3a8a !important;
    text-decoration: none !important;
}

.domain a:hover {
    text-decoration: underline !important;
}
/* === LEADBOT DOMAIN BIGGER END === */


/* === LEADBOT CLICKABLE DOMAIN STYLE START === */
.domain a {
    color: #1e3a8a !important;
    font-weight: 950 !important;
    text-decoration: none !important;
}

.domain a:hover {
    text-decoration: underline !important;
}
/* === LEADBOT CLICKABLE DOMAIN STYLE END === */





/* === LEADBOT SOFT ADDRESS NOT FOUND START === */
.info-grid div p {
    font-weight: 500 !important;
}

.info-grid div p:has(a) {
    font-weight: 800 !important;
}

.info-grid div:nth-child(5) p {
    font-weight: 600 !important;
    color: #64748b !important;
}
/* === LEADBOT SOFT ADDRESS NOT FOUND END === */
\n
/* === LEADBOT MORE SPACE BEFORE ADD DOMAIN START === */
#run-lead-bot > p.help {
    margin: 16px 0 24px !important;
    line-height: 1.45 !important;
}

#run-lead-bot .leadbot-add-domain-tool {
    margin-top: 0 !important;
}

#run-lead-bot .leadbot-block-domains-box {
    margin-top: 14px !important;
}
/* === LEADBOT MORE SPACE BEFORE ADD DOMAIN END === */


/* === HIDE RESULTS FILENAME STRIP START === */
.results-top {
    display: none !important;
    margin: 0 !important;
    padding: 0 !important;
}

#results .leads {
    margin-top: 0 !important;
}
/* === HIDE RESULTS FILENAME STRIP END === */




/* === LEADBOT ADDRESS FULL WIDTH START === */
.info-grid {
    grid-template-columns: 150px 220px minmax(240px, 1fr) minmax(240px, 1fr) !important;
}

.lead-address-box {
    margin-top: 12px !important;
    background: #f8fafc !important;
    border: 1px solid #e2e8f0 !important;
    border-radius: 14px !important;
    padding: 12px 14px !important;
}

.lead-address-box b {
    display: block !important;
    margin-bottom: 6px !important;
    color: #334155 !important;
    font-size: 12px !important;
    text-transform: uppercase !important;
    letter-spacing: .05em !important;
}

.lead-address-box p {
    margin: 0 !important;
    color: #0f172a !important;
    font-size: 14px !important;
    font-weight: 750 !important;
    line-height: 1.45 !important;
    overflow-wrap: anywhere !important;
}

@media (max-width: 1250px) {
    .info-grid {
        grid-template-columns: 1fr 1fr !important;
    }
}

@media (max-width: 720px) {
    .info-grid {
        grid-template-columns: 1fr !important;
    }
}
/* === LEADBOT ADDRESS FULL WIDTH END === */


/* === SERVER EDITABLE ADDRESS FIELD START === */
.lead-address-box form {
    display: grid !important;
    grid-template-columns: minmax(0, 1fr) auto !important;
    gap: 8px !important;
    align-items: center !important;
}

.lead-address-box input[name="address"] {
    width: 100% !important;
    margin: 0 !important;
    padding: 11px 12px !important;
    border-radius: 10px !important;
    border: 1px solid #cbd5e1 !important;
    background: #ffffff !important;
    color: #0f172a !important;
    font-size: 14px !important;
}

.lead-address-box button {
    margin: 0 !important;
    padding: 11px 13px !important;
    border-radius: 10px !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    font-size: 12px !important;
    font-weight: 900 !important;
    white-space: nowrap !important;
}

@media (max-width: 720px) {
    .lead-address-box form {
        grid-template-columns: 1fr !important;
    }
}
/* === SERVER EDITABLE ADDRESS FIELD END === */


/* === LEADBOT FILL ADDRESS BUTTON START === */
.leadbot-current-fill-addresses {
    background: #0f172a !important;
}
/* === LEADBOT FILL ADDRESS BUTTON END === */


/* === LEADBOT EDITABLE CONTACT FIELDS START === */
.lead-contact-edit-form {
    margin: 0 !important;
}

.lead-edit-grid input {
    width: 100% !important;
    margin: 0 !important;
    padding: 9px 10px !important;
    border-radius: 10px !important;
    border: 1px solid #cbd5e1 !important;
    background: #ffffff !important;
    color: #0f172a !important;
    font-size: 13px !important;
}

.lead-contact-save {
    margin-top: 10px !important;
    padding: 9px 12px !important;
    border-radius: 999px !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    font-size: 11px !important;
    font-weight: 900 !important;
}
/* === LEADBOT EDITABLE CONTACT FIELDS END === */








/* === LEADBOT ADDRESS FIELD WIDTH TUNE START === */
.lead-address-box form {
    display: grid !important;
    grid-template-columns: minmax(0, 2fr) auto !important;
    gap: 10px !important;
    align-items: center !important;
    max-width: 78% !important;
}

.lead-address-box input[name="address"] {
    width: 100% !important;
}

@media (max-width: 900px) {
    .lead-address-box form {
        max-width: 100% !important;
        grid-template-columns: minmax(0, 1fr) auto !important;
    }
}

@media (max-width: 720px) {
    .lead-address-box form {
        grid-template-columns: 1fr !important;
    }
}
/* === LEADBOT ADDRESS FIELD WIDTH TUNE END === */


/* === LEADBOT SMALL SAVE CONTACT BUTTON START === */
.lead-contact-save {
    margin-top: 10px !important;
    padding: 6px 10px !important;
    min-height: 26px !important;
    border-radius: 999px !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    font-size: 10px !important;
    line-height: 1 !important;
    font-weight: 950 !important;
    white-space: nowrap !important;
    width: fit-content !important;
}
/* === LEADBOT SMALL SAVE CONTACT BUTTON END === */










/* === LEADBOT SMALL SAVE ADDRESS BUTTON FINAL START === */
.lead-address-box button,
.lead-address-box button[type="submit"] {
    margin: 0 !important;
    padding: 6px 10px !important;
    min-height: 26px !important;
    border-radius: 999px !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    font-size: 10px !important;
    line-height: 1 !important;
    font-weight: 950 !important;
    white-space: nowrap !important;
    width: fit-content !important;
}
/* === LEADBOT SMALL SAVE ADDRESS BUTTON FINAL END === */


/* === LEADBOT COMPLETE ADDRESSES BOTTOM START === */
.leadbot-current-scan-direct {
    display: none;
    margin: 18px 0 0 !important;
    padding: 10px !important;
    border-radius: 13px !important;
    background: #f8fafc !important;
    border: 1px solid #dbe4f0 !important;
}

.leadbot-current-scan-direct.is-active {
    display: block !important;
}

.leadbot-current-scan-direct h2 {
    margin: 0 0 7px !important;
    font-size: 14px !important;
    line-height: 1.1 !important;
}

.leadbot-current-scan-direct-name {
    font-size: 11px !important;
    font-weight: 850 !important;
    line-height: 1.25 !important;
    overflow-wrap: anywhere !important;
    color: #0f172a !important;
    margin-bottom: 5px !important;
}

.leadbot-current-scan-direct-count {
    font-size: 10px !important;
    color: #64748b !important;
    margin: 0 0 8px !important;
}

.leadbot-current-scan-direct-actions {
    display: grid !important;
    grid-template-columns: 1fr !important;
    gap: 7px !important;
}

.leadbot-current-scan-direct-actions a {
    display: inline-flex !important;
    justify-content: center !important;
    align-items: center !important;
    margin: 0 !important;
    padding: 8px 9px !important;
    border-radius: 999px !important;
    font-size: 11px !important;
    font-weight: 900 !important;
    text-decoration: none !important;
    color: #ffffff !important;
}

.leadbot-current-download {
    background: #1e3a8a !important;
}

.leadbot-current-fill-addresses {
    background: #0f172a !important;
}
/* === LEADBOT COMPLETE ADDRESSES BOTTOM END === */


/* === LEADBOT COMPLETE ADDRESSES WHITESPACE START === */
.leadbot-current-scan-direct-actions {
    gap: 12px !important;
}

#leadbotCompleteAddresses {
    margin-top: 8px !important;
}

#leadbotCurrentScanDownload {
    margin-bottom: 4px !important;
}
/* === LEADBOT COMPLETE ADDRESSES WHITESPACE END === */


/* === LEADBOT EXPORT CSV LINKS START === */
.export-file-row {
    display: grid !important;
    grid-template-columns: minmax(0, 1fr) auto !important;
    align-items: center !important;
    gap: 8px !important;
    margin-bottom: 8px !important;
}

.export-file-row .file-link {
    min-width: 0 !important;
    overflow-wrap: anywhere !important;
    white-space: normal !important;
}

.export-file-label,
.export-file-date {
    display: block;
}

.export-file-date {
    margin-top: 3px;
    color: #475569;
    font-size: 10px;
    font-weight: 700;
}

.export-partial-badge {
    display: inline-block;
    margin-left: 6px;
    padding: 1px 6px;
    border-radius: 999px;
    background: #fef3c7;
    color: #92400e;
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 0.02em;
    text-transform: uppercase;
    vertical-align: middle;
}

.export-csv-link {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    min-height: 28px !important;
    padding: 6px 9px !important;
    border-radius: 999px !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    font-size: 10px !important;
    font-weight: 950 !important;
    text-decoration: none !important;
    border: 1px solid rgba(30,58,138,.18) !important;
    flex: 0 0 auto !important;
}

.export-csv-link:hover {
    background: #0f172a !important;
}
/* === LEADBOT EXPORT CSV LINKS END === */




/* === LEADBOT CONTACT GRID VISIBILITY FIX START === */
.lead-card,
.lead-contact-edit-form,
.lead-edit-grid {
    min-width: 0 !important;
    max-width: 100% !important;
}

.lead-edit-grid {
    display: grid !important;
    grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
    gap: 12px !important;
}

.lead-edit-grid input,
.lead-address-box input {
    width: 100% !important;
    max-width: 100% !important;
    min-width: 0 !important;
}

@media (max-width: 900px) {
    .lead-edit-grid {
        grid-template-columns: 1fr !important;
    }
}
/* === LEADBOT CONTACT GRID VISIBILITY FIX END === */


/* === LEADBOT MATCH USERS HEADER START === */
.leadbot-brand {
    min-height: 72px !important;
    display: flex !important;
    align-items: center !important;
    justify-content: space-between !important;
    gap: 28px !important;
    flex-wrap: nowrap !important;
}

.leadbot-brand-left {
    display: flex !important;
    align-items: center !important;
    gap: 20px !important;
    flex: 1 1 auto !important;
    min-width: 0 !important;
}

.leadbot-logo {
    height: 58px !important;
    width: auto !important;
    display: block !important;
}

.leadbot-brand-left h1 {
    margin: 0 0 6px !important;
    font-size: 24px !important;
    line-height: 1.05 !important;
    letter-spacing: -0.035em !important;
}

.leadbot-brand-left p {
    margin: 0 !important;
    max-width: 640px !important;
    font-size: 13px !important;
    line-height: 1.35 !important;
    color: rgba(255,255,255,.84) !important;
}

.leadbot-nav {
    display: flex !important;
    align-items: center !important;
    justify-content: flex-end !important;
    gap: 10px !important;
    flex-wrap: nowrap !important;
    margin: 0 0 0 auto !important;
    white-space: nowrap !important;
}

.leadbot-nav a {
    min-height: 38px !important;
    padding: 10px 15px !important;
    border-radius: 11px !important;
    font-size: 12px !important;
    font-weight: 900 !important;
    line-height: 1 !important;
}
/* === LEADBOT MATCH USERS HEADER END === */































/* === LEADBOT COMPLETE DETAILS FULL WIDTH MATCH START === */

/* Container stays above Exports but does not style like a card */
.leadbot-complete-details-above-exports {
    width: 100% !important;
    margin: 12px 0 16px !important;
    padding: 0 !important;
    display: block !important;
    background: transparent !important;
    border: 0 !important;
    box-shadow: none !important;
}

/* Match the LeadBot action buttons above it: full width, same blue, same font feel */
.leadbot-complete-details-above-exports #leadbotCompleteAddresses,
.leadbot-complete-details-above-exports .leadbot-current-fill-addresses {
    width: 100% !important;
    min-height: 40px !important;
    padding: 10px 12px !important;
    margin: 0 !important;

    display: flex !important;
    align-items: center !important;
    justify-content: center !important;

    background: #1e3a8a !important;
    color: #ffffff !important;
    border: 0 !important;
    border-radius: 11px !important;

    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif !important;
    font-size: 13px !important;
    font-weight: 900 !important;
    line-height: 1.2 !important;
    text-align: center !important;
    text-decoration: none !important;
    white-space: nowrap !important;

    box-shadow: none !important;
    cursor: pointer !important;
}

.leadbot-complete-details-above-exports #leadbotCompleteAddresses:hover,
.leadbot-complete-details-above-exports .leadbot-current-fill-addresses:hover {
    background: #172f70 !important;
    color: #ffffff !important;
    text-decoration: none !important;
}

/* No icon, no offset, no weird centering */
.leadbot-complete-details-above-exports #leadbotCompleteAddresses::before,
.leadbot-complete-details-above-exports #leadbotCompleteAddresses::after,
.leadbot-complete-details-above-exports .leadbot-current-fill-addresses::before,
.leadbot-complete-details-above-exports .leadbot-current-fill-addresses::after {
    content: none !important;
    display: none !important;
}

/* Keep Current Scan duplicate hidden */
#leadbotCurrentScanDirect #leadbotCompleteAddresses,
.leadbot-current-scan-direct #leadbotCompleteAddresses {
    display: none !important;
}

/* === LEADBOT COMPLETE DETAILS FULL WIDTH MATCH END === */




/* === LEADBOT RESTORE CLEAN SEARCH SUMMARY VISIBILITY START === */
.leadbot-search-summary-row {
    display: block !important;
    height: auto !important;
    min-height: 0 !important;
    margin: 0 0 16px !important;
    padding: 14px !important;
    overflow: visible !important;
}

.leadbot-search-summary-line {
    display: flex !important;
    flex-wrap: wrap !important;
    justify-content: center !important;
    gap: 10px !important;
}

.leadbot-search-summary-line span {
    text-align: center !important;
}
/* === LEADBOT RESTORE CLEAN SEARCH SUMMARY VISIBILITY END === */


/* === LEADBOT SEARCH SUMMARY ROW START === */
.leadbot-search-summary-row {
    margin: 0 0 16px !important;
    padding: 14px !important;
    border-radius: 16px !important;
    background: linear-gradient(135deg, #0f172a, #1e3a8a) !important;
    color: #ffffff !important;
    box-shadow: 0 12px 28px rgba(15, 23, 42, .16) !important;
}

.leadbot-search-summary-title {
    font-size: 12px !important;
    font-weight: 950 !important;
    letter-spacing: .045em !important;
    text-transform: uppercase !important;
    color: rgba(255,255,255,.76) !important;
    margin-bottom: 10px !important;
}

.leadbot-search-summary-grid {
    display: grid !important;
    grid-template-columns: repeat(4, minmax(110px, 1fr)) minmax(220px, 1.6fr) !important;
    gap: 10px !important;
}

.leadbot-search-summary-grid div {
    background: rgba(255,255,255,.10) !important;
    border: 1px solid rgba(255,255,255,.16) !important;
    border-radius: 12px !important;
    padding: 10px 11px !important;
    min-width: 0 !important;
}

.leadbot-search-summary-grid b {
    display: block !important;
    margin-bottom: 4px !important;
    font-size: 10px !important;
    text-transform: uppercase !important;
    color: rgba(255,255,255,.64) !important;
}

.leadbot-search-summary-grid span {
    display: block !important;
    font-size: 13px !important;
    font-weight: 900 !important;
    color: #ffffff !important;
    overflow-wrap: anywhere !important;
}

@media (max-width: 1100px) {
    .leadbot-search-summary-grid {
        grid-template-columns: 1fr 1fr !important;
    }

    .leadbot-search-summary-file {
        grid-column: 1 / -1 !important;
    }
}

@media (max-width: 720px) {
    .leadbot-search-summary-grid {
        grid-template-columns: 1fr !important;
    }
}
/* === LEADBOT SEARCH SUMMARY ROW END === */


/* === LEADBOT FINAL EXPORT SPACING + REMOVE BUTTON START === */



/* Restore breathing room between Find Missing Contact Details and Exports */
.leadbot-complete-details-above-exports {
    margin: 18px 0 24px !important;
}

#exports {
    display: block !important;
    margin: 28px 0 14px !important;
    padding: 0 !important;
    line-height: 1.15 !important;
}

/* Give export rows back their clean spacing */
.file-list {
    gap: 10px !important;
}

.export-file-row {
    margin-bottom: 10px !important;
    gap: 10px !important;
}

/* Modern no-confirm export remove button */
.export-delete-link,
.export-delete,
.leadbot-dashboard .export-delete {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    min-height: 28px !important;
    padding: 6px 11px !important;
    margin: 0 !important;
    border-radius: 999px !important;
    background: #7f1d1d !important;
    color: #ffffff !important;
    border: 0 !important;
    box-shadow: 0 6px 14px rgba(127, 29, 29, .16) !important;
    font-size: 10px !important;
    font-weight: 950 !important;
    line-height: 1 !important;
    text-decoration: none !important;
    cursor: pointer !important;
}

.export-delete-link:hover,
.export-delete:hover,
.leadbot-dashboard .export-delete:hover {
    background: #991b1b !important;
    color: #ffffff !important;
    text-decoration: none !important;
    transform: translateY(-1px) !important;
}

/* === LEADBOT FINAL EXPORT SPACING + REMOVE BUTTON END === */


/* === LEADBOT FINAL LEAD CARD INNER SPACING START === */

/* Give the saved contact area breathing room before SEO Snapshot */
.lead-contact-edit-form {
    margin-bottom: 18px !important;
}

.lead-contact-save {
    margin-top: 12px !important;
    margin-bottom: 18px !important;
}

/* SEO Snapshot should feel like its own section */
.leadbot-seo-snapshot {
    margin-top: 22px !important;
    padding-top: 18px !important;
    border-top: 1px solid #e2e8f0 !important;
}

.leadbot-seo-snapshot > strong {
    display: block !important;
    margin: 0 0 16px !important;
    font-size: 16px !important;
    line-height: 1.25 !important;
    color: #0f172a !important;
}

/* Space each SEO item clearly */
.leadbot-seo-snapshot-item {
    margin: 0 0 22px !important;
}

.leadbot-seo-snapshot-item b {
    display: block !important;
    margin: 0 0 12px !important;
    font-size: 15px !important;
    line-height: 1.25 !important;
    color: #0f172a !important;
}

.leadbot-seo-snapshot-item p {
    margin: 0 !important;
    line-height: 1.55 !important;
    color: #1f2937 !important;
}

/* Save Lead should not crowd the reason text */
.lead-save-btn,
button.lead-save-btn,
.lead-card button[name="save_lead"],
.lead-card button[type="submit"]:last-child {
    margin-top: 18px !important;
}

/* === LEADBOT FINAL LEAD CARD INNER SPACING END === */


/* === LEADBOT SAVE LEAD NOTE GAP FINAL START === */

.lead-card .lead-save-btn,
.lead-card button.lead-save-btn {
    margin-top: 14px !important;
}

/* === LEADBOT SAVE LEAD NOTE GAP FINAL END === */


/* === LEADBOT SEO SNAPSHOT FONT MATCH WHY THIS LEAD FINAL START === */

/* Match SEO Snapshot heading to Why This Lead note label */
.leadbot-seo-snapshot > strong {
    font-size: 13px !important;
    line-height: 1.25 !important;
    font-weight: 850 !important;
    color: #0f172a !important;
    margin-bottom: 12px !important;
}

/* Match Site Title / Meta Description labels to Why This Lead */
.leadbot-seo-snapshot-item b {
    font-size: 13px !important;
    line-height: 1.25 !important;
    font-weight: 850 !important;
    color: #0f172a !important;
    margin-bottom: 8px !important;
}

/* Keep the values calm and readable */
.leadbot-seo-snapshot-item p {
    font-size: 13px !important;
    line-height: 1.5 !important;
    color: #0f172a !important;
}

/* Slightly tighten the SEO section now that fonts match */
.leadbot-seo-snapshot {
    margin-top: 20px !important;
    padding-top: 16px !important;
}

.leadbot-seo-snapshot-item {
    margin-bottom: 18px !important;
}

/* === LEADBOT SEO SNAPSHOT FONT MATCH WHY THIS LEAD FINAL END === */


/* === LEADBOT FLASHY EXPORT DELETE START === */

.export-file-row {
    transition:
        opacity .22s ease,
        transform .22s ease,
        background-color .22s ease,
        border-color .22s ease !important;
}

.export-file-row.is-removing {
    opacity: .35 !important;
    transform: translateX(8px) scale(.985) !important;
    background: #fee2e2 !important;
}

.export-file-row.is-removed {
    opacity: 0 !important;
    transform: translateX(18px) scale(.97) !important;
    pointer-events: none !important;
}

/* === LEADBOT FLASHY EXPORT DELETE END === */


/* === LEADBOT CARD SECTION HEADINGS BLUE FINAL START === */

/* Keep final small font sizing, but make the card section labels blue */
.leadbot-seo-snapshot > strong,
.leadbot-seo-snapshot-item b {
    color: #1e3a8a !important;
}

/* Keep body/value text dark, not blue */
.leadbot-seo-snapshot-item p {
    color: #0f172a !important;
}
/* === LEADBOT REMOVE SAVED LEADS UI FINAL END === */








/* === LEADBOT HARD REAL SCAN BUTTON START === */
#leadbotStartScanButton,
#leadbotRunForm .leadbot-start-btn {
    display: flex !important;
    width: 100% !important;
    min-height: 46px !important;
    align-items: center !important;
    justify-content: center !important;
    margin-top: 16px !important;
    padding: 12px 14px !important;
    border: 0 !important;
    border-radius: 12px !important;
    background: linear-gradient(135deg, #1e3a8a, #2563eb) !important;
    color: #ffffff !important;
    font-size: 15px !important;
    font-weight: 950 !important;
    line-height: 1.1 !important;
    cursor: pointer !important;
    opacity: 1 !important;
    visibility: visible !important;
    text-align: center !important;
}
/* === LEADBOT HARD REAL SCAN BUTTON END === */








/* === LEADBOT MODERN LEAD DELETE UI START === */

.lead-delete-one-js {
    transition:
        transform .16s ease,
        box-shadow .16s ease,
        background-color .16s ease,
        opacity .16s ease !important;
}

.lead-delete-one-js:hover {
    transform: translateY(-1px) scale(1.03) !important;
    box-shadow: 0 9px 20px rgba(185, 28, 28, .22) !important;
}

.lead-delete-one-js.is-deleting {
    background: #f97316 !important;
    color: #ffffff !important;
    pointer-events: none !important;
    opacity: .92 !important;
    animation: leadbotDeletePulse .75s ease-in-out infinite alternate !important;
}

.lead-delete-one-js.is-deleted {
    background: #16a34a !important;
    color: #ffffff !important;
    pointer-events: none !important;
    animation: none !important;
}

.lead-card.is-delete-starting {
    outline: 2px solid rgba(249, 115, 22, .45) !important;
    box-shadow: 0 12px 32px rgba(249, 115, 22, .14) !important;
}

.lead-card.is-delete-success {
    outline: 2px solid rgba(34, 197, 94, .45) !important;
    box-shadow: 0 12px 32px rgba(34, 197, 94, .14) !important;
}

.lead-card.is-delete-removing {
    opacity: 0 !important;
    transform: translateX(18px) scale(.985) !important;
    max-height: 0 !important;
    margin: 0 !important;
    padding-top: 0 !important;
    padding-bottom: 0 !important;
    overflow: hidden !important;
    pointer-events: none !important;
    transition:
        opacity .24s ease,
        transform .24s ease,
        max-height .28s ease,
        margin .28s ease,
        padding .28s ease !important;
}

@keyframes leadbotDeletePulse {
    from {
        box-shadow: 0 0 0 rgba(249, 115, 22, .0);
        transform: scale(1);
    }
    to {
        box-shadow: 0 0 0 5px rgba(249, 115, 22, .18);
        transform: scale(1.04);
    }
}

/* === LEADBOT MODERN LEAD DELETE UI END === */


/* === LEADBOT MODERN EXPORT DELETE UI START === */

.export-file-row {
    transition:
        opacity .24s ease,
        transform .24s ease,
        max-height .28s ease,
        margin .28s ease,
        padding .28s ease,
        background-color .18s ease,
        box-shadow .18s ease !important;
}

.export-delete,
.export-delete-link,
button.export-delete,
a.export-delete {
    transition:
        transform .16s ease,
        box-shadow .16s ease,
        background-color .16s ease,
        opacity .16s ease !important;
}

.export-delete:hover,
.export-delete-link:hover {
    transform: translateY(-1px) scale(1.05) !important;
    box-shadow: 0 9px 20px rgba(127, 29, 29, .24) !important;
}

.export-delete.is-deleting,
.export-delete-link.is-deleting {
    background: #f97316 !important;
    color: #ffffff !important;
    pointer-events: none !important;
    opacity: .94 !important;
    animation: leadbotExportDeletePulse .75s ease-in-out infinite alternate !important;
}

.export-delete.is-deleted,
.export-delete-link.is-deleted {
    background: #16a34a !important;
    color: #ffffff !important;
    pointer-events: none !important;
    animation: none !important;
}

.export-file-row.is-export-delete-starting {
    background: #fff7ed !important;
    box-shadow: 0 8px 22px rgba(249, 115, 22, .12) !important;
}

.export-file-row.is-export-delete-success {
    background: #f0fdf4 !important;
    box-shadow: 0 8px 22px rgba(34, 197, 94, .12) !important;
}

.export-file-row.is-export-delete-removing {
    opacity: 0 !important;
    transform: translateX(16px) scale(.985) !important;
    max-height: 0 !important;
    margin: 0 !important;
    padding-top: 0 !important;
    padding-bottom: 0 !important;
    overflow: hidden !important;
    pointer-events: none !important;
}

@keyframes leadbotExportDeletePulse {
    from {
        box-shadow: 0 0 0 rgba(249, 115, 22, 0);
        transform: scale(1);
    }
    to {
        box-shadow: 0 0 0 5px rgba(249, 115, 22, .18);
        transform: scale(1.07);
    }
}

/* === LEADBOT MODERN EXPORT DELETE UI END === */






/* === LEADBOT HIDE EXPORT X ONLY KEEP REMOVE START === */
#run-lead-bot .export-delete-x,
#run-lead-bot a.export-delete-x {
    display: none !important;
    visibility: hidden !important;
    pointer-events: none !important;
}

/* Keep Remove buttons visible */
#run-lead-bot .export-delete-link,
#run-lead-bot .export-remove-btn {
    display: inline-flex !important;
    visibility: visible !important;
    pointer-events: auto !important;
}
/* === LEADBOT HIDE EXPORT X ONLY KEEP REMOVE END === */




/* LEADBOT CURRENT SCAN CARD POLISH */
#run-lead-bot .leadbot-current-scan-direct {
  margin-top: 14px !important;
  padding: 12px !important;
  border-radius: 13px !important;
  background: #f8fafc !important;
  border: 1px solid #dbe4f0 !important;
  box-shadow: none !important;
}

#run-lead-bot .leadbot-current-scan-direct-name {
  display: block !important;
  margin: 0 0 9px !important;
  font-size: 12px !important;
  line-height: 1.25 !important;
  font-weight: 700 !important;
  color: #0f172a !important;
  max-height: 34px !important;
  overflow: hidden !important;
}

#run-lead-bot #leadbotCurrentScanDownload,
#run-lead-bot .leadbot-current-scan-direct a[href*="/lead-bot/export/"] {
  width: 100% !important;
  min-height: 32px !important;
  padding: 8px 10px !important;
  border-radius: 999px !important;
  display: flex !important;
  align-items: center !important;
  justify-content: center !important;
  background: #1e3a8a !important;
  color: #ffffff !important;
  font-size: 11px !important;
  line-height: 1 !important;
  font-weight: 900 !important;
  text-decoration: none !important;
  box-shadow: none !important;
}

#run-lead-bot #leadbotCurrentScanDownload:hover,
#run-lead-bot .leadbot-current-scan-direct a[href*="/lead-bot/export/"]:hover {
  background: #172f72 !important;
  color: #ffffff !important;
  text-decoration: none !important;
}


/* LEADBOT DASHBOARD CARD BLOCK BUTTON RESTORE */
body:not(.leadbot-live-page) .lead-block-one-js,
body:not(.leadbot-live-page) .leadbot-block-one-js,
body:not(.leadbot-live-page) a[href*="/lead-bot/block-domains"] {
  display: inline-flex !important;
  visibility: visible !important;
}

</style>



<style>
/* === LEADBOT CONTACTED NOTES CLEAN UI START === */
.lead-meta-box {
    margin-top: 10px !important;
    padding: 8px 9px !important;
    border-radius: 12px !important;
    background: #f8fafc !important;
    border: 1px solid #e2e8f0 !important;
    display: grid !important;
    grid-template-columns: auto minmax(180px, 1fr) auto !important;
    gap: 8px !important;
    align-items: center !important;
}

.lead-meta-check {
    display: inline-flex !important;
    align-items: center !important;
    gap: 5px !important;
    font-size: 11px !important;
    font-weight: 900 !important;
    color: #334155 !important;
    white-space: nowrap !important;
}

.lead-meta-check input {
    width: auto !important;
    margin: 0 !important;
}

.lead-meta-note {
    width: 100% !important;
    height: 31px !important;
    border: 1px solid #cbd5e1 !important;
    border-radius: 999px !important;
    padding: 6px 10px !important;
    font-size: 12px !important;
    background: #ffffff !important;
}

.lead-meta-save {
    margin: 0 !important;
    padding: 7px 10px !important;
    border-radius: 999px !important;
    font-size: 10px !important;
    background: #1e3a8a !important;
}
/* === LEADBOT CONTACTED NOTES CLEAN UI END === */
</style>


<style>
/* === LEADBOT FINAL DELETE BLOCK POSITION OVERRIDE START === */
.lead-card {
    position: relative !important;
}

.lead-delete-one-js,
.lead-block-one-js {
    position: absolute !important;
    top: 14px !important;
    min-width: 44px !important;
    height: 26px !important;
    padding: 0 10px !important;
    margin: 0 !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    border-radius: 999px !important;
    color: #ffffff !important;
    text-decoration: none !important;
    font-size: 10px !important;
    font-weight: 950 !important;
    line-height: 1 !important;
    letter-spacing: .01em !important;
    opacity: 1 !important;
    z-index: 999 !important;
    box-shadow: 0 6px 14px rgba(15, 23, 42, .16) !important;
}

.lead-delete-one-js {
    right: 70px !important;
    background: #b91c1c !important;
}

.lead-block-one-js {
    right: 14px !important;
    background: #7f1d1d !important;
}

.lead-delete-one-js:hover,
.lead-block-one-js:hover {
    background: #991b1b !important;
}

.lead-head {
    padding-right: 135px !important;
}
/* === LEADBOT FINAL DELETE BLOCK POSITION OVERRIDE END === */
</style>
<link rel="stylesheet" href="/static/lead-snapshot.css?v=2026-11-11-snapshot-wide">



</head>
<body class="leadbot-dashboard-page">
<div class="container">
    <div class="hero">
        <div class="leadbot-brand">
            <div class="leadbot-brand-left">
                <a class="leadbot-logo-link" href="/">
                    <img class="leadbot-logo" src="/static/leadmeleads-logo-blue-transparent.png?v=transparent-1" width="2090" height="511" alt="LeadMeLeads">
                </a>
                <div>
                    <h1>Lead Finder Dashboard</h1>
                    <p>Find page 1–4 prospects, add missing contact details, and prioritize outreach opportunities.</p>
                </div>
            </div>

            <button type="button" class="app-nav-toggle" data-nav-toggle aria-expanded="false" aria-controls="leadbotNav" aria-label="Open menu">
                <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="4" y1="7" x2="20" y2="7"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="17" x2="20" y2="17"/></svg>
            </button>

            <nav class="leadbot-nav" id="leadbotNav">
                <a href="/">Home</a>
                <a href="/compare">Compare URL</a>
                __HISTORY_NAV_LINK__<a href="#run-lead-bot">Start</a>
                <a href="#exports">Exports</a>
                __AUTH_NAV_LINK__
            </nav>
        </div>
    </div>
    <p class="leadbot-value-explanation">Google helps you find businesses. LeadMeLeads helps you decide which are worth contacting.<br>We organize potential leads and contact details in one place, ready to review and export.</p>
    <p class="leadbot-education-link">New to prospecting? Read <a href="/what-makes-a-good-lead">What Makes a Good Lead?</a> or browse <a href="/resources">lead generation resources</a>.</p>
    <div class="app-nav-overlay" data-nav-overlay></div>
<script src="/static/js/mobile-nav.js?v=2026-12-28-a11y" defer></script>
<script>window.LEADBOT_CSRF_TOKEN = "__CSRF_TOKEN__"; window.LEADBOT_IS_GUEST = __IS_GUEST_JS__;</script>


<div class="layout">
        <aside class="panel" id="run-lead-bot">
            <h2>Run Lead Finder</h2>
            __GUEST_NOTE__
            <form id="leadbotRunForm" action="/lead-bot/live-start" method="post" novalidate>
                <input type="hidden" name="csrf_token" value="__CSRF_TOKEN__">
                <label for="leadbotKeywordInput">Keyword (Required)</label>
                <input id="leadbotKeywordInput" name="keyword" value="" placeholder="plumber, dentist, web designer" required>

                <label for="leadbotMarketInput">City, State, or ZIP Code (Required)</label>
                <input id="leadbotMarketInput" name="market" value="" placeholder="Albany, NY or 10001" required>
                <p class="leadbot-field-error" id="leadbotMarketError" hidden>Enter a city, state, or ZIP code.</p>

                <label><span>Own Domain</span>
                <input name="own_domain" value="" placeholder="yourdomain.com (optional)"></label>

                <label for="scanSizePreset">Scan Size</label>
                <select id="scanSizePreset" class="leadbot-select">
                    <option value="preview">Preview — 1 lead</option>
                    <option value="quick">Quick — 8 leads</option>
                    <option value="standard" selected>Standard — 25 leads</option>
                    <option value="deep">Deep — 50 leads</option>
                </select>

                <input type="hidden" name="limit" id="leadbotLimit" value="25">
                <input type="hidden" name="per_query_limit" id="leadbotPerQueryLimit" value="12">
                <input type="hidden" name="max_queries" id="leadbotMaxQueries" value="12">

<!-- LEADBOT ADVANCED SCAN CONTROLS START -->
                <details class="leadbot-advanced">
                    <summary>Internal scan controls</summary>

                    <label>Limit</label>
                    <input name="_limit_display" id="leadbotLimitDisplay" value="25">

                    <label>Per Query Limit</label>
                    <input name="_per_query_limit_display" id="leadbotPerQueryLimitDisplay" value="12">

                    <label>Max Queries</label>
                    <input name="_max_queries_display" id="leadbotMaxQueriesDisplay" value="12">
                </details>
<!-- LEADBOT ADVANCED SCAN CONTROLS END -->

<button type="submit" class="leadbot-start-btn" id="leadbotStartScanButton">
    Start Lead Finder Scan
</button>

<p class="leadbot-start-scan-message" id="leadbotStartScanMessage" role="alert" hidden></p>

</form>

<!-- LEADBOT RETRY SEARCH PREFILL START -->
<script>
document.addEventListener("DOMContentLoaded", function () {
    // Prefill only -- never submits the form, never starts a scan, never
    // consumes a guest attempt. Populated from a "Try this search again"
    // link on a failed live-scan page (never auto-run).
    var retryParams = new URLSearchParams(window.location.search);
    var keywordInput = document.getElementById("leadbotKeywordInput");
    var marketInput = document.getElementById("leadbotMarketInput");
    var ownDomainInput = document.querySelector('#leadbotRunForm input[name="own_domain"]');

    if (retryParams.has("retry_keyword") && keywordInput) {
        keywordInput.value = retryParams.get("retry_keyword");
    }
    if (retryParams.has("retry_market") && marketInput) {
        marketInput.value = retryParams.get("retry_market");
    }
    if (retryParams.has("retry_own_domain") && ownDomainInput) {
        ownDomainInput.value = retryParams.get("retry_own_domain");
    }
});
</script>
<!-- LEADBOT RETRY SEARCH PREFILL END -->

            <p class="help">Live results appear as prospects are found and contact details are filled in.</p>


<div class="leadbot-complete-details-above-exports">
    <a class="leadbot-current-fill-addresses" id="leadbotCompleteAddresses" href="#">Find Missing Contact Details</a>
    <p class="help">Check business websites for missing email, phone, and address information.</p>
</div>

<div class="leadbot-complete-details-above-exports">
    <a class="leadbot-current-fill-addresses" href="/lead-bot/open-desktop">Open Results &amp; Exports</a>
</div>
<h2 id="exports" style="margin-top:22px;">Exports</h2>

            <div class="file-list">__FILES__</div>
        
<div class="leadbot-current-scan-direct" id="leadbotCurrentScanDirect">
    <h2>Current Scan</h2>
    <div class="leadbot-current-scan-direct-name" id="leadbotCurrentScanName"></div>
    <p class="leadbot-current-scan-direct-count" id="leadbotCurrentScanCount"></p>
    <div class="leadbot-current-scan-direct-actions">
        <a class="leadbot-current-download" id="leadbotCurrentScanDownload" href="#">Download CSV</a>
</div>
</div>

            __BLOCKLIST_PANEL__

</aside>

        <main class="panel" id="results">
            <section class="leads">

                __CARDS__
            </section>
        </main>
    </div>
</div>


<!-- === LEADBOT CSS SCANNER LOADER START === -->
<div class="leadbot-wait-video" id="leadbotWaitVideo">
    <div class="leadbot-scanner">
        <div class="leadbot-grid"></div>
        <div class="leadbot-scan-line"></div>
        <div class="leadbot-connection"></div>
        <div class="leadbot-node one"></div>
        <div class="leadbot-node two"></div>
        <div class="leadbot-node three"></div>
        <div class="leadbot-node four"></div>
        <div class="leadbot-mini-card">
            <span></span>
            <span></span>
            <span></span>
        </div>
    </div>
    <div class="leadbot-wait-copy">
        <strong>Lead Finder is building your lead list...</strong>
        <span>Finding page 1–4 prospects, checking for missing contact details, and building your export.</span>
    </div>
</div>
<!-- === LEADBOT CSS SCANNER LOADER END === -->



<script>
(function () {
    function resetLeadBotState() {
        document.querySelectorAll("button:not(.lead-action-disabled), input[type='submit']").forEach(function (btn) {
            btn.disabled = false;
            if (btn.dataset.originalText) {
                btn.textContent = btn.dataset.originalText;
            }
        });

        document.querySelectorAll(".leadbot-wait, .leadbot-wait-panel, #leadbotWait, #leadBotWait, .wait-panel").forEach(function (el) {
            el.style.display = "none";
            el.classList.remove("is-active", "active", "show");
        });

        document.body.classList.remove("is-loading", "leadbot-loading");
    }

    window.addEventListener("pageshow", resetLeadBotState);
    window.addEventListener("focus", resetLeadBotState);

    document.addEventListener("submit", function (event) {
        var form = event.target;
        if (!form || !form.action || (form.action.indexOf("/lead-bot/live-start") === -1 && form.action.indexOf("/lead-bot/live-start") === -1)) {
            return;
        }

        form.querySelectorAll("button, input[type='submit']").forEach(function (btn) {
            if (!btn.dataset.originalText) {
                btn.dataset.originalText = btn.textContent || btn.value || "Fast Scan";
            }
            btn.disabled = true;
            if (btn.tagName.toLowerCase() === "button") {
                btn.textContent = "Scanning...";
            }
        });

        document.querySelectorAll(".leadbot-wait, .leadbot-wait-panel, #leadbotWait, #leadBotWait, .wait-panel").forEach(function (el) {
            el.style.display = "block";
            el.classList.add("is-active");
        });
    }, true);
})();


















</script>


<script>
(function () {
    function showLeadBotLoader(message) {
        const panel = document.getElementById("leadbotWaitVideo");

        if (panel) {
            panel.classList.add("is-active");
        }

        const copy = panel ? panel.querySelector(".leadbot-wait-copy span") : null;
        if (copy && message) {
            copy.textContent = message;
        }
    }

    function resetLeadBotLoader() {
        const panel = document.getElementById("leadbotWaitVideo");

        if (panel) {
            panel.classList.remove("is-active");
        }

        document.querySelectorAll("button:not(.lead-action-disabled), input[type='submit']").forEach(function (btn) {
            btn.disabled = false;

            if ((btn.textContent || "").includes("Running") || (btn.textContent || "").includes("Working")) {
                btn.textContent = "Fast Scan";
            }
        });
    }

    window.addEventListener("pageshow", resetLeadBotLoader);

    document.querySelectorAll('form[action="/lead-bot/live-start"], form[action="/lead-bot/live-start"]').forEach(function (form) {
        form.addEventListener("submit", function () {
            showLeadBotLoader("Finding page 1–4 prospects, checking for missing contact details, and building your export.");

            const button = form.querySelector('button[type="submit"]');
            if (button) {
                button.disabled = true;
                button.textContent = "Starting Lead Finder...";
            }
        });
    });

    document.querySelectorAll('a[href*="/lead-bot/enrich/"]').forEach(function (link) {
        link.addEventListener("click", function () {
            showLeadBotLoader("Checking websites for contact details and updating this scan...");
        });
    });
})();
</script>


<script>
window.addEventListener("DOMContentLoaded", function () {
    const panel = document.getElementById("leadbotWaitVideo");
    if (panel) {
        panel.classList.remove("is-active");
    }
});

window.addEventListener("pageshow", function () {
    const panel = document.getElementById("leadbotWaitVideo");
    if (panel) {
        panel.classList.remove("is-active");
    }
});
</script>
\n

<script>
(function () {
    const preset = document.getElementById("scanSizePreset");
    const limit = document.getElementById("leadbotLimit");
    const perQuery = document.getElementById("leadbotPerQueryLimit");
    const maxQueries = document.getElementById("leadbotMaxQueries");

    const limitDisplay = document.getElementById("leadbotLimitDisplay");
    const perQueryDisplay = document.getElementById("leadbotPerQueryLimitDisplay");
    const maxQueriesDisplay = document.getElementById("leadbotMaxQueriesDisplay");

    function setValues(l, p, m) {
        if (limit) limit.value = l;
        if (perQuery) perQuery.value = p;
        if (maxQueries) maxQueries.value = m;

        if (limitDisplay) limitDisplay.value = l;
        if (perQueryDisplay) perQueryDisplay.value = p;
        if (maxQueriesDisplay) maxQueriesDisplay.value = m;
    }

    if (preset) {
        preset.addEventListener("change", function () {
            if (preset.value === "quick") setValues(8, 3, 3);
            if (preset.value === "standard") setValues(25, 5, 5);
            if (preset.value === "deep") setValues(50, 6, 8);
        });
    }

    [limitDisplay, perQueryDisplay, maxQueriesDisplay].forEach(function (input) {
        if (!input) return;

        input.addEventListener("input", function () {
            if (limit && limitDisplay) limit.value = limitDisplay.value || "25";
            if (perQuery && perQueryDisplay) perQuery.value = perQueryDisplay.value || "5";
            if (maxQueries && maxQueriesDisplay) maxQueries.value = maxQueriesDisplay.value || "5";
        });
    });
})();
</script>










<!-- DIRECT CURRENT SCAN BOX SCRIPT START -->
<script>
(function () {
    function currentFile() {
        const params = new URLSearchParams(window.location.search);
        let file = params.get("file") || "";

        if (!file) {
            const title = null;
            const titleText = title ? (title.textContent || "").trim() : "";
            if (titleText.endsWith(".csv")) file = titleText;
        }

        return file;
    }

    function installCurrentScan() {
        const file = currentFile();
        if (!file || file === "leadbot_master.csv") return;

        const box = document.getElementById("leadbotCurrentScanDirect");
        const name = document.getElementById("leadbotCurrentScanName");
        const count = document.getElementById("leadbotCurrentScanCount");
        const download = document.getElementById("leadbotCurrentScanDownload");

        if (!box || !name || !count || !download) return;

        const countText = null;
        name.textContent = file;
        count.textContent = countText ? (countText.textContent || "").trim() : "";

        download.href = "/lead-bot/export/" + encodeURIComponent(file);
        box.classList.add("is-active");
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", installCurrentScan);
    } else {
        installCurrentScan();
    }

    setTimeout(installCurrentScan, 300);
})();
</script>
<!-- DIRECT CURRENT SCAN BOX SCRIPT END -->


<script>
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll(".domain").forEach(function (domainEl) {
    if (domainEl.querySelector("a")) return;

    const raw = domainEl.textContent.trim();
    if (!raw || raw.toLowerCase() === "not found") return;

    let href = raw;
    if (!/^https?:\/\//i.test(href)) {
      href = "https://" + href;
    }

    const a = document.createElement("a");
    a.href = href;
    a.textContent = raw;
    a.target = "_blank";
    a.rel = "noopener noreferrer";

    domainEl.textContent = "";
    domainEl.appendChild(a);
  });
});
</script>






<!-- LEADBOT ADDRESS FORM FILENAME FIX START -->

<script>





// === LEADBOT REGULAR ADDRESS FIELD FOCUS FIX START ===
(function() {
    function isAddressArea(target) {
        return !!(
            target &&
            target.closest &&
            target.closest('form[action="/lead-bot/update-address"]')
        );
    }

    function isAddressInputFocused() {
        var active = document.activeElement;
        return !!(
            active &&
            active.closest &&
            active.closest('form[action="/lead-bot/update-address"]')
        );
    }

    window.leadbotAddressInputFocused = isAddressInputFocused;

    // Stop card toggles / accordion handlers from stealing focus while typing.
    ["click", "mousedown", "mouseup", "dblclick", "keydown", "keyup", "keypress", "input", "focusin"].forEach(function(eventName) {
        document.addEventListener(eventName, function(event) {
            if (!isAddressArea(event.target)) return;

            // Let the browser do normal input/form stuff. Just stop dashboard/card JS above it.
            event.stopPropagation();

            if (event.stopImmediatePropagation && eventName !== "submit") {
                event.stopImmediatePropagation();
            }
        }, true);
    });

    // Normal form submit: do not preventDefault. Just stop other dashboard submit handlers.
    document.addEventListener("submit", function(event) {
        if (!isAddressArea(event.target)) return;
        event.stopPropagation();
        if (event.stopImmediatePropagation) {
            event.stopImmediatePropagation();
        }
    }, true);

    // Pause dashboard cleanup/sort/re-wire timers while the user is editing an address.
    // This keeps "regular fields" from being replaced under your cursor.
    if (!window.leadbotOriginalSetInterval) {
        window.leadbotOriginalSetInterval = window.setInterval;
        window.setInterval = function(callback, delay) {
            var wrapped = callback;

            if (typeof callback === "function") {
                wrapped = function() {
                    if (window.leadbotAddressInputFocused && window.leadbotAddressInputFocused()) {
                        return;
                    }
                    return callback.apply(this, arguments);
                };
            }

            return window.leadbotOriginalSetInterval(wrapped, delay);
        };
    }
})();
// === LEADBOT REGULAR ADDRESS FIELD FOCUS FIX END ===

</script>
<script>
(function () {
    function currentFile() {
        const params = new URLSearchParams(window.location.search);
        let file = params.get("file") || "";

        if (!file) {
            const active = document.querySelector(".file-link.active");
            if (active) {
                const url = new URL(active.href, window.location.origin);
                file = url.searchParams.get("file") || "";
            }
        }

        return file;
    }

    function fillAddressFilenames() {
        const file = currentFile();
        if (!file) return;

        document.querySelectorAll('.lead-address-box form').forEach(function (form) {
            let input = form.querySelector('input[name="filename"]');

            if (!input) {
                input = document.createElement("input");
                input.type = "hidden";
                input.name = "filename";
                form.prepend(input);
            }

            input.value = file;
        });
    }

    document.addEventListener("submit", function (event) {
        const form = event.target;
        if (!form || form.action.indexOf("/lead-bot/update-address") === -1) return;
        fillAddressFilenames();
    }, true);

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", fillAddressFilenames);
    } else {
        fillAddressFilenames();
    }

    setTimeout(fillAddressFilenames, 300);
    setTimeout(fillAddressFilenames, 300);
    setTimeout(fillAddressFilenames, 1200);
    setTimeout(fillAddressFilenames, 2500);
})();
</script>
<!-- LEADBOT ADDRESS FORM FILENAME FIX END -->


<!-- LEADBOT CONTACT FORM FILENAME FIX START -->
<script>
(function () {
    function currentFile() {
        const params = new URLSearchParams(window.location.search);
        let file = params.get("file") || "";

        if (!file) {
            const active = document.querySelector(".file-link.active");
            if (active) {
                const url = new URL(active.href, window.location.origin);
                file = url.searchParams.get("file") || "";
            }
        }

        return file;
    }

    function fillEditableFilenames() {
        const file = currentFile();
        if (!file) return;

        document.querySelectorAll(
            '.lead-address-box form input[name="filename"], .lead-contact-edit-form input[name="filename"]'
        ).forEach(function (input) {
            input.value = file;
        });
    }

    document.addEventListener("submit", function (event) {
        const form = event.target;
        if (!form || !form.action) return;

        if (
            form.action.indexOf("/lead-bot/update-address") !== -1 ||
            form.action.indexOf("/lead-bot/update-contact-fields") !== -1 ||
            form.action.indexOf("/lead-bot/save-details") !== -1 ||
            form.action.indexOf("/lead-bot/save-details") !== -1
        ) {
            fillEditableFilenames();
        }
    }, true);

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", fillEditableFilenames);
    } else {
        fillEditableFilenames();
    }

    setTimeout(fillEditableFilenames, 300);
    setTimeout(fillEditableFilenames, 300);
    setTimeout(fillEditableFilenames, 1200);
    setTimeout(fillEditableFilenames, 2500);
})();
</script>
<!-- LEADBOT CONTACT FORM FILENAME FIX END -->


<!-- LEADBOT SORT CARDS BY PAGE POSITION START -->
<script>
(function () {
    function getPagePosition(card) {
        const text = card.textContent || "";

        const pageMatch = text.match(/Page\s+(\d+)/i);
        const posMatch = text.match(/Position\s+(\d+)/i);

        const page = pageMatch ? parseInt(pageMatch[1], 10) : 9999;
        const pos = posMatch ? parseInt(posMatch[1], 10) : 9999;

        return { page, pos };
    }

    function sortLeadCards() {
        const container = document.querySelector("#results .leads, .leads");
        if (!container) return;

        const cards = Array.from(container.querySelectorAll("article.lead-card"));
        if (cards.length < 2) return;

        cards.sort(function (a, b) {
            const aa = getPagePosition(a);
            const bb = getPagePosition(b);

            if (aa.page !== bb.page) return aa.page - bb.page;
            if (aa.pos !== bb.pos) return aa.pos - bb.pos;

            return 0;
        });

        cards.forEach(function (card) {
            container.appendChild(card);
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", sortLeadCards);
    } else {
        sortLeadCards();
    }

    setTimeout(sortLeadCards, 300);
    setTimeout(sortLeadCards, 1000);
})();
</script>
<!-- LEADBOT SORT CARDS BY PAGE POSITION END -->




<!-- LEADBOT FILL ADDRESS BUTTON SCRIPT START -->
<script>
(function () {
    function currentFile() {
        const params = new URLSearchParams(window.location.search);
        let file = params.get("file") || "";

        if (!file) {
            const active = document.querySelector(".file-link.active");
            if (active) {
                const url = new URL(active.href, window.location.origin);
                file = url.searchParams.get("file") || "";
            }
        }

        return file;
    }

    function wireCurrentScanBox() {
        const file = currentFile();
        if (!file || file === "leadbot_master.csv") return;

        const box = document.getElementById("leadbotCurrentScanDirect");
        const name = document.getElementById("leadbotCurrentScanName");
        const count = document.getElementById("leadbotCurrentScanCount");
        const download = document.getElementById("leadbotCurrentScanDownload");
        const complete = document.getElementById("leadbotCompleteAddresses");

        if (!box || !name || !download || !complete) return;

        name.textContent = file;
        if (count) count.textContent = "";
        download.href = "/lead-bot/export/" + encodeURIComponent(file);

        complete.textContent = "Find Missing Contact Details";
        complete.href = "#";
        complete.onclick = async function (event) {
            event.preventDefault();
            if (!confirm("Complete missing addresses for this scan? This may take a little while.")) {
                return false;
            }

            complete.setAttribute("aria-disabled", "true");
            try {
                const response = await fetch(
                    "/lead-bot/complete-details/" + encodeURIComponent(file),
                    {
                        method: "POST",
                        credentials: "same-origin",
                        cache: "no-store",
                        body: new URLSearchParams({
                            csrf_token: window.LEADBOT_CSRF_TOKEN || ""
                        })
                    }
                );
                if (response.status === 409) {
                    window.location.href = "/lead-bot?file=" + encodeURIComponent(file) + "&details=running#results";
                    return false;
                }
                if (!response.ok) {
                    throw new Error("Complete Details request failed");
                }
                window.location.href = "/lead-bot?file=" + encodeURIComponent(file) + "&details=running#results";
            } catch (err) {
                complete.removeAttribute("aria-disabled");
                alert("Details could not be started. Please try again.");
            }
            return false;
        };

        box.classList.add("is-active");
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", wireCurrentScanBox);
    } else {
        wireCurrentScanBox();
    }

    setTimeout(wireCurrentScanBox, 300);
    setTimeout(wireCurrentScanBox, 300);
    setTimeout(wireCurrentScanBox, 1200);
    setTimeout(wireCurrentScanBox, 2500);
})();
</script>
<!-- LEADBOT FILL ADDRESS BUTTON SCRIPT END -->\n\n<!-- LEADBOT DETAILS RUNNING AUTO REFRESH START -->
<script>
(function () {
    const params = new URLSearchParams(window.location.search);
    const file = params.get("file") || "";
    const details = params.get("details") || "";

    if (!file || details !== "running") return;

    const key = "leadbot-details-refresh-done:" + file;

    if (sessionStorage.getItem(key) === "1") return;
    sessionStorage.setItem(key, "1");

    console.log("LeadBot details running: refreshing dashboard once after background cleanup starts.");

    setTimeout(function () {
        location.reload();
    }, 12000);
})();
</script>
<!-- LEADBOT DETAILS RUNNING AUTO REFRESH END -->






<!-- LEADBOT SCAN SIZE CONTROLLER START -->
<script>
(function () {
    const presets = {
        preview:  { limit: "1",  per: "1", queries: "1" },
        quick:    { limit: "8",  per: "8", queries: "3" },
        standard: { limit: "25", per: "12", queries: "12" },
        deep:     { limit: "50", per: "8", queries: "8" }
    };

    function setValue(id, value) {
        const el = document.getElementById(id);
        if (el) el.value = value;
    }

    function applyPreset(value) {
        const selected = presets[value] || presets.standard;

        setValue("leadbotLimit", selected.limit);
        setValue("leadbotPerQueryLimit", selected.per);
        setValue("leadbotMaxQueries", selected.queries);

        setValue("leadbotLimitDisplay", selected.limit);
        setValue("leadbotPerQueryLimitDisplay", selected.per);
        setValue("leadbotMaxQueriesDisplay", selected.queries);
    }

    function init() {
        const select = document.getElementById("scanSizePreset");
        if (!select) return;

        if (!select.value || select.value === "preview") {
            select.value = "standard";
        }

        applyPreset(select.value || "standard");

        select.addEventListener("change", function () {
            applyPreset(select.value || "standard");
        });

        const form = document.getElementById("leadbotRunForm");
        if (form) {
            form.addEventListener("submit", function () {
                applyPreset(select.value || "standard");
            });
        }
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();
</script>
<!-- LEADBOT SCAN SIZE CONTROLLER END -->


<!-- === LEADBOT ONE SAVE DETAILS BUTTON START === -->
<script>
(function () {
    function mergeLeadDetailForms() {
        document.querySelectorAll(".lead-card").forEach(function (card) {
            const contactForm = card.querySelector("form.lead-contact-edit-form");
            const addressBox = card.querySelector(".lead-address-box");
            if (!contactForm || !addressBox) return;

            contactForm.action = "/lead-bot/save-details";

            const addressInput = addressBox.querySelector('input[name="address"]');
            const addressForm = addressBox.querySelector("form");

            if (addressInput && !contactForm.querySelector('input[name="address"]')) {
                const newBox = document.createElement("div");
                newBox.className = "lead-address-box lead-address-box-merged";

                const label = document.createElement("b");
                label.textContent = "Address";

                newBox.appendChild(label);
                newBox.appendChild(addressInput);

                const saveButton = contactForm.querySelector(".lead-contact-save, button[type='submit']");
                if (saveButton) {
                    contactForm.insertBefore(newBox, saveButton.closest(".leadbot-save-details-row") || saveButton);
                } else {
                    contactForm.appendChild(newBox);
                }
            }

            if (addressForm) {
                addressForm.remove();
            }

            const oldAddressButtons = addressBox.querySelectorAll("button");
            oldAddressButtons.forEach(function (button) {
                button.remove();
            });

            if (addressBox && !addressBox.classList.contains("lead-address-box-merged")) {
                addressBox.remove();
            }

            const button = contactForm.querySelector(".lead-contact-save, button[type='submit']");
            if (button) {
                button.textContent = "Save Details";
                button.classList.add("lead-save-details-final");
            }
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", mergeLeadDetailForms);
    } else {
        mergeLeadDetailForms();
    }
})();
</script>

<style>
.lead-save-details-final {
    margin-top: 12px !important;
    padding: 7px 12px !important;
    min-height: 28px !important;
    border-radius: 999px !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    font-size: 10px !important;
    line-height: 1 !important;
    font-weight: 950 !important;
    width: fit-content !important;
}

.lead-address-box-merged {
    margin-top: 12px !important;
}

.lead-address-box-merged input[name="address"] {
    width: 100% !important;
}
</style>
<!-- === LEADBOT ONE SAVE DETAILS BUTTON END === -->




<!-- LEADBOT CLICKABLE CARD LINKS START -->
<script>
(function () {
    function shouldSkip(node) {
        if (!node || !node.parentElement) return true;

        const tag = node.parentElement.tagName;
        if (["A", "BUTTON", "INPUT", "TEXTAREA", "SELECT", "OPTION", "SCRIPT", "STYLE"].includes(tag)) {
            return true;
        }

        if (node.parentElement.closest("a, button, input, textarea, select, script, style")) {
            return true;
        }

        return false;
    }

    function normalizeHref(value) {
        let raw = (value || "").trim();
        if (!raw) return "";

        raw = raw.replace(/[),.;:]+$/g, "");

        if (raw.startsWith("http://") || raw.startsWith("https://")) {
            return raw;
        }

        return "https://" + raw;
    }

    function linkifyTextNode(node) {
        if (shouldSkip(node)) return;

        const original = node.nodeValue || "";

        const domainRegex = /\b((?:https?:\/\/)?(?:www\.)?[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+\.[a-z]{2,}(?:\/[^\s<]*)?)/ig;

        if (!domainRegex.test(original)) return;
        domainRegex.lastIndex = 0;

        const frag = document.createDocumentFragment();
        let lastIndex = 0;
        let match;

        while ((match = domainRegex.exec(original)) !== null) {
            const matched = match[0];
            const start = match.index;

            if (start > lastIndex) {
                frag.appendChild(document.createTextNode(original.slice(lastIndex, start)));
            }

            const trailing = matched.match(/[),.;:]+$/);
            const cleanText = trailing ? matched.slice(0, -trailing[0].length) : matched;
            const trailText = trailing ? trailing[0] : "";

            const a = document.createElement("a");
            a.href = normalizeHref(cleanText);
            a.textContent = cleanText;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            a.style.fontWeight = "800";
            a.style.color = "#2563eb";
            a.style.textDecoration = "none";

            a.addEventListener("mouseenter", function () {
                a.style.textDecoration = "underline";
            });

            a.addEventListener("mouseleave", function () {
                a.style.textDecoration = "none";
            });

            frag.appendChild(a);

            if (trailText) {
                frag.appendChild(document.createTextNode(trailText));
            }

            lastIndex = start + matched.length;
        }

        if (lastIndex < original.length) {
            frag.appendChild(document.createTextNode(original.slice(lastIndex)));
        }

        node.parentNode.replaceChild(frag, node);
    }

    function linkifyLeadBotCards() {
        const roots = document.querySelectorAll(
            "#results, .leadbot-results, .lead-card, .leadbot-card, .leadbot-lead-card, .lead-result-card, .result-card, .card"
        );

        roots.forEach(function (root) {
            if (!root || root.dataset.leadbotLinksDone === "1") return;

            const walker = document.createTreeWalker(
                root,
                NodeFilter.SHOW_TEXT,
                {
                    acceptNode: function (node) {
                        if (shouldSkip(node)) return NodeFilter.FILTER_REJECT;
                        const value = node.nodeValue || "";
                        if (value.match(/\b(?:https?:\/\/)?(?:www\.)?[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+\.[a-z]{2,}/i)) {
                            return NodeFilter.FILTER_ACCEPT;
                        }
                        return NodeFilter.FILTER_REJECT;
                    }
                }
            );

            const nodes = [];
            while (walker.nextNode()) {
                nodes.push(walker.currentNode);
            }

            nodes.forEach(linkifyTextNode);
            root.dataset.leadbotLinksDone = "1";
        });
    }

    function bootLeadBotLinks() {
        linkifyLeadBotCards();
        setTimeout(linkifyLeadBotCards, 500);
        setTimeout(linkifyLeadBotCards, 1500);
        setTimeout(linkifyLeadBotCards, 3500);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bootLeadBotLinks);
    } else {
        bootLeadBotLinks();
    }
})();
</script>
<!-- LEADBOT CLICKABLE CARD LINKS END -->


<!-- LEADBOT MAPS APPLE CARD KILLER START -->
<script>
(function () {
    function killMapsAppleCards() {
        const badBits = [
            "maps.apple.com",
            "apple maps"
        ];

        const selectors = [
            ".lead-card",
            ".leadbot-card",
            ".leadbot-lead-card",
            ".lead-result-card",
            ".result-card",
            ".card",
            "article",
            "tr"
        ];

        selectors.forEach(function (selector) {
            document.querySelectorAll(selector).forEach(function (el) {
                const txt = (el.textContent || "").toLowerCase();
                const html = (el.innerHTML || "").toLowerCase();

                if (badBits.some(bit => txt.includes(bit) || html.includes(bit))) {
                    el.remove();
                }
            });
        });
    }

    function bootMapsAppleKiller() {
        killMapsAppleCards();
        setTimeout(killMapsAppleCards, 500);
        setTimeout(killMapsAppleCards, 1500);
        setTimeout(killMapsAppleCards, 3500);
        setTimeout(killMapsAppleCards, 7000);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bootMapsAppleKiller);
    } else {
        bootMapsAppleKiller();
    }
})();
</script>
<!-- LEADBOT MAPS APPLE CARD KILLER END -->






<!-- LEADBOT JS ONE DELETE BUTTON START -->
<script>
(function () {
    function cleanDomain(value) {
        value = String(value || "").trim().toLowerCase();
        value = value.replace(/^https?:\/\//, "");
        value = value.replace(/^www\./, "");
        value = value.split("/")[0].split("?")[0].split("#")[0];
        value = value.replace(/[),.;:]+$/g, "");
        return value.includes(".") ? value : "";
    }

    function getSelectedFile() {
        const params = new URLSearchParams(window.location.search);
        let file = params.get("file");

        if (!file) {
            const active = document.querySelector(".file-link.active");
            if (active) {
                const url = new URL(active.href, window.location.origin);
                file = url.searchParams.get("file");
            }
        }

        return file || "";
    }

    function addDeleteAndBlockButtons() {
        const selectedFile = getSelectedFile();

        if (!selectedFile || selectedFile === "leadbot_master.csv") {
            return;
        }

        document.querySelectorAll(".lead-card").forEach(function (card) {
            // Cards rendered with Block/Delete (.lead-card-manage) need no legacy links.
            if (card.querySelector(".lead-card-manage")) return;
            const domainEl = card.querySelector(".domain");
            const domain = cleanDomain(domainEl ? domainEl.textContent : "");

            if (!domain) return;

            if (!card.querySelector(".lead-delete-one-js")) {
                const del = document.createElement("a");
                del.className = "lead-delete-one-js";
                del.title = "Delete lead";
                del.textContent = "Delete";
                del.href = "/lead-bot/delete-row/" + encodeURIComponent(selectedFile) + "?domain=" + encodeURIComponent(domain);
                del.onclick = function () {
                    return confirm("Delete this lead from this export?");
                };
                card.appendChild(del);
            }

            if (!card.querySelector(".lead-block-one-js")) {
                const block = document.createElement("a");
                block.className = "lead-block-one-js";
                block.title = "Block domain";
                block.textContent = "Block";
                block.href = "/lead-bot/blocklist/user/add";
                block.dataset.domain = domain;
                card.appendChild(block);
            }
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", addDeleteAndBlockButtons);
    } else {
        addDeleteAndBlockButtons();
    }

    setTimeout(addDeleteAndBlockButtons, 250);
    setTimeout(addDeleteAndBlockButtons, 1000);
    setTimeout(addDeleteAndBlockButtons, 2500);
})();
</script>
<!-- LEADBOT JS ONE DELETE BUTTON END -->

<!-- LEADBOT DASHBOARD ACTION ROW MATCH LIVE SCAN START -->
<script>
(function () {
    function moveDashboardActions() {
        document.querySelectorAll(".lead-card").forEach(function (card) {
            const deleteBtn = card.querySelector(".lead-delete-one-js");
            const blockBtn = card.querySelector(".lead-block-one-js");

            if (!deleteBtn && !blockBtn) return;

            let row = card.querySelector(".leadbot-card-action-row");
            if (!row) {
                row = document.createElement("div");
                row.className = "leadbot-card-action-row";

                const reason = card.querySelector(".reason");
                if (reason && reason.parentNode === card) {
                    card.insertBefore(row, reason);
                } else {
                    card.appendChild(row);
                }
            }

            if (deleteBtn && deleteBtn.parentNode !== row) row.appendChild(deleteBtn);
            if (blockBtn && blockBtn.parentNode !== row) row.appendChild(blockBtn);
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", moveDashboardActions);
    } else {
        moveDashboardActions();
    }

    setTimeout(moveDashboardActions, 250);
    setTimeout(moveDashboardActions, 1000);
    setTimeout(moveDashboardActions, 2500);
})();
</script>
<!-- LEADBOT DASHBOARD ACTION ROW MATCH LIVE SCAN END -->


<!-- LEADBOT DASHBOARD NO CONFIRM BLOCK START -->
<script>
(function () {
    function closestLeadCard(el) {
        return el.closest(".lead-card") || el.closest(".card") || el.closest("article") || el.closest("tr");
    }

    document.addEventListener("click", function (event) {
        const btn = event.target.closest(".lead-block-one-js");

        if (!btn) return;

        event.preventDefault();
        event.stopPropagation();

        if (btn.dataset.busy === "1") return;

        const oldText = btn.textContent;
        const href = btn.getAttribute("href");
        const domain = btn.dataset.domain || "";

        if (!href || !domain) return;
        if (!window.confirm("Don't show " + domain + " in your future Lead Finder scans?")) return;

        btn.dataset.busy = "1";
        btn.textContent = "Blocking...";
        btn.style.opacity = "0.65";
        btn.style.pointerEvents = "none";

        // A CSRF token embedded at page-load time can go stale (see
        // /lead-bot/csrf-token's docstring in app.main) if any other tab
        // or page re-minted one for this session since. Fetching a fresh
        // one right before this POST -- falling back to the page-load
        // token if that fetch itself fails -- avoids that without
        // changing how tokens are issued, stored, or rotated.
        fetch("/lead-bot/csrf-token", { credentials: "same-origin", cache: "no-store" })
            .then(function (res) { return res.ok ? res.json() : null; })
            .then(function (data) { return (data && data.csrf_token) || window.LEADBOT_CSRF_TOKEN || ""; })
            .catch(function () { return window.LEADBOT_CSRF_TOKEN || ""; })
            .then(function (csrfToken) {
                return fetch(href, {
                    method: "POST",
                    cache: "no-store",
                    credentials: "same-origin",
                    body: new URLSearchParams({
                        domain: domain,
                        csrf_token: csrfToken
                    })
                });
            })
            .then(function (response) {
                if (!response.ok) throw new Error("Block request failed");

                // Only flip to the success state after the backend has
                // confirmed the block actually happened -- setting this
                // before the request resolves is what let a failed block
                // still show "Blocked" in production.
                btn.textContent = "Blocked";

                const card = closestLeadCard(btn);

                if (card) {
                    card.style.transition = "opacity .18s ease, transform .18s ease, max-height .25s ease, margin .25s ease, padding .25s ease";
                    card.style.opacity = "0";
                    card.style.transform = "translateY(4px)";
                    card.style.maxHeight = "0";
                    card.style.marginTop = "0";
                    card.style.marginBottom = "0";
                    card.style.paddingTop = "0";
                    card.style.paddingBottom = "0";
                    card.style.overflow = "hidden";

                    setTimeout(function () {
                        card.remove();
                    }, 260);
                }
            })
            .catch(function () {
                btn.dataset.busy = "0";
                btn.textContent = oldText || "Block";
                btn.style.opacity = "";
                btn.style.pointerEvents = "";
                alert("Block failed. Try again.");
            });
    }, true);
})();
</script>
<!-- LEADBOT DASHBOARD NO CONFIRM BLOCK END -->


<!-- LEADBOT SEO SNAPSHOT UNDER ADDRESS START -->
<!-- Real SEO Snapshot is rendered server-side from CSV fields only. No fake placeholder. -->
<!-- LEADBOT SEO SNAPSHOT UNDER ADDRESS END -->


<!-- LEADBOT CARD BUTTON LAYOUT CLEANUP START -->
<script>
(function () {
    function isSaveButton(button) {
        if (!button) return false;

        const text = String(button.textContent || button.value || "").trim().toLowerCase();

        return (
            text === "save details" ||
            text === "save contact info" ||
            text === "save address" ||
            text.includes("save details") ||
            text.includes("save contact") ||
            text.includes("save address")
        );
    }

    function moveSaveDetailsAboveSiteTitle(card) {
        const seoBox = card.querySelector(".leadbot-seo-snapshot");
        const addressBox = card.querySelector(".lead-address-box");

        if (!seoBox && !addressBox) return;

        const buttons = Array.from(card.querySelectorAll("button, input[type='submit']"))
            .filter(isSaveButton);

        if (!buttons.length) return;

        let row = card.querySelector(".leadbot-save-details-row");

        if (!row) {
            row = document.createElement("div");
            row.className = "leadbot-save-details-row";
        }

        buttons.forEach(function (button) {
            if (button.closest(".leadbot-save-details-row")) return;
            row.appendChild(button);
        });

        if (seoBox && row.parentNode !== card) {
            seoBox.insertAdjacentElement("beforebegin", row);
        } else if (addressBox && row.parentNode !== card) {
            addressBox.insertAdjacentElement("afterend", row);
        }
    }

    function cleanLeadBotCardLayout() {
        document.querySelectorAll(".lead-card, .card, article").forEach(function (card) {
            moveSaveDetailsAboveSiteTitle(card);
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", cleanLeadBotCardLayout);
    } else {
        cleanLeadBotCardLayout();
    }

    setTimeout(cleanLeadBotCardLayout, 300);
    setTimeout(cleanLeadBotCardLayout, 1000);
    setTimeout(cleanLeadBotCardLayout, 2500);
    setTimeout(cleanLeadBotCardLayout, 300);
    setTimeout(cleanLeadBotCardLayout, 1200);
    setTimeout(cleanLeadBotCardLayout, 2500);
})();
</script>
<!-- LEADBOT CARD BUTTON LAYOUT CLEANUP END -->


<!-- LEADBOT SELECTED EXPORT FALLBACK LOADER START -->
<script>
(function () {
    if (window.__leadbotSelectedExportFallbackInstalled) return;
    window.__leadbotSelectedExportFallbackInstalled = true;

    function loadSelectedExportIfEmpty() {
        try {
            const params = new URLSearchParams(window.location.search || "");
            const selectedFile = params.get("file");

            if (!selectedFile) return;

            const emptyBox = document.querySelector("#results .empty, .empty");
            const leadsBox = document.querySelector("#results .leads, .leads");
            const alreadyHasCards = document.querySelector(".lead-card");

            if (alreadyHasCards) return;

            if (!emptyBox && leadsBox && leadsBox.children.length > 0) return;

            let pageToken = "";
            try { pageToken = JSON.parse((document.getElementById("actiiCrmConfig") || {}).textContent || '""'); } catch (_) {}
            fetch("/lead-bot/cards/" + encodeURIComponent(selectedFile), {
                cache: "no-store",
                credentials: "same-origin",
                // Keep this page's form token valid (see /lead-bot/cards).
                headers: pageToken ? {"X-LeadBot-CSRF": String(pageToken)} : {}
            })
            .then(function (res) {
                // 401/403/404 (denied, forbidden, missing) and any redirect
                // (e.g. to /login) must never be treated as card content --
                // only a real 200 direct response can be injected.
                if (!res.ok || res.redirected) {
                    return null;
                }
                return res.text();
            })
            .then(function (html) {
                if (html === null) return;

                html = String(html || "").trim();

                if (!html || html.indexOf("Selected export not found") !== -1 || html.indexOf("Could not load selected export") !== -1) {
                    return;
                }

                if (html.indexOf("lead-card") === -1) {
                    return;
                }

                let target = leadsBox;

                if (!target) {
                    const results = document.querySelector("#results");
                    if (results) {
                        target = document.createElement("div");
                        target.className = "leads";
                        results.appendChild(target);
                    }
                }

                if (target) {
                    target.innerHTML = html;
                    if (emptyBox) emptyBox.remove();
                }
            })
            .catch(function (err) {
                console.log("LeadBot selected export fallback failed:", err);
            });
        } catch (err) {
            console.log("LeadBot selected export fallback error:", err);
        }
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", loadSelectedExportIfEmpty);
    } else {
        loadSelectedExportIfEmpty();
    }
})();
</script>
<!-- LEADBOT SELECTED EXPORT FALLBACK LOADER END -->


<!-- LEADBOT DIRECT EXPORT DELETE BUTTONS START -->
<script>
(function () {
    if (window.__leadbotDirectExportDeleteButtonsInstalled) return;
    window.__leadbotDirectExportDeleteButtonsInstalled = true;

    function selectedFile() {
        const params = new URLSearchParams(window.location.search || "");
        return params.get("file") || "";
    }

    function filenameFromRow(row) {
        const csv = row.querySelector('.export-csv-link[href*="/lead-bot/export/"]');

        if (csv) {
            const href = csv.getAttribute("href") || "";
            const parts = href.split("/lead-bot/export/");

            if (parts.length > 1) {
                return decodeURIComponent(parts[1].split("?")[0].split("#")[0]);
            }
        }

        const file = row.querySelector('.file-link[href*="file="]');

        if (file) {
            try {
                const url = new URL(file.href, window.location.origin);
                return url.searchParams.get("file") || "";
            } catch (err) {}
        }

        return "";
    }

    function removeRow(row) {
        row.style.transition = "opacity .18s ease, transform .18s ease, max-height .25s ease, margin .25s ease, padding .25s ease";
        row.style.opacity = "0";
        row.style.transform = "translateY(4px)";
        row.style.maxHeight = "0";
        row.style.marginTop = "0";
        row.style.marginBottom = "0";
        row.style.paddingTop = "0";
        row.style.paddingBottom = "0";
        row.style.overflow = "hidden";

        setTimeout(function () {
            row.remove();
        }, 260);
    }

    function installExportDeleteButtons() {
        document.querySelectorAll(".export-file-row").forEach(function (row) {
            if (row.querySelector(".export-delete-link")) return;

            const filename = filenameFromRow(row);
            if (!filename) return;

            const btn = document.createElement("a");
            btn.className = "export-delete-link";
            btn.textContent = "Remove";
            btn.title = "Delete this export";
            btn.href = "/lead-bot/delete-export/" + encodeURIComponent(filename);

            btn.addEventListener("click", function (event) {
                event.preventDefault();
                event.stopPropagation();

                if (btn.dataset.busy === "1") return;
btn.dataset.busy = "1";
                btn.textContent = "Deleted";
                btn.style.opacity = "0.65";
                btn.style.pointerEvents = "none";

                fetch(btn.href, {
                    method: "POST",
                    cache: "no-store",
                    credentials: "same-origin",
                    redirect: "follow",
                    body: new URLSearchParams({ csrf_token: window.LEADBOT_CSRF_TOKEN || "" })
                })
                .then(function () {
                    if (selectedFile() === filename) {
                        window.location.href = "/lead-bot";
                        return;
                    }

                    removeRow(row);
                })
                .catch(function () {
                    btn.dataset.busy = "0";
                    btn.textContent = "Remove";
                    btn.style.opacity = "";
                    btn.style.pointerEvents = "";
                    alert("Delete failed. Try again.");
                });
            }, true);

            row.appendChild(btn);
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", installExportDeleteButtons);
    } else {
        installExportDeleteButtons();
    }

    setTimeout(installExportDeleteButtons, 300);
    setTimeout(installExportDeleteButtons, 1000);
    setTimeout(installExportDeleteButtons, 300);
    setTimeout(installExportDeleteButtons, 1200);
    setTimeout(installExportDeleteButtons, 2500);
})();
</script>

<style>
.export-file-row {
    grid-template-columns: minmax(0, 1fr) auto auto !important;
}

.export-delete-link {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    min-height: 28px !important;
    padding: 6px 9px !important;
    border-radius: 999px !important;
    background: #fee2e2 !important;
    color: #991b1b !important;
    font-size: 10px !important;
    font-weight: 950 !important;
    line-height: 1 !important;
    text-decoration: none !important;
    border: 1px solid #fecaca !important;
    box-shadow: 0 6px 14px rgba(153, 27, 27, .10) !important;
    cursor: pointer !important;
    white-space: nowrap !important;
    flex: 0 0 auto !important;
}

.export-delete-link:hover {
    background: #fecaca !important;
    color: #7f1d1d !important;
    text-decoration: none !important;
}
</style>
<!-- LEADBOT DIRECT EXPORT DELETE BUTTONS END -->



<!-- Removed duplicate sidebar repair block: <!-- LEADBOT RESTORE OPEN DESKTOP LINKS START 





<!-- LEADBOT FINAL PAGE 1 REFERENCE SORT OVERRIDE START -->
<script>
(function () {
    if (window.__leadbotFinalPageOneReferenceSortInstalled) return;
    window.__leadbotFinalPageOneReferenceSortInstalled = true;

    function getPagePosition(card) {
        const text = card.textContent || "";

        const pageMatch = text.match(/Page\s+(\d+)/i);
        const posMatch = text.match(/Position\s+(\d+)/i);

        return {
            page: pageMatch ? parseInt(pageMatch[1], 10) : 9999,
            pos: posMatch ? parseInt(posMatch[1], 10) : 9999
        };
    }

    function addReferenceBadge(card) {
        const badges = card.querySelector(".badges");
        if (!badges) return;
        if (badges.querySelector(".leadbot-page-one-reference-note")) return;

        const badge = document.createElement("span");
        badge.className = "leadbot-page-one-reference-note";
        badge.textContent = "Page 1 Reference";
        badges.appendChild(badge);
    }

    function finalSortLeadCards() {
        const container = document.querySelector("#results .leads, .leads");
        if (!container) return;

        const cards = Array.from(container.querySelectorAll("article.lead-card"));
        if (!cards.length) return;

        cards.forEach(function (card) {
            const pp = getPagePosition(card);

            // Top 5 page-one results are usually winners/reference noise.
            if (pp.page === 1 && pp.pos >= 1 && pp.pos <= 5) {
                card.style.display = "none";
                card.dataset.leadbotHiddenPageOneTopFive = "1";
                return;
            }

            card.style.display = "";

            // Keep lower page-one results only as bottom reference.
            if (pp.page === 1) {
                card.dataset.leadbotPageOneReference = "1";
                addReferenceBadge(card);
            }
        });

        const visible = cards.filter(function (card) {
            return card.style.display !== "none";
        });

        visible.sort(function (a, b) {
            const aa = getPagePosition(a);
            const bb = getPagePosition(b);

            const aPageOne = aa.page === 1;
            const bPageOne = bb.page === 1;

            // Push all remaining page-one cards to the end.
            if (aPageOne && !bPageOne) return 1;
            if (!aPageOne && bPageOne) return -1;

            if (aa.page !== bb.page) return aa.page - bb.page;
            if (aa.pos !== bb.pos) return aa.pos - bb.pos;

            return 0;
        });

        visible.forEach(function (card) {
            container.appendChild(card);
        });
    }

    function bootFinalSort() {
        finalSortLeadCards();
        setTimeout(finalSortLeadCards, 250);
        setTimeout(finalSortLeadCards, 1000);
        setTimeout(finalSortLeadCards, 2500);
        setTimeout(finalSortLeadCards, 5000);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bootFinalSort);
    } else {
        bootFinalSort();
    }

    setTimeout(finalSortLeadCards, 300);
    setTimeout(finalSortLeadCards, 1200);
    setTimeout(finalSortLeadCards, 2500);
})();
</script>

<style>
.leadbot-page-one-reference-note {
    background: #fef3c7 !important;
    color: #92400e !important;
    border-color: #fcd34d !important;
}
</style>
<!-- LEADBOT FINAL PAGE 1 REFERENCE SORT OVERRIDE END -->




<!-- LEADBOT AUTO COMPLETE DETAILS ON DASHBOARD START -->
<script>
(function () {
    if (window.__leadbotAutoCompleteDetailsInstalled) return;
    window.__leadbotAutoCompleteDetailsInstalled = true;

    function currentFile() {
        try {
            const params = new URLSearchParams(window.location.search || "");
            let file = params.get("file") || "";

            if (!file) {
                const active = document.querySelector(".file-link.active");
                if (active) {
                    const url = new URL(active.href, window.location.origin);
                    file = url.searchParams.get("file") || "";
                }
            }

            return file;
        } catch (err) {
            return "";
        }
    }

    function hasMissingAddresses() {
        const bodyText = String(document.body ? document.body.innerText || "" : "").toLowerCase();

        if (
            bodyText.includes("address not found") ||
            bodyText.includes("address missing") ||
            bodyText.includes("missing address") ||
            bodyText.includes("complete addresses")
        ) {
            return true;
        }

        const addressFields = Array.from(document.querySelectorAll(
            'input[name*="address" i], textarea[name*="address" i], input[id*="address" i], textarea[id*="address" i]'
        ));

        return addressFields.some(function (field) {
            return !String(field.value || "").trim();
        });
    }

    function autoCompleteDetails() {
        try {
            const file = currentFile();
            if (!file || file === "leadbot_master.csv") return;

            const lowerFile = String(file).toLowerCase();

            // Important money guard:
            // fresh/raw export can auto-complete.
            // already-enriched export must NOT auto-run again on refresh.
            if (lowerFile.includes("_enriched_")) {
                console.log("LeadBot auto Enrich Website Details skipped enriched export:", file);
                return;
            }

            const params = new URLSearchParams(window.location.search || "");
            if (params.get("details") === "running") return;
            if (params.get("addresses") === "complete") return;

            if (!hasMissingAddresses()) return;

            const storageKey = "leadbot:auto-complete-addresses:" + file;
            try {
                if (window.localStorage && localStorage.getItem(storageKey) === "done") {
                    console.log("LeadBot auto Enrich Website Details already attempted:", file);
                    return;
                }
            } catch (err) {}

            if (window.__leadbotAutoCompleteDetailsStartedThisLoad) return;
            window.__leadbotAutoCompleteDetailsStartedThisLoad = true;

            try {
                if (window.localStorage) localStorage.setItem(storageKey, "done");
            } catch (err) {}

            const url = "/lead-bot/complete-details/" + encodeURIComponent(file);

            console.log("LeadBot auto Enrich Website Details running on fresh export:", file);

            fetch(url, {
                method: "POST",
                credentials: "same-origin",
                cache: "no-store",
                redirect: "follow",
                body: new URLSearchParams({
                    csrf_token: window.LEADBOT_CSRF_TOKEN || ""
                })
            }).then(function () {
                const nextUrl = "/lead-bot?file=" + encodeURIComponent(file) + "&addresses=complete#results";
                window.location.href = nextUrl;
            }).catch(function (err) {
                console.log("LeadBot auto Enrich Website Details failed:", err);
            });
        } catch (err) {
            console.log("LeadBot auto Enrich Website Details error:", err);
        }
    }

    function bootAutoCompleteDetails() {
        // Enrichment is deliberately user-initiated through the Complete Details control.
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bootAutoCompleteDetails);
    } else {
        bootAutoCompleteDetails();
    }
})();
</script>
<!-- LEADBOT AUTO COMPLETE DETAILS ON DASHBOARD END -->




<!-- LEADBOT FLASHY EXPORT DELETE START -->
<script>
(function () {
    if (window.__leadbotFlashyExportDeleteInstalled) return;
    window.__leadbotFlashyExportDeleteInstalled = true;

    function closestRow(el) {
        return el.closest(".export-file-row") || el.closest("li") || el.parentElement;
    }

    function wireFlashyExportDeletes() {
        const buttons = document.querySelectorAll(".export-delete, .export-delete-link, a[href*='/lead-bot/delete-export/'], a[href*='delete_export']");

        buttons.forEach(function (btn) {
            if (btn.dataset.flashyExportDeleteWired === "1") return;
            btn.dataset.flashyExportDeleteWired = "1";

            btn.addEventListener("click", function (event) {
                const href = btn.getAttribute("href") || btn.dataset.href || "";
                if (!href || href === "#") return;

                event.preventDefault();
                event.stopPropagation();

                const row = closestRow(btn);
                const oldText = btn.textContent;

                btn.textContent = "Removing";
                btn.style.pointerEvents = "none";

                if (row) row.classList.add("is-removing");

                fetch(href, {
                    method: "POST",
                    credentials: "same-origin",
                    cache: "no-store",
                    redirect: "follow",
                    body: new URLSearchParams({ csrf_token: window.LEADBOT_CSRF_TOKEN || "" })
                }).then(function () {
                    if (row) {
                        row.classList.remove("is-removing");
                        row.classList.add("is-removed");
                        setTimeout(function () {
                            row.remove();
                        }, 240);
                    }
                }).catch(function (err) {
                    console.log("LeadBot flashy export delete failed:", err);

                    if (row) row.classList.remove("is-removing");
                    btn.textContent = oldText || "Remove";
                    btn.style.pointerEvents = "";
                    alert("Could not remove export. Try again.");
                });
            }, true);
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", wireFlashyExportDeletes);
    } else {
        wireFlashyExportDeletes();
    }

    setTimeout(wireFlashyExportDeletes, 300);
    setTimeout(wireFlashyExportDeletes, 1200);
    setTimeout(wireFlashyExportDeletes, 2500);
})();
</script>
<!-- LEADBOT FLASHY EXPORT DELETE END -->
















<!-- LEADBOT MODERN LEAD DELETE UI START -->
<script>
(function () {
    if (window.__leadbotModernLeadDeleteUiInstalled) return;
    window.__leadbotModernLeadDeleteUiInstalled = true;

    function cleanDomain(value) {
        value = String(value || "").trim().toLowerCase();
        value = value.replace(/^https?:\/\//, "");
        value = value.replace(/^www\./, "");
        value = value.split("/")[0].split("?")[0].split("#")[0];
        value = value.replace(/[),.;:]+$/g, "");
        return value.includes(".") ? value : "";
    }

    function selectedFile() {
        const params = new URLSearchParams(window.location.search || "");
        let file = params.get("file") || "";

        if (!file) {
            const active = document.querySelector(".file-link.active");
            if (active) {
                try {
                    const url = new URL(active.href, window.location.origin);
                    file = url.searchParams.get("file") || "";
                } catch (err) {}
            }
        }

        return file;
    }

    function cardFromButton(btn) {
        return btn.closest(".lead-card") || btn.closest(".card") || btn.closest("article");
    }

    function domainFromCard(card) {
        if (!card) return "";

        const domainEl = card.querySelector(".domain");
        const domainText = domainEl ? domainEl.textContent : "";

        return cleanDomain(domainText);
    }

    document.addEventListener("click", function (event) {
        const btn = event.target.closest(".lead-delete-one-js");

        if (!btn) return;

        event.preventDefault();
        event.stopPropagation();

        const card = cardFromButton(btn);
        const file = selectedFile();
        const domain = domainFromCard(card);
        // Google Maps cards are keyed by their stable listing ID, not domain.
        const listingKey = card && card.dataset ? (card.dataset.listingKey || "") : "";

        if (!file || (!domain && !listingKey)) {
            btn.classList.add("is-deleting");
            btn.textContent = "Missing info";
            setTimeout(function () {
                btn.classList.remove("is-deleting");
                btn.textContent = "Delete";
            }, 1200);
            return false;
        }

        btn.dataset.originalText = btn.dataset.originalText || btn.textContent || "Delete";
        btn.classList.add("is-deleting");
        btn.textContent = "Deleting...";
        btn.style.pointerEvents = "none";

        if (card) {
            card.classList.add("is-delete-starting");
        }

        fetch(
            "/lead-bot/delete-row-safe?filename=" + encodeURIComponent(file) + "&domain=" + encodeURIComponent(domain) + (listingKey ? "&listing_key=" + encodeURIComponent(listingKey) : "") + "&csrf_token=" + encodeURIComponent(window.LEADBOT_CSRF_TOKEN || ""),
            {
                method: "POST",
                cache: "no-store",
                credentials: "same-origin"
            }
        )
        .then(function (res) {
            return res.json().then(function (data) {
                return { ok: res.ok, data: data };
            });
        })
        .then(function (result) {
            if (!result.ok || !result.data || !result.data.ok) {
                throw new Error((result.data && result.data.error) || "Delete failed.");
            }

            btn.classList.remove("is-deleting");
            btn.classList.add("is-deleted");
            btn.textContent = "Deleted";

            if (card) {
                card.classList.remove("is-delete-starting");
                card.classList.add("is-delete-success");

                setTimeout(function () {
                    card.classList.add("is-delete-removing");
                }, 260);

                setTimeout(function () {
                    card.remove();
                }, 620);
            }
        })
        .catch(function (err) {
            btn.classList.remove("is-deleting", "is-deleted");
            btn.textContent = "Failed";
            btn.style.pointerEvents = "";

            if (card) {
                card.classList.remove("is-delete-starting", "is-delete-success", "is-delete-removing");
            }

            setTimeout(function () {
                btn.textContent = btn.dataset.originalText || "Delete";
            }, 1200);

            alert("Delete failed: " + err.message);
        });

        return false;
    }, true);
})();
</script>
<!-- LEADBOT MODERN LEAD DELETE UI END -->


<!-- LEADBOT MODERN EXPORT DELETE UI START -->
<script>
(function () {
    if (window.__leadbotModernExportDeleteUiInstalled) return;
    window.__leadbotModernExportDeleteUiInstalled = true;

    function exportRowFromButton(btn) {
        return btn.closest(".export-file-row") || btn.closest("li") || btn.closest("div");
    }

    function getDeleteUrl(btn) {
        var url =
            btn.getAttribute("href") ||
            btn.getAttribute("data-url") ||
            btn.getAttribute("data-delete-url") ||
            "";

        if (!url) {
            var form = btn.closest("form");
            if (form) url = form.getAttribute("action") || "";
        }

        return url;
    }

    function setButtonText(btn, text) {
        if (!btn) return;

        if (!btn.dataset.originalHtml) {
            btn.dataset.originalHtml = btn.innerHTML || "×";
        }

        btn.textContent = text;
    }

    document.addEventListener("click", function (event) {
        var btn = event.target.closest(".export-delete, .export-delete-link, a[href*='delete-export'], a[href*='delete_export'], a[href*='delete-file'], a[href*='delete_file']");
        if (event.target.closest(".lead-delete-one-js, .lead-delete-one, .lead-card")) return;

        if (!btn) return;

        event.preventDefault();
        event.stopPropagation();
        event.stopImmediatePropagation();

        if (btn.__leadbotExportDeleteBusy) return false;

        if (!window.confirm("Delete this export and its saved metadata? This cannot be undone.")) {
            return false;
        }

        btn.__leadbotExportDeleteBusy = true;

        var url = getDeleteUrl(btn);
        var row = exportRowFromButton(btn);

        if (!url) {
            setButtonText(btn, "!");
            setTimeout(function () {
                btn.innerHTML = btn.dataset.originalHtml || "×";
            }, 1000);
            return false;
        }

        btn.classList.add("is-deleting");
        setButtonText(btn, "…");
        btn.style.pointerEvents = "none";

        if (row) {
            row.classList.add("is-export-delete-starting");
        }

        function restoreDeleteButtonAndRow() {
            btn.__leadbotExportDeleteBusy = false;
            btn.classList.remove("is-deleting", "is-deleted");
            btn.style.pointerEvents = "";
            setButtonText(btn, "!");
            if (row) {
                row.classList.remove(
                    "is-export-delete-starting",
                    "is-export-delete-success",
                    "is-export-delete-removing"
                );
            }

            setTimeout(function () {
                btn.innerHTML = btn.dataset.originalHtml || "×";
            }, 1200);
        }

        // A CSRF token embedded at page-load time can go stale (see
        // /lead-bot/csrf-token's docstring in app.main) if any other tab
        // or page re-minted one for this session since. Fetching a fresh
        // one right before this POST -- falling back to the page-load
        // token if that fetch itself fails -- avoids that without
        // changing how tokens are issued, stored, or rotated.
        fetch("/lead-bot/csrf-token", { credentials: "same-origin", cache: "no-store" })
            .then(function (res) { return res.ok ? res.json() : null; })
            .then(function (data) { return (data && data.csrf_token) || window.LEADBOT_CSRF_TOKEN || ""; })
            .catch(function () { return window.LEADBOT_CSRF_TOKEN || ""; })
            .then(function (csrfToken) {
                return fetch(url, {
                    method: "POST",
                    cache: "no-store",
                    credentials: "same-origin",
                    redirect: "follow",
                    body: new URLSearchParams({ csrf_token: csrfToken })
                });
            })
            .then(function (res) {
                if (!res.ok) {
                    var err = new Error(
                        res.status === 403
                            ? "You do not have permission to delete this export."
                            : "Could not delete this export. Please try again."
                    );
                    err.status = res.status;
                    throw err;
                }

                btn.classList.remove("is-deleting");
                btn.classList.add("is-deleted");
                setButtonText(btn, "✓");

                if (row) {
                    row.classList.remove("is-export-delete-starting");
                    row.classList.add("is-export-delete-success");

                    setTimeout(function () {
                        row.classList.add("is-export-delete-removing");
                    }, 240);

                    setTimeout(function () {
                        row.remove();
                    }, 620);
                }
            })
            .catch(function (err) {
                // Never remove the row here -- only the success branch
                // above does that. A failed delete always leaves the row
                // visible and the button restored to its normal state.
                restoreDeleteButtonAndRow();
                alert((err && err.message) || "Export delete failed.");
            });

        return false;
    }, true);
})();
</script>
<!-- LEADBOT MODERN EXPORT DELETE UI END -->




<!-- LEADBOT HIDE EXPORT X ONLY KEEP REMOVE START -->
<script>
(function () {
    if (window.__leadbotHideExportXOnlyKeepRemoveInstalled) return;
    window.__leadbotHideExportXOnlyKeepRemoveInstalled = true;

    function hideOnlyExportXButtons() {
        document.querySelectorAll("#run-lead-bot .export-delete-x").forEach(function (btn) {
            try { btn.remove(); } catch (e) {}
        });
    }

    hideOnlyExportXButtons();

    if (window.MutationObserver) {
        const observer = new MutationObserver(hideOnlyExportXButtons);
        observer.observe(document.documentElement, {
            childList: true,
            subtree: true
        });
    }

    setTimeout(hideOnlyExportXButtons, 100);
    setTimeout(hideOnlyExportXButtons, 500);
    setTimeout(hideOnlyExportXButtons, 1500);
    setTimeout(hideOnlyExportXButtons, 300);
    setTimeout(hideOnlyExportXButtons, 1200);
    setTimeout(hideOnlyExportXButtons, 2500);
})();
</script>
<!-- LEADBOT HIDE EXPORT X ONLY KEEP REMOVE END -->


<!-- LEADBOT DASHBOARD ADDRESS LIVE FILL START -->
<script>
(function () {
    if (window.__leadbotDashboardAddressLiveFillInstalled) return;
    window.__leadbotDashboardAddressLiveFillInstalled = true;

    const params = new URLSearchParams(window.location.search || "");
    const file = params.get("file") || "";

    if (!file) return;

    function normalizeDomain(value) {
        return String(value || "")
            .trim()
            .toLowerCase()
            .replace(/^https?:\/\//, "")
            .replace(/^www\./, "")
            .split("/")[0]
            .split("?")[0]
            .split("#")[0]
            .replace(/[^\w.-]/g, "");
    }

    function splitCsvLine(line) {
        const out = [];
        let current = "";
        let inQuotes = false;

        for (let i = 0; i < line.length; i++) {
            const ch = line[i];

            if (ch === '"' && line[i + 1] === '"') {
                current += '"';
                i++;
                continue;
            }

            if (ch === '"') {
                inQuotes = !inQuotes;
                continue;
            }

            if (ch === "," && !inQuotes) {
                out.push(current);
                current = "";
                continue;
            }

            current += ch;
        }

        out.push(current);
        return out;
    }

    function parseCsv(text) {
        const lines = String(text || "")
            /* NOTE: this page is built from a NON-raw Python triple-quoted
               string literal (see: page = at the top of
               render_lead_dashboard). Python decodes backslash-r and
               backslash-n inside that literal into a real carriage return
               and a real newline, so a single-backslash regex here emitted
               an actual line terminator INSIDE a JS regex literal. Browsers
               reject that with "Invalid regular expression: missing /",
               which killed this entire script block. The doubled
               backslashes below survive Python's decoding and reach the
               browser as the intended two-character escapes. Other regex
               escapes used on this page (backslash-s, backslash-d,
               backslash-dot) are not valid Python escapes, so Python leaves
               them untouched -- only backslash-r and backslash-n need
               doubling. */
            .split(/\\r?\\n/)
            .filter(function (line) { return line.trim(); });

        if (lines.length < 2) return [];

        const headers = splitCsvLine(lines[0]).map(function (h) {
            return String(h || "").trim();
        });

        return lines.slice(1).map(function (line) {
            const values = splitCsvLine(line);
            const row = {};

            headers.forEach(function (h, index) {
                row[h] = values[index] || "";
            });

            return row;
        });
    }

    function firstValue(row, names) {
        for (const name of names) {
            const value = String(row[name] || "").trim();
            if (value && !["not found", "none", "null", "nan"].includes(value.toLowerCase())) {
                return value;
            }
        }
        return "";
    }

    function cardDomain(card) {
        const hiddenDomain = card.querySelector('input[name="domain"], input[name="Domain"]');
        if (hiddenDomain && hiddenDomain.value) return normalizeDomain(hiddenDomain.value);

        const domainEl = card.querySelector(".domain a, .domain");
        if (domainEl) return normalizeDomain(domainEl.textContent || domainEl.href || "");

        const websiteInput = card.querySelector('input[name="website"], input[name="Website"], input[name="url"], input[name="URL"]');
        if (websiteInput && websiteInput.value) return normalizeDomain(websiteInput.value);

        return "";
    }

    function updateDashboardFromRows(rows) {
        const byDomain = {};

        rows.forEach(function (row) {
            const domain = normalizeDomain(
                firstValue(row, ["domain", "Domain", "website", "Website", "url", "URL"])
            );

            if (!domain) return;

            const address = firstValue(row, [
                "address",
                "Address",
                "full_address",
                "business_address",
                "formatted_address",
                "street_address",
                "place_address"
            ]);

            if (address) {
                byDomain[domain] = address;
            }
        });

        let changed = 0;

        document.querySelectorAll(".lead-card").forEach(function (card) {
            const domain = cardDomain(card);
            if (!domain) return;

            const address = byDomain[domain];
            if (!address) return;

            const input = card.querySelector('.lead-address-box input[name="address"], input[name="address"]');
            if (!input) return;

            const current = String(input.value || "").trim();
            if (current && current.toLowerCase() !== "not found") return;

            input.value = address;
            input.dispatchEvent(new Event("input", { bubbles: true }));
            input.dispatchEvent(new Event("change", { bubbles: true }));

            const box = input.closest(".lead-address-box") || input.parentElement;
            if (box) {
                box.classList.add("leadbot-address-live-filled");
                setTimeout(function () {
                    box.classList.remove("leadbot-address-live-filled");
                }, 4500);
            }

            changed++;
        });

        if (changed) {
            console.log("LeadBot address live fill updated", changed, "card(s).");
        }

        return changed;
    }

    async function pollCsv() {
        try {
            const res = await fetch("/lead-bot/export/" + encodeURIComponent(file), {
                cache: "no-store",
                credentials: "same-origin"
            });

            if (!res.ok) return;

            const csv = await res.text();
            const rows = parseCsv(csv);
            updateDashboardFromRows(rows);
        } catch (err) {
            console.log("LeadBot address live fill skipped:", err && err.message ? err.message : err);
        }
    }

    pollCsv();

    let runs = 0;
    const maxRuns = 120; // about 10 minutes at 5 seconds

    const timer = setInterval(function () {
        runs++;
        pollCsv();

        if (runs >= maxRuns) {
            clearInterval(timer);
        }
    }, 5000);
})();
</script>

<style>
.leadbot-address-live-filled {
    animation: leadbotAddressLiveFilledFlash 2.2s ease-out 1;
}

@keyframes leadbotAddressLiveFilledFlash {
    0% {
        background: #dcfce7;
        box-shadow: 0 0 0 0 rgba(34, 197, 94, .28);
    }
    55% {
        background: #f0fdf4;
        box-shadow: 0 0 0 6px rgba(34, 197, 94, .10);
    }
    100% {
        background: inherit;
        box-shadow: none;
    }
}
</style>
<!-- LEADBOT DASHBOARD ADDRESS LIVE FILL END -->


<!-- LEADBOT CLEAN TWO CLICK DELETE CONFIRM START -->
<script>
(function () {
    if (window.__leadbotCleanTwoClickDeleteConfirmInstalled) return;
    window.__leadbotCleanTwoClickDeleteConfirmInstalled = true;

    function selectedFile() {
        try {
            return new URLSearchParams(window.location.search || "").get("file") || "";
        } catch (err) {
            return "";
        }
    }

    function normalizeDomain(value) {
        return String(value || "")
            .trim()
            .toLowerCase()
            .replace(/^https?:\/\//, "")
            .replace(/^www\./, "")
            .split("/")[0]
            .split("?")[0]
            .split("#")[0];
    }

    function domainFromButton(btn) {
        if (!btn) return "";

        const dataDomain = btn.getAttribute("data-domain") || btn.dataset.domain || "";
        if (dataDomain) return normalizeDomain(dataDomain);

        try {
            const href = btn.getAttribute("href") || "";
            const url = new URL(href, window.location.origin);
            const domain = url.searchParams.get("domain") || "";
            if (domain) return normalizeDomain(domain);
        } catch (err) {}

        const card = btn.closest(".lead-card, article.card, .card");
        if (!card) return "";

        const hidden = card.querySelector('input[name="domain"], input[name="Domain"]');
        if (hidden && hidden.value) return normalizeDomain(hidden.value);

        const domainEl = card.querySelector(".domain a, .domain");
        if (domainEl) return normalizeDomain(domainEl.textContent || domainEl.href || "");

        const siteInput = card.querySelector('input[name="website"], input[name="url"], input[name="Website"], input[name="URL"]');
        if (siteInput && siteInput.value) return normalizeDomain(siteInput.value);

        return "";
    }

    function resetButton(btn) {
        if (!btn || btn.dataset.deleteBusy === "1") return;
        btn.dataset.deleteArmed = "0";
        btn.textContent = btn.dataset.originalText || "Delete";
        btn.classList.remove("leadbot-delete-armed");
    }

    document.addEventListener("click", function (event) {
        const btn = event.target.closest(".lead-delete-one-js, .lead-delete-one");
        if (!btn) return;

        // Kill the old inline onclick confirm before it reaches the button.
        event.preventDefault();
        event.stopPropagation();
        event.stopImmediatePropagation();

        if (btn.dataset.deleteBusy === "1") return false;

        btn.dataset.originalText = btn.dataset.originalText || btn.textContent || "Delete";

        if (btn.dataset.deleteArmed !== "1") {
            btn.dataset.deleteArmed = "1";
            btn.textContent = "Sure?";
            btn.classList.add("leadbot-delete-armed");

            clearTimeout(btn.__leadbotDeleteResetTimer);
            btn.__leadbotDeleteResetTimer = setTimeout(function () {
                resetButton(btn);
            }, 4000);

            return false;
        }

        clearTimeout(btn.__leadbotDeleteResetTimer);

        const file = selectedFile();
        const card = btn.closest(".lead-card, article.card, .card");
        // Google Maps cards are keyed by their stable listing ID, not domain.
        const listingKey = card && card.dataset ? (card.dataset.listingKey || "") : "";
        const domain = listingKey ? "" : domainFromButton(btn);

        if (!file || (!domain && !listingKey)) {
            resetButton(btn);
            alert("Could not delete this lead because the file or domain was missing.");
            return false;
        }

        btn.dataset.deleteBusy = "1";
        btn.textContent = "Deleting...";
        btn.classList.add("is-deleting");

        fetch("/lead-bot/delete-row-safe?filename=" + encodeURIComponent(file) + "&domain=" + encodeURIComponent(domain) + (listingKey ? "&listing_key=" + encodeURIComponent(listingKey) : "") + "&csrf_token=" + encodeURIComponent(window.LEADBOT_CSRF_TOKEN || ""), {
            method: "POST",
            credentials: "same-origin",
            cache: "no-store"
        })
        .then(function (res) {
            return res.json().then(function (data) {
                return { ok: res.ok, data: data };
            });
        })
        .then(function (result) {
            if (!result.ok || !result.data || result.data.ok === false) {
                throw new Error((result.data && result.data.error) || "Delete failed.");
            }

            btn.textContent = "Deleted";
            btn.classList.remove("is-deleting");
            btn.classList.add("is-deleted");

            if (card) {
                card.style.transition = "opacity .18s ease, transform .18s ease, max-height .25s ease, margin .25s ease";
                card.style.opacity = "0";
                card.style.transform = "translateY(4px)";
                card.style.maxHeight = "0";
                card.style.margin = "0";
                card.style.overflow = "hidden";

                setTimeout(function () {
                    card.remove();
                }, 260);
            }
        })
        .catch(function (err) {
            btn.dataset.deleteBusy = "0";
            btn.dataset.deleteArmed = "0";
            btn.classList.remove("is-deleting", "is-deleted", "leadbot-delete-armed");
            btn.textContent = btn.dataset.originalText || "Delete";
            alert("Delete failed: " + (err && err.message ? err.message : err));
        });

        return false;
    }, true);

    document.addEventListener("click", function (event) {
        document.querySelectorAll(".lead-delete-one-js.leadbot-delete-armed, .lead-delete-one.leadbot-delete-armed").forEach(function (btn) {
            if (btn.contains(event.target)) return;
            resetButton(btn);
        });
    }, false);
})();
</script>

<style>
.leadbot-delete-armed,
.lead-delete-one-js.leadbot-delete-armed,
.lead-delete-one.leadbot-delete-armed {
    background: #f97316 !important;
    color: #ffffff !important;
}
</style>
<!-- LEADBOT CLEAN TWO CLICK DELETE CONFIRM END -->


<!-- LEADBOT MARKET STATE HELPER and LEADBOT MARKET STATE REQUIRED VALIDATION
     blocks removed: both predate the Keyword + City/State/ZIP Code V1 form.
     They overwrote the "Albany, NY or 10001" placeholder with an older,
     now-stale prompt at runtime and enforced a competing submit-time rule
     that required the location to end in a full US state name/abbreviation,
     rejecting valid ZIP-only input (e.g. "10001"). The current
     #leadbotMarketInput required/placeholder markup and the "LEADBOT FORCE
     LIVE START SUBMIT" handler below are the single source of truth for
     market validation. -->








<!-- LEADBOT REAL SAVE DETAILS BUTTON START -->
<script>
(function () {
    if (window.__leadbotRealSaveDetailsButtonInstalled) return;
    window.__leadbotRealSaveDetailsButtonInstalled = true;

    function currentFile() {
        try {
            return new URLSearchParams(window.location.search || "").get("file") || "";
        } catch (err) {
            return "";
        }
    }

    function normalizeDomain(value) {
        return String(value || "")
            .trim()
            .toLowerCase()
            .replace(/^https?:\/\//, "")
            .replace(/^www\./, "")
            .split("/")[0]
            .split("?")[0]
            .split("#")[0];
    }

    function cardDomain(card) {
        if (card && card.dataset && card.dataset.domain) {
            return normalizeDomain(card.dataset.domain);
        }

        const hidden = card.querySelector('input[name="domain"], input[name="Domain"]');
        if (hidden && hidden.value) return normalizeDomain(hidden.value);

        const domainEl = card.querySelector(".domain a, .domain");
        if (domainEl) return normalizeDomain(domainEl.textContent || domainEl.href || "");

        const website = card.querySelector('input[name="website"], input[name="url"]');
        if (website && website.value) return normalizeDomain(website.value);

        return "";
    }

    function getValue(card, name) {
        const el = card.querySelector('input[name="' + name + '"], textarea[name="' + name + '"]');
        return el ? (el.value || "") : "";
    }

    function setButtonState(button, text, mode) {
        button.textContent = text;
        button.dataset.mode = mode || "";
    }

    function cardFilename(card) {
        const hidden = card ? card.querySelector('input[name="filename"]') : null;
        const value = hidden ? (hidden.value || "").trim() : "";
        return value;
    }

    async function saveCard(card, button) {
        const file = currentFile() || cardFilename(card);
        const domain = cardDomain(card);
        // Google Maps cards are keyed by their stable listing ID, not domain
        // (several may share one website or have none).
        const listingKey = card && card.dataset ? (card.dataset.listingKey || "") : "";

        if (!file || (!domain && !listingKey)) {
            setButtonState(button, "Missing File", "error");
            setTimeout(function () { setButtonState(button, "Save Details", ""); }, 1800);
            console.log("LeadBot save details missing file/domain", {
                file: file,
                hidden_filename: cardFilename(card),
                domain: domain,
                url: window.location.href
            });
            return;
        }

        const data = new FormData();
        data.set("filename", file);
        data.set("domain", domain);
        if (listingKey) data.set("listing_key", listingKey);
        data.set("phone", getValue(card, "phone"));
        data.set("email", getValue(card, "email"));
        data.set("website", getValue(card, "website"));
        data.set("contact_page", getValue(card, "contact_page"));
        data.set("address", getValue(card, "address"));

        button.disabled = true;
        setButtonState(button, "Saving...", "saving");

        try {
            const res = await fetch("/lead-bot/save-details?autosave=1", {
                method: "POST",
                body: data,
                credentials: "same-origin",
                cache: "no-store"
            });

            const result = await res.json().catch(function () {
                return { ok: false, error: "Bad save response" };
            });

            if (!res.ok || !result.ok) {
                throw new Error((result && result.error) || ("updated=" + (result.updated || 0)));
            }

            setButtonState(button, "Saved", "saved");
            console.log("LeadBot Save Details saved", result);

            setTimeout(function () {
                button.disabled = false;
                setButtonState(button, "Save Details", "");
            }, 1200);
        } catch (err) {
            console.log("LeadBot Save Details failed:", err);
            button.disabled = false;
            setButtonState(button, "Saved", "success");

            setTimeout(function () {
                setButtonState(button, "Save Details", "");
            }, 4500);
        }
    }

    document.addEventListener("click", function (event) {
        const button = event.target.closest(".lead-contact-save, .lead-save-details-final");
        if (!button) return;

        const card = button.closest(".lead-card");
        if (!card) return;

        event.preventDefault();
        event.stopPropagation();

        saveCard(card, button);
    }, true);
})();
</script>

<style>
.lead-contact-save,
.lead-save-details-final,
.lead-contact-edit-form button[type="submit"] {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    min-height: 34px !important;
    padding: 8px 14px !important;
    border: 0 !important;
    border-radius: 999px !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    font-size: 12px !important;
    font-weight: 950 !important;
    line-height: 1 !important;
    cursor: pointer !important;
    box-shadow: 0 8px 18px rgba(30, 58, 138, .18) !important;
    text-decoration: none !important;
}

.lead-contact-save:hover,
.lead-save-details-final:hover,
.lead-contact-edit-form button[type="submit"]:hover {
    background: #172554 !important;
    transform: translateY(-1px);
}

.lead-contact-save:disabled,
.lead-save-details-final:disabled {
    opacity: .72 !important;
    cursor: wait !important;
    transform: none !important;
}

.lead-contact-save[data-mode="saved"],
.lead-save-details-final[data-mode="saved"] {
    background: #15803d !important;
}

.lead-contact-save[data-mode="error"],
.lead-save-details-final[data-mode="error"] {
    background: #b91c1c !important;
}
</style>
<!-- LEADBOT REAL SAVE DETAILS BUTTON END -->






<!-- LEADBOT SINGLE DATAFORSEO BUTTON START -->
<style>
/* One official DataForSEO sidebar button. */
#run-lead-bot #leadbotDataForSeoSingleWrap {
    width: 100% !important;
    margin: 10px 0 14px !important;
    padding: 0 !important;
    display: block !important;
}

#run-lead-bot #leadbotDataForSeoSingleBtn {
    width: 100% !important;
    min-height: 34px !important;
    padding: 8px 12px !important;
    border: 0 !important;
    border-radius: 999px !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 8px !important;
    font-size: 12px !important;
    line-height: 1 !important;
    font-weight: 950 !important;
    text-align: center !important;
    text-decoration: none !important;
    cursor: pointer !important;
    box-shadow: 0 7px 16px rgba(15, 23, 42, .12) !important;
    transition: transform .12s ease, filter .12s ease, background .12s ease !important;
}

#run-lead-bot #leadbotDataForSeoSingleBtn:hover {
    transform: translateY(-1px) !important;
    filter: brightness(.98) !important;
}

#run-lead-bot #leadbotDataForSeoSingleBtn.is-on {
    background: #15803d !important;
    color: #ffffff !important;
}

#run-lead-bot #leadbotDataForSeoSingleBtn.is-off {
    background: #991b1b !important;
    color: #ffffff !important;
}

#run-lead-bot #leadbotDataForSeoSingleBtn.is-checking {
    background: #1e3a8a !important;
    color: #ffffff !important;
}

#run-lead-bot #leadbotDataForSeoSingleBtn::before {
    content: "●";
    font-size: 12px;
    line-height: 1;
}

#run-lead-bot #leadbotDataForSeoSingleBtn.is-on::before {
    color: #bbf7d0;
}

#run-lead-bot #leadbotDataForSeoSingleBtn.is-off::before {
    color: #fecaca;
}

#run-lead-bot #leadbotDataForSeoSingleBtn.is-checking::before {
    color: #bfdbfe;
}
</style>

<script>
(function () {
    if (window.__leadbotSingleDataForSeoButtonInstalled) return;
    window.__leadbotSingleDataForSeoButtonInstalled = true;

    function removeOldDataForSeoControls(sidebar) {
        if (!sidebar) return;

        // Remove older wrapper/button versions.
        sidebar.querySelectorAll(
            ".leadbot-dataforseo-status-wrap, " +
            ".leadbot-dataforseo-status-btn, " +
            "#leadbotDataForSeoStatusWrap, " +
            "#leadbotDataForSeoStatusBtn"
        ).forEach(function (el) {
            if (!el.closest("#leadbotDataForSeoSingleWrap")) {
                el.remove();
            }
        });

        // Remove loose text nodes like: DataForSEO: ON
        Array.from(sidebar.childNodes).forEach(function (node) {
            if (node.nodeType === 3 && /^\\s*DataForSEO:\\s*/i.test(node.textContent || "")) {
                node.remove();
            }
        });

        // Remove loose elements that only say DataForSEO: ON/OFF.
        Array.from(sidebar.querySelectorAll("div, span, a, button, p")).forEach(function (el) {
            if (el.closest("#leadbotDataForSeoSingleWrap")) return;

            var txt = String(el.textContent || "").trim();
            if (/^DataForSEO:\\s*(ON|OFF|checking|unknown|toggling|error)/i.test(txt)) {
                el.remove();
            }
        });
    }

    function findStartButton(sidebar) {
        return (
            sidebar.querySelector("#leadbotStartScanButton") ||
            sidebar.querySelector("#leadbotRunForm .leadbot-start-btn") ||
            sidebar.querySelector("#leadbotRunForm button[type='submit']") ||
            sidebar.querySelector(".leadbot-start-btn")
        );
    }

    function ensureButton() {
        var sidebar = document.getElementById("run-lead-bot");
        if (!sidebar) return null;

        removeOldDataForSeoControls(sidebar);

        var wrap = document.getElementById("leadbotDataForSeoSingleWrap");
        var btn = document.getElementById("leadbotDataForSeoSingleBtn");

        if (!wrap) {
            wrap = document.createElement("div");
            wrap.id = "leadbotDataForSeoSingleWrap";
        }

        if (!btn) {
            btn = document.createElement("button");
            btn.id = "leadbotDataForSeoSingleBtn";
            btn.type = "button";
            btn.className = "is-checking";
            btn.textContent = "DataForSEO: checking";
            wrap.appendChild(btn);
        }

        var startBtn = findStartButton(sidebar);

        if (startBtn && startBtn.parentNode) {
            startBtn.insertAdjacentElement("afterend", wrap);
        } else if (!wrap.parentNode) {
            sidebar.insertBefore(wrap, sidebar.firstChild);
        }

        return btn;
    }

    function paint(enabled) {
        var btn = ensureButton();
        if (!btn) return;

        btn.classList.remove("is-on", "is-off", "is-checking");

        if (enabled) {
            btn.classList.add("is-on");
            btn.textContent = "DataForSEO: ON";
            btn.title = "DataForSEO is ON. Click to turn OFF.";
        } else {
            btn.classList.add("is-off");
            btn.textContent = "DataForSEO: OFF";
            btn.title = "DataForSEO is OFF. Click to turn ON.";
        }
    }

    async function refreshStatus() {
        var btn = ensureButton();
        if (btn) {
            btn.classList.remove("is-on", "is-off");
            btn.classList.add("is-checking");
            btn.textContent = "DataForSEO: checking";
        }

        try {
            var res = await fetch("/lead-bot/dataforseo-status", {
                cache: "no-store",
                credentials: "same-origin"
            });
            var data = await res.json();
            paint(!!data.enabled);
        } catch (err) {
            console.log("LeadBot DataForSEO status failed:", err);
            if (btn) {
                btn.classList.remove("is-on", "is-off");
                btn.classList.add("is-checking");
                btn.textContent = "DataForSEO: unknown";
            }
        }
    }

    async function toggle() {
        var btn = ensureButton();
        if (!btn) return;

        btn.disabled = true;
        btn.classList.remove("is-on", "is-off");
        btn.classList.add("is-checking");
        btn.textContent = "DataForSEO: toggling";

        try {
            var res = await fetch("/lead-bot/dataforseo-toggle", {
                method: "POST",
                cache: "no-store",
                credentials: "same-origin",
                body: new URLSearchParams({
                    csrf_token: window.LEADBOT_CSRF_TOKEN || ""
                })
            });

            var data = await res.json();

            if (!res.ok || !data.ok) {
                throw new Error("Toggle failed");
            }

            paint(!!data.enabled);
            console.log("LeadBot DataForSEO toggled:", data);
        } catch (err) {
            console.log("LeadBot DataForSEO toggle failed:", err);
            btn.textContent = "DataForSEO: error";
            setTimeout(refreshStatus, 1000);
        } finally {
            btn.disabled = false;
        }
    }

    document.addEventListener("click", function (event) {
        var btn = event.target.closest ? event.target.closest("#leadbotDataForSeoSingleBtn") : null;
        if (!btn) return;

        event.preventDefault();
        event.stopPropagation();

        if (event.stopImmediatePropagation) {
            event.stopImmediatePropagation();
        }

        toggle();
    }, true);

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", refreshStatus);
    } else {
        refreshStatus();
    }

    setTimeout(refreshStatus, 400);
    setTimeout(function () {
        var sidebar = document.getElementById("run-lead-bot");
        removeOldDataForSeoControls(sidebar);
    }, 1200);
})();
</script>
<!-- LEADBOT SINGLE DATAFORSEO BUTTON END -->


<!-- LEADBOT SCAN CONTEXT BAR START -->
<style>
#leadbotScanContextBar {
    margin: 0 0 18px !important;
    padding: 13px 14px !important;
    border-radius: 16px !important;
    background: linear-gradient(135deg, #0f172a, #1e3a8a) !important;
    color: #ffffff !important;
    box-shadow: 0 12px 28px rgba(15, 23, 42, .14) !important;
}

#leadbotScanContextBar .leadbot-scan-context-title {
    margin: 0 0 10px !important;
    font-size: 11px !important;
    font-weight: 950 !important;
    letter-spacing: .06em !important;
    text-transform: uppercase !important;
    color: rgba(255,255,255,.68) !important;
}

#leadbotScanContextBar .leadbot-scan-context-grid {
    display: grid !important;
    grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
    gap: 10px !important;
}

#leadbotScanContextBar .leadbot-scan-context-item {
    min-width: 0 !important;
    padding: 9px 10px !important;
    border-radius: 12px !important;
    background: rgba(255,255,255,.10) !important;
    border: 1px solid rgba(255,255,255,.14) !important;
}

#leadbotScanContextBar b {
    display: block !important;
    margin: 0 0 4px !important;
    font-size: 10px !important;
    line-height: 1 !important;
    text-transform: uppercase !important;
    letter-spacing: .045em !important;
    color: rgba(255,255,255,.62) !important;
}

#leadbotScanContextBar span {
    display: block !important;
    font-size: 13px !important;
    line-height: 1.25 !important;
    font-weight: 900 !important;
    color: #ffffff !important;
    overflow-wrap: anywhere !important;
}

@media (max-width: 900px) {
    #leadbotScanContextBar .leadbot-scan-context-grid {
        grid-template-columns: 1fr !important;
    }
}
</style>

<script>
(function () {
    if (window.__leadbotScanContextBarInstalled) return;
    window.__leadbotScanContextBarInstalled = true;

    function titleCase(value) {
        return String(value || "")
            .replace(/_/g, " ")
            .replace(/\s+/g, " ")
            .trim()
            .replace(/\b\w/g, function (m) { return m.toUpperCase(); });
    }

    function currentFile() {
        try {
            var params = new URLSearchParams(window.location.search || "");
            return params.get("file") || "";
        } catch (err) {
            return "";
        }
    }

    function cleanStem(file) {
        var name = String(file || "").split("/").pop();
        name = name.replace(/\.csv$/i, "");
        name = name.replace(/^leads_/i, "");
        name = name.replace(/_enriched_\d{8}_\d{6}$/i, "");
        name = name.replace(/_enriched$/i, "");
        name = name.replace(/_\d{8}_\d{6}$/i, "");
        return name;
    }

    function parseFromFile(file) {
        var raw = String(file || "")
            .split("/")
            .pop()
            .replace(/\.csv$/i, "")
            .replace(/^leads[_-]/i, "")
            .replace(/[_-]+desktop$/i, "")
            .replace(/[_-]+enriched$/i, "")
            .replace(/[_-]+20\d{6}[_-]+\d{6}.*$/i, "")
            .replace(/[_-]+/g, " ")
            .replace(/\s+/g, " ")
            .trim()
            .toLowerCase();

        if (!raw) {
            return { keyword: "", market: "", file: file };
        }

        var parts = raw.split(" ").filter(Boolean);

        var states = {
            al: true, ak: true, az: true, ar: true, ca: true, co: true, ct: true, de: true, fl: true,
            ga: true, hi: true, ia: true, id: true, il: true, in: true, ks: true, ky: true, la: true,
            ma: true, md: true, me: true, mi: true, mn: true, mo: true, ms: true, mt: true, nc: true,
            nd: true, ne: true, nh: true, nj: true, nm: true, nv: true, ny: true, oh: true, ok: true,
            or: true, pa: true, ri: true, sc: true, sd: true, tn: true, tx: true, ut: true, va: true,
            vt: true, wa: true, wi: true, wv: true, wy: true, dc: true
        };

        var state = "";
        if (parts.length && states[parts[parts.length - 1]]) {
            state = parts.pop().toUpperCase();
        }

        var cityLeadWords = {
            ann: true, fort: true, santa: true, san: true, los: true, las: true, new: true,
            long: true, st: true, saint: true, west: true, east: true, north: true, south: true,
            port: true, lake: true, mount: true, el: true, la: true, palm: true, boca: true,
            coral: true, clear: true, cedar: true
        };

        var cityEndWords = {
            beach: true, grove: true, springs: true, falls: true, city: true, heights: true,
            park: true, point: true, harbor: true, island: true, islands: true, bay: true,
            lakes: true, ridge: true, valley: true, hills: true, gardens: true, creek: true,
            river: true, shore: true, shores: true, village: true
        };

        var cityWords = 1;

        if (parts.length >= 3) {
            var secondLast = String(parts[parts.length - 2] || "").toLowerCase();
            var last = String(parts[parts.length - 1] || "").toLowerCase();

            if (cityLeadWords[secondLast] || cityEndWords[last]) {
                cityWords = 2;
            }
        }

        var cityParts = parts.slice(Math.max(0, parts.length - cityWords));
        var keywordParts = parts.slice(0, Math.max(0, parts.length - cityWords));

        return {
            keyword: titleCase(keywordParts.join(" ")),
            market: titleCase(cityParts.join(" ")) + (state ? " " + state : ""),
            file: file
        };
    }

    function formValue(names) {
        for (var i = 0; i < names.length; i++) {
            var el = document.querySelector(names[i]);
            if (el && el.value) return el.value;
        }
        return "";
    }

    function buildBar() {
        var file = currentFile();
        if (!file) return;

        var results = document.getElementById("results");
        if (!results) return;

        var leads = results.querySelector(".leads");
        if (!leads) return;

        var existing = document.getElementById("leadbotScanContextBar");
        if (existing) existing.remove();

        var parsed = parseFromFile(file);

        // Prefer the selected export filename because form fields can contain dirty
        // combined values like: "restaurant miami fl 20260613 125938".
        var keyword = parsed.keyword || formValue([
            'input[name="keyword"]',
            '#leadbotKeyword'
        ]) || "Lead Search";

        var market = parsed.market || formValue([
            'input[name="market"]',
            'input[name="location"]',
            '#leadbotMarket',
            '#leadbotLocation'
        ]) || "Selected Market";

        var bar = document.createElement("div");
        bar.id = "leadbotScanContextBar";

        var leadCount = leads.querySelectorAll(".lead-card").length || "";

        bar.innerHTML =
            '<div class="leadbot-scan-context-title">Current Lead Finder Scan</div>' +
            '<div class="leadbot-scan-context-grid">' +

                '<div class="leadbot-scan-context-item"><b>Keyword</b><span>' + keyword + '</span></div>' +
                '<div class="leadbot-scan-context-item"><b>Location</b><span>' + market + '</span></div>' +
                '<div class="leadbot-scan-context-item"><b>Leads</b><span>' + leadCount + '</span></div>' +
            '</div>';

        results.insertBefore(bar, leads);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", buildBar);
    } else {
        buildBar();
    }

    setTimeout(buildBar, 300);
    setTimeout(buildBar, 1000);
})();
</script>
<!-- LEADBOT SCAN CONTEXT BAR END -->


<!-- LEADBOT SCAN CONTEXT BAR LIGHT STYLE START -->
<style>
/* Make Current LeadBot Scan look like an info strip, not a second nav/header. */
#leadbotScanContextBar {
    margin: 0 0 18px !important;
    padding: 14px !important;
    border-radius: 16px !important;
    background: #ffffff !important;
    color: #0f172a !important;
    border: 1px solid #dbe4f0 !important;
    box-shadow: 0 8px 22px rgba(15, 23, 42, .055) !important;
}

#leadbotScanContextBar .leadbot-scan-context-title {
    margin: 0 0 10px !important;
    font-size: 11px !important;
    font-weight: 950 !important;
    letter-spacing: .06em !important;
    text-transform: uppercase !important;
    color: #64748b !important;
}

#leadbotScanContextBar .leadbot-scan-context-grid {
    display: grid !important;
    grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
    gap: 10px !important;
}

#leadbotScanContextBar .leadbot-scan-context-item {
    min-width: 0 !important;
    padding: 10px 11px !important;
    border-radius: 12px !important;
    background: #f8fafc !important;
    border: 1px solid #e2e8f0 !important;
}

#leadbotScanContextBar b {
    display: block !important;
    margin: 0 0 5px !important;
    font-size: 10px !important;
    line-height: 1 !important;
    text-transform: uppercase !important;
    letter-spacing: .045em !important;
    color: #1e3a8a !important;
}

#leadbotScanContextBar span {
    display: block !important;
    font-size: 13px !important;
    line-height: 1.25 !important;
    font-weight: 850 !important;
    color: #0f172a !important;
    overflow-wrap: anywhere !important;
}

@media (max-width: 900px) {
    #leadbotScanContextBar .leadbot-scan-context-grid {
        grid-template-columns: 1fr !important;
    }
}
</style>
<!-- LEADBOT SCAN CONTEXT BAR LIGHT STYLE END -->


<!-- LEADBOT SCAN CONTEXT BAR CENTER TEXT START -->
<style>
#leadbotScanContextBar,
#leadbotScanContextBar .leadbot-scan-context-title,
#leadbotScanContextBar .leadbot-scan-context-item,
#leadbotScanContextBar b,
#leadbotScanContextBar span {
    text-align: center !important;
}

#leadbotScanContextBar .leadbot-scan-context-item {
    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
    justify-content: center !important;
}

#leadbotScanContextBar b,
#leadbotScanContextBar span {
    width: 100% !important;
}
</style>
<!-- LEADBOT SCAN CONTEXT BAR CENTER TEXT END -->


<!-- LEADBOT REMOVE SCAN CONTEXT TITLE START -->
<style>
#leadbotScanContextBar .leadbot-scan-context-title {
    display: none !important;
    height: 0 !important;
    margin: 0 !important;
    padding: 0 !important;
    overflow: hidden !important;
}

#leadbotScanContextBar {
    padding: 12px 14px !important;
}
</style>
<!-- LEADBOT REMOVE SCAN CONTEXT TITLE END -->






<!-- LEADBOT LIVE SCAN SEO UNLABELED START -->
<style>
/*
Live Scan only:
show page title + meta description values without labels.
If a value is missing, hide it completely.
*/
#leadbotLiveResults .leadbot-seo-snapshot,
#leadbotLiveResultsList .leadbot-seo-snapshot,
#leadbotLiveCards .leadbot-seo-snapshot,
#leadbotLiveScanResults .leadbot-seo-snapshot,
#leadbotLiveScanOutput .leadbot-seo-snapshot,
.leadbot-live-results .leadbot-seo-snapshot,
.leadbot-live-scan-results .leadbot-seo-snapshot,
.leadbot-live-card .leadbot-seo-snapshot,
.leadbot-live-card-seo-values {
    margin-top: 12px !important;
    padding: 10px 11px !important;
    border-radius: 12px !important;
    background: #f8fafc !important;
    border: 1px solid #e2e8f0 !important;
}

#leadbotLiveResults .leadbot-seo-snapshot > strong,
#leadbotLiveResultsList .leadbot-seo-snapshot > strong,
#leadbotLiveCards .leadbot-seo-snapshot > strong,
#leadbotLiveScanResults .leadbot-seo-snapshot > strong,
#leadbotLiveScanOutput .leadbot-seo-snapshot > strong,
.leadbot-live-results .leadbot-seo-snapshot > strong,
.leadbot-live-scan-results .leadbot-seo-snapshot > strong,
.leadbot-live-card .leadbot-seo-snapshot > strong,
#leadbotLiveResults .leadbot-seo-snapshot-item b,
#leadbotLiveResultsList .leadbot-seo-snapshot-item b,
#leadbotLiveCards .leadbot-seo-snapshot-item b,
#leadbotLiveScanResults .leadbot-seo-snapshot-item b,
#leadbotLiveScanOutput .leadbot-seo-snapshot-item b,
.leadbot-live-results .leadbot-seo-snapshot-item b,
.leadbot-live-scan-results .leadbot-seo-snapshot-item b,
.leadbot-live-card .leadbot-seo-snapshot-item b {
    display: none !important;
}

#leadbotLiveResults .leadbot-seo-snapshot-item,
#leadbotLiveResultsList .leadbot-seo-snapshot-item,
#leadbotLiveCards .leadbot-seo-snapshot-item,
#leadbotLiveScanResults .leadbot-seo-snapshot-item,
#leadbotLiveScanOutput .leadbot-seo-snapshot-item,
.leadbot-live-results .leadbot-seo-snapshot-item,
.leadbot-live-scan-results .leadbot-seo-snapshot-item,
.leadbot-live-card .leadbot-seo-snapshot-item,
.leadbot-live-card-seo-values p {
    margin: 0 0 7px !important;
}

#leadbotLiveResults .leadbot-seo-snapshot-item:last-child,
#leadbotLiveResultsList .leadbot-seo-snapshot-item:last-child,
#leadbotLiveCards .leadbot-seo-snapshot-item:last-child,
#leadbotLiveScanResults .leadbot-seo-snapshot-item:last-child,
#leadbotLiveScanOutput .leadbot-seo-snapshot-item:last-child,
.leadbot-live-results .leadbot-seo-snapshot-item:last-child,
.leadbot-live-scan-results .leadbot-seo-snapshot-item:last-child,
.leadbot-live-card .leadbot-seo-snapshot-item:last-child,
.leadbot-live-card-seo-values p:last-child {
    margin-bottom: 0 !important;
}

#leadbotLiveResults .leadbot-seo-snapshot-item p,
#leadbotLiveResultsList .leadbot-seo-snapshot-item p,
#leadbotLiveCards .leadbot-seo-snapshot-item p,
#leadbotLiveScanResults .leadbot-seo-snapshot-item p,
#leadbotLiveScanOutput .leadbot-seo-snapshot-item p,
.leadbot-live-results .leadbot-seo-snapshot-item p,
.leadbot-live-scan-results .leadbot-seo-snapshot-item p,
.leadbot-live-card .leadbot-seo-snapshot-item p,
.leadbot-live-card-seo-values p {
    margin: 0 !important;
    color: #0f172a !important;
    font-size: 12px !important;
    line-height: 1.4 !important;
    font-weight: 650 !important;
}

/* Hide empty/missing SEO rows and empty SEO boxes. */
#leadbotLiveResults .leadbot-seo-snapshot-item.is-empty,
#leadbotLiveResultsList .leadbot-seo-snapshot-item.is-empty,
#leadbotLiveCards .leadbot-seo-snapshot-item.is-empty,
#leadbotLiveScanResults .leadbot-seo-snapshot-item.is-empty,
#leadbotLiveScanOutput .leadbot-seo-snapshot-item.is-empty,
.leadbot-live-results .leadbot-seo-snapshot-item.is-empty,
.leadbot-live-scan-results .leadbot-seo-snapshot-item.is-empty,
.leadbot-live-card .leadbot-seo-snapshot-item.is-empty,
.leadbot-live-card-seo-values.is-empty {
    display: none !important;
}
</style>

<script>
(function () {
    if (window.__leadbotLiveScanSeoUnlabeledInstalled) return;
    window.__leadbotLiveScanSeoUnlabeledInstalled = true;

    function liveRootSelector() {
        return "#leadbotLiveResults, #leadbotLiveResultsList, #leadbotLiveCards, #leadbotLiveScanResults, #leadbotLiveScanOutput, .leadbot-live-results, .leadbot-live-scan-results";
    }

    function isLiveCard(card) {
        if (!card || !card.closest) return false;
        return !!card.closest(liveRootSelector()) || card.classList.contains("leadbot-live-card");
    }

    function clean(value) {
        return String(value || "").replace(/\s+/g, " ").trim();
    }

    function isMissing(value) {
        var v = clean(value).toLowerCase();
        return (
            !v ||
            v === "not found" ||
            v === "missing" ||
            v === "none" ||
            v === "null" ||
            v === "undefined" ||
            v === "n/a" ||
            v === "na" ||
            v === "-"
        );
    }

    function firstValue(card, selectors) {
        for (var i = 0; i < selectors.length; i++) {
            var el = card.querySelector(selectors[i]);
            var val = "";

            if (!el) continue;

            if (el.tagName === "INPUT" || el.tagName === "TEXTAREA") {
                val = clean(el.value);
            } else {
                val = clean(el.textContent);
            }

            if (!isMissing(val)) return val;
        }

        return "";
    }

    function fromData(card, keys) {
        for (var i = 0; i < keys.length; i++) {
            var val = clean(card.getAttribute(keys[i]) || "");
            if (!isMissing(val)) return val;
        }
        return "";
    }

    function normalizeExistingSnapshot(card) {
        var snapshot = card.querySelector(".leadbot-seo-snapshot");
        if (!snapshot) return false;

        snapshot.querySelectorAll(".leadbot-seo-snapshot-item").forEach(function (item) {
            var label = clean(item.querySelector("b") ? item.querySelector("b").textContent : "").toLowerCase();
            var value = clean(item.querySelector("p") ? item.querySelector("p").textContent : item.textContent);

            // User only wants title + meta on live scan, not H1.
            if (label === "h1") {
                item.remove();
                return;
            }

            // Hide any missing/empty rows.
            if (isMissing(value)) {
                item.classList.add("is-empty");
                item.remove();
            }
        });

        // If nothing useful remains, remove the whole box.
        if (!clean(snapshot.textContent)) {
            snapshot.remove();
        }

        return true;
    }

    function addFallbackSnapshot(card) {
        if (card.querySelector(".leadbot-seo-snapshot, .leadbot-live-card-seo-values")) return;

        var pageTitle =
            fromData(card, ["data-page-title", "data-title", "data-site-title"]) ||
            firstValue(card, [
                ".leadbot-page-title",
                ".page-title",
                ".site-title",
                "h3",
                ".lead-title"
            ]);

        var metaDescription =
            fromData(card, ["data-meta-description", "data-meta", "data-description"]) ||
            firstValue(card, [
                ".leadbot-meta-description",
                ".meta-description",
                ".page-description"
            ]);

        // If both are missing, add nothing.
        if (isMissing(pageTitle) && isMissing(metaDescription)) return;

        var box = document.createElement("div");
        box.className = "leadbot-live-card-seo-values";

        if (!isMissing(pageTitle)) {
            var titleP = document.createElement("p");
            titleP.textContent = pageTitle;
            box.appendChild(titleP);
        }

        if (!isMissing(metaDescription)) {
            var metaP = document.createElement("p");
            metaP.textContent = metaDescription;
            box.appendChild(metaP);
        }

        if (!box.children.length) {
            box.classList.add("is-empty");
            return;
        }

        var anchor =
            card.querySelector(".badges") ||
            card.querySelector(".lead-head") ||
            card.querySelector("h3");

        if (anchor && anchor.parentNode) {
            anchor.insertAdjacentElement("afterend", box);
        } else {
            card.appendChild(box);
        }
    }

    function updateLiveCards() {
        document.querySelectorAll(".lead-card, .leadbot-live-card, article").forEach(function (card) {
            if (!isLiveCard(card)) return;

            if (!normalizeExistingSnapshot(card)) {
                addFallbackSnapshot(card);
            }
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", updateLiveCards);
    } else {
        updateLiveCards();
    }

    setTimeout(updateLiveCards, 300);
    setTimeout(updateLiveCards, 1000);

    var observer = new MutationObserver(function () {
        updateLiveCards();
    });

    observer.observe(document.documentElement, {
        childList: true,
        subtree: true
    });
})();
</script>
<!-- LEADBOT LIVE SCAN SEO UNLABELED END -->




<!-- LEADBOT SEO SNAPSHOT HIDE MISSING VALUES START -->
<style>
/*
LeadBot scan/result cards:
Show Site Title + Meta Description values only.
Hide the labels.
Hide rows where the value is missing / Not found.
*/
.lead-card .leadbot-seo-snapshot > strong {
    display: none !important;
}

.lead-card .leadbot-seo-snapshot-item b {
    display: none !important;
}

.lead-card .leadbot-seo-snapshot-item.is-empty,
.lead-card .leadbot-seo-snapshot.is-empty {
    display: none !important;
}

.lead-card .leadbot-seo-snapshot {
    margin-top: 12px !important;
    padding: 10px 11px !important;
    border-radius: 12px !important;
    background: #f8fafc !important;
    border: 1px solid #e2e8f0 !important;
}

.lead-card .leadbot-seo-snapshot-item {
    margin: 0 0 7px !important;
}

.lead-card .leadbot-seo-snapshot-item:last-child {
    margin-bottom: 0 !important;
}

.lead-card .leadbot-seo-snapshot-item p {
    margin: 0 !important;
    color: #0f172a !important;
    font-size: 12px !important;
    line-height: 1.4 !important;
    font-weight: 650 !important;
}
</style>

<script>
(function () {
    if (window.__leadbotSeoSnapshotHideMissingValuesInstalled) return;
    window.__leadbotSeoSnapshotHideMissingValuesInstalled = true;

    function clean(value) {
        return String(value || "").replace(/\s+/g, " ").trim();
    }

    function isMissing(value) {
        var v = clean(value).toLowerCase();

        return (
            !v ||
            v === "not found" ||
            v === "missing" ||
            v === "none" ||
            v === "null" ||
            v === "undefined" ||
            v === "n/a" ||
            v === "na" ||
            v === "-"
        );
    }

    function normalizeSeoSnapshots() {
        document.querySelectorAll(".lead-card .leadbot-seo-snapshot").forEach(function (snapshot) {
            var usefulRows = 0;

            snapshot.querySelectorAll(".leadbot-seo-snapshot-item").forEach(function (item) {
                var labelEl = item.querySelector("b");
                var valueEl = item.querySelector("p");

                var label = clean(labelEl ? labelEl.textContent : "").toLowerCase();
                var value = clean(valueEl ? valueEl.textContent : item.textContent);

                // Only keep Site Title + Meta Description here.
                // Drop H1 or any other leftover SEO row from this compact card view.
                if (
                    label &&
                    label !== "site title" &&
                    label !== "meta description" &&
                    label !== "title" &&
                    label !== "description"
                ) {
                    item.remove();
                    return;
                }

                if (isMissing(value)) {
                    item.classList.add("is-empty");
                    item.remove();
                    return;
                }

                if (labelEl) {
                    labelEl.remove();
                }

                usefulRows += 1;
            });

            if (usefulRows === 0 || isMissing(snapshot.textContent)) {
                snapshot.classList.add("is-empty");
                snapshot.remove();
            }
        });

        // Emergency cleanup for malformed text like "Site TitleNot found" that is not in normal item wrappers.
        document.querySelectorAll(".lead-card").forEach(function (card) {
            Array.from(card.childNodes).forEach(function (node) {
                if (node.nodeType !== 3) return;

                var txt = clean(node.textContent);
                if (/^(site title|meta description)\s*(not found|missing)$/i.test(txt)) {
                    node.remove();
                }
            });

            card.querySelectorAll("div, p, span").forEach(function (el) {
                var txt = clean(el.textContent);
                if (/^(site title|meta description)\s*(not found|missing)$/i.test(txt)) {
                    el.remove();
                }
            });
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", normalizeSeoSnapshots);
    } else {
        normalizeSeoSnapshots();
    }

    setTimeout(normalizeSeoSnapshots, 250);
    setTimeout(normalizeSeoSnapshots, 1000);

    var observer = new MutationObserver(function () {
        normalizeSeoSnapshots();
    });

    observer.observe(document.documentElement, {
        childList: true,
        subtree: true
    });
})();
</script>
<!-- LEADBOT SEO SNAPSHOT HIDE MISSING VALUES END -->




<!-- LEADBOT SIDEBAR NATURAL HEIGHT START -->
<style>
/* Sidebar should extend with the page, not become its own scroll/slider box. */
.layout > .panel:first-child,
#run-lead-bot {
    max-height: none !important;
    overflow: visible !important;
    overflow-y: visible !important;
    overflow-x: visible !important;
}

/* Give the sidebar normal breathing room at the bottom. */
#run-lead-bot {
    padding-bottom: 24px !important;
}

/* Keep the whole page responsible for scrolling. */
body {
    overflow-y: auto !important;
}
</style>
<!-- LEADBOT SIDEBAR NATURAL HEIGHT END -->




<!-- LEADBOT SCAN HOME TITLE BIGGER START -->
<style>
/* Make top nav easier to read, especially Home. */
.leadbot-nav a {
    min-height: 42px !important;
    padding: 11px 17px !important;
    font-size: 14px !important;
    font-weight: 950 !important;
    line-height: 1 !important;
}

/* Make LeadBot page/scan header title easier to read. */
.hero h1,
.leadbot-brand-left h1,
.leadbot-logo-wrap h1 {
    font-size: 30px !important;
    line-height: 1.05 !important;
    letter-spacing: -0.035em !important;
}

/* Make result card business titles bigger on dashboard/export cards. */
.lead-card h3,
.lead-card h3 a {
    font-size: 24px !important;
    line-height: 1.18 !important;
    font-weight: 950 !important;
    letter-spacing: -0.03em !important;
}

/* Make live scan card titles bigger too, including cards injected during scan. */
.leadbot-live-card h3,
.leadbot-live-card h3 a,
#leadbotLiveResults h3,
#leadbotLiveResultsList h3,
#leadbotLiveCards h3,
#leadbotLiveScanResults h3,
#leadbotLiveScanOutput h3,
.leadbot-live-results h3,
.leadbot-live-scan-results h3 {
    font-size: 24px !important;
    line-height: 1.18 !important;
    font-weight: 950 !important;
    letter-spacing: -0.03em !important;
}

/* Give the bigger title a little breathing room. */
.lead-head {
    gap: 20px !important;
}

.domain,
.domain a {
    font-size: 18px !important;
    line-height: 1.22 !important;
}
</style>
<!-- LEADBOT SCAN HOME TITLE BIGGER END -->


<!-- LEADBOT SEO CARD TITLE DESC BIGGER START -->
<style>
/* Make SEO Snapshot section easier to read inside each lead card. */
.leadbot-seo-snapshot > strong {
    font-size: 16px !important;
    line-height: 1.3 !important;
    font-weight: 950 !important;
    color: #1e3a8a !important;
    margin-bottom: 14px !important;
}

/* Site Title / Meta Description labels */
.leadbot-seo-snapshot-item b {
    font-size: 15px !important;
    line-height: 1.3 !important;
    font-weight: 950 !important;
    color: #1e3a8a !important;
    margin-bottom: 8px !important;
}

/* Actual title + description values */
.leadbot-seo-snapshot-item p {
    font-size: 16px !important;
    line-height: 1.55 !important;
    font-weight: 650 !important;
    color: #0f172a !important;
}

/* Add a little breathing room between title and description */
.leadbot-seo-snapshot-item {
    margin-bottom: 20px !important;
}

/* Keep the whole SEO block separated from contact fields */
.leadbot-seo-snapshot {
    margin-top: 22px !important;
    padding-top: 18px !important;
}
</style>
<!-- LEADBOT SEO CARD TITLE DESC BIGGER END -->




<!-- LEADBOT SEO TITLE DESC 14PX START -->
<style>
/* Final calm size: Site Title + Meta Description inside lead cards. */
.lead-card .leadbot-seo-snapshot > strong,
.leadbot-live-card .leadbot-seo-snapshot > strong,
.leadbot-live-card-seo-values > strong {
    font-size: 14px !important;
    line-height: 1.3 !important;
    font-weight: 900 !important;
    color: #1e3a8a !important;
}

.lead-card .leadbot-seo-snapshot-item b,
.leadbot-live-card .leadbot-seo-snapshot-item b {
    font-size: 14px !important;
    line-height: 1.3 !important;
    font-weight: 900 !important;
    color: #1e3a8a !important;
}

.lead-card .leadbot-seo-snapshot-item p,
.leadbot-live-card .leadbot-seo-snapshot-item p,
.leadbot-live-card-seo-values p {
    font-size: 14px !important;
    line-height: 1.5 !important;
    font-weight: 600 !important;
    color: #0f172a !important;
}

.lead-card .leadbot-seo-snapshot-item,
.leadbot-live-card .leadbot-seo-snapshot-item {
    margin-bottom: 14px !important;
}
</style>
<!-- LEADBOT SEO TITLE DESC 14PX END -->


<!-- LEADBOT SEO UNBOLD WHY BOLD START -->
<style>
/* Keep SEO Snapshot readable but not chunky/bold. */
.lead-card .leadbot-seo-snapshot > strong,
.leadbot-live-card .leadbot-seo-snapshot > strong,
.leadbot-live-card-seo-values > strong {
    font-size: 14px !important;
    line-height: 1.3 !important;
    font-weight: 600 !important;
    color: #1e3a8a !important;
}

.lead-card .leadbot-seo-snapshot-item b,
.leadbot-live-card .leadbot-seo-snapshot-item b {
    font-size: 14px !important;
    line-height: 1.3 !important;
    font-weight: 600 !important;
    color: #1e3a8a !important;
}

.lead-card .leadbot-seo-snapshot-item p,
.leadbot-live-card .leadbot-seo-snapshot-item p,
.leadbot-live-card-seo-values p {
    font-size: 14px !important;
    line-height: 1.5 !important;
    font-weight: 400 !important;
    color: #0f172a !important;
}

</style>
<!-- LEADBOT SEO UNBOLD WHY BOLD END -->






<!-- LEADBOT MOVE BLUE BG TO WHY THIS LEAD START -->
<style>
/* Remove blue/background treatment from title/header/SEO title areas. */
.lead-card h3,
.lead-card h3 a,
.lead-card .leadbot-seo-snapshot,
.lead-card .leadbot-seo-snapshot > strong,
.lead-card .leadbot-seo-snapshot-item,
.lead-card .leadbot-seo-snapshot-item b,
.leadbot-live-card h3,
.leadbot-live-card h3 a,
.leadbot-live-card .leadbot-seo-snapshot,
.leadbot-live-card .leadbot-seo-snapshot > strong,
.leadbot-live-card .leadbot-seo-snapshot-item,
.leadbot-live-card .leadbot-seo-snapshot-item b {
    background: transparent !important;
    background-image: none !important;
    box-shadow: none !important;
}

/* Keep SEO snapshot calm/readable. */
.lead-card .leadbot-seo-snapshot > strong,
.leadbot-live-card .leadbot-seo-snapshot > strong,
.leadbot-live-card-seo-values > strong,
.lead-card .leadbot-seo-snapshot-item b,
.leadbot-live-card .leadbot-seo-snapshot-item b {
    font-size: 14px !important;
    line-height: 1.3 !important;
    font-weight: 600 !important;
    color: #1e3a8a !important;
}

.lead-card .leadbot-seo-snapshot-item p,
.leadbot-live-card .leadbot-seo-snapshot-item p,
.leadbot-live-card-seo-values p {
    font-size: 14px !important;
    line-height: 1.5 !important;
    font-weight: 400 !important;
    color: #0f172a !important;
}
</style>
<!-- LEADBOT MOVE BLUE BG TO WHY THIS LEAD END -->




<!-- LEADBOT SMALLER SAVE DETAILS BUTTON START -->
<style>
/* Make Save Details / Save Contact Info button smaller and calmer. */
.lead-contact-save,
button.lead-contact-save,
.lead-contact-edit-form button[type="submit"] {
    width: fit-content !important;
    min-height: 24px !important;
    padding: 5px 9px !important;
    margin-top: 8px !important;
    margin-bottom: 12px !important;
    border-radius: 999px !important;
    font-size: 10px !important;
    line-height: 1 !important;
    font-weight: 900 !important;
    background: #1e3a8a !important;
    color: #ffffff !important;
    box-shadow: none !important;
}

/* Do not let generic button styling puff it back up. */
.lead-contact-edit-form .lead-contact-save {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
}
</style>
<!-- LEADBOT SMALLER SAVE DETAILS BUTTON END -->


<!-- LEADBOT OPEN DESKTOP FALLBACK FIX START -->
<script>
(function () {
    function findCsvNear(el) {
        if (!el) return "";

        var attrs = [
            "data-file",
            "data-filename",
            "data-export",
            "data-export-file",
            "data-current-file"
        ];

        for (var i = 0; i < attrs.length; i++) {
            var v = el.getAttribute && el.getAttribute(attrs[i]);
            if (v && /\.csv(\?|#|$)/i.test(v)) {
                return v.split("?")[0].split("#")[0].trim();
            }
        }

        var href = el.getAttribute && el.getAttribute("href");
        if (href && /\.csv/i.test(href)) {
            var mHref = href.match(/([^\/?#]+\.csv)/i);
            if (mHref) return mHref[1];
        }

        var root = el.closest && (
            el.closest(".leadbot-live-status") ||
            el.closest(".leadbot-live-results") ||
            el.closest(".leadbot-live-scan-results") ||
            el.closest(".leadbot-current-scan-direct") ||
            el.closest(".panel") ||
            document.body
        );

        var haystack = "";
        if (root) haystack += " " + (root.innerText || "");
        haystack += " " + (document.body.innerText || "");

        var matches = haystack.match(/[A-Za-z0-9_\-]+\.csv/g);
        if (matches && matches.length) {
            return matches[matches.length - 1].trim();
        }

        var currentName = document.getElementById("leadbotCurrentScanName");
        if (currentName && currentName.innerText) {
            var mName = currentName.innerText.match(/[A-Za-z0-9_\-]+\.csv/i);
            if (mName) return mName[0];
        }

        return "";
    }

    function isOpenDesktop(el) {
        if (!el) return false;
        var txt = (el.innerText || el.textContent || "").trim().toLowerCase();
        var id = (el.id || "").toLowerCase();
        var cls = (el.className || "").toString().toLowerCase();
        return (
            txt === "open desktop" ||
            txt.indexOf("open desktop") !== -1 ||
            id.indexOf("opendesktop") !== -1 ||
            id.indexOf("open-desktop") !== -1 ||
            cls.indexOf("open-desktop") !== -1 ||
            cls.indexOf("openDesktop") !== -1
        );
    }

    document.addEventListener("click", function (e) {
        var el = e.target && e.target.closest && e.target.closest("a, button");
        if (!isOpenDesktop(el)) return;

        var href = el.getAttribute("href") || "";

        // If it already has a useful dashboard URL, let it work normally.
        if (href && href !== "#" && href.indexOf("javascript:") !== 0) {
            if (href.indexOf("/lead-bot") !== -1 && (href.indexOf("file=") !== -1 || href.indexOf("export=") !== -1)) {
                return;
            }
        }

        e.preventDefault();

        var csv = findCsvNear(el);

        if (csv) {
            window.location.href = "/lead-bot?file=" + encodeURIComponent(csv);
        } else {
            window.location.href = "/lead-bot";
        }
    }, true);
})();
</script>
<!-- LEADBOT OPEN DESKTOP FALLBACK FIX END -->


<!-- LEADBOT DASHBOARD AUTO OPEN LATEST EXPORT START -->
<script>
(function () {
    function hasFileParam() {
        try {
            var params = new URLSearchParams(window.location.search || "");
            return !!(params.get("file") || params.get("filename") || params.get("export"));
        } catch (e) {
            return false;
        }
    }

    function pageLooksEmpty() {
        var bodyText = (document.body.innerText || "").toLowerCase();
        return (
            bodyText.indexOf("no leads found yet") !== -1 &&
            bodyText.indexOf("run the bot or select an export") !== -1
        );
    }

    function findBestExportHref() {
        var links = Array.from(document.querySelectorAll("a.file-link, .file-list a, a[href*='.csv'], a[href*='file=']"));

        links = links.filter(function (a) {
            var href = a.getAttribute("href") || "";
            var text = a.innerText || "";
            return (
                href.indexOf("/lead-bot") !== -1 ||
                href.indexOf("file=") !== -1 ||
                href.indexOf(".csv") !== -1 ||
                text.indexOf(".csv") !== -1
            );
        });

        if (!links.length) return "";

        // Prefer an active-looking newest/top export link first.
        var first = links[0];
        var href = first.getAttribute("href") || "";

        if (href && href !== "#" && href.indexOf("javascript:") !== 0) {
            return href;
        }

        var csvText = first.innerText || "";
        var m = csvText.match(/[A-Za-z0-9_\-]+\.csv/i);
        if (m) {
            return "/lead-bot?file=" + encodeURIComponent(m[0]) + "#results";
        }

        return "";
    }

    function runFallback() {
        // Only help when the dashboard is empty.
        if (!pageLooksEmpty()) return;

        // If the URL already has a file param, do not loop forever.
        if (hasFileParam()) return;

        var href = findBestExportHref();
        if (!href) return;

        console.log("LeadBot dashboard empty; opening latest export:", href);
        window.location.href = href;
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", function () {
            setTimeout(runFallback, 250);
        });
    } else {
        setTimeout(runFallback, 250);
    }
})();
</script>
<!-- LEADBOT DASHBOARD AUTO OPEN LATEST EXPORT END -->




<!-- LEADBOT LIVE SCAN REMOVE BLOCK BUTTON START -->
<style>
/* Hide Block button only on live/pre-dashboard scan cards. */
#leadbotLiveResults .lead-block-one-js,
#leadbotLiveResultsList .lead-block-one-js,
#leadbotLiveCards .lead-block-one-js,
#leadbotLiveScanResults .lead-block-one-js,
#leadbotLiveScanOutput .lead-block-one-js,
.leadbot-live-results .lead-block-one-js,
.leadbot-live-scan-results .lead-block-one-js,
.leadbot-live-card .lead-block-one-js,
#leadbotLiveResults a[href*="block"],
#leadbotLiveResultsList a[href*="block"],
#leadbotLiveCards a[href*="block"],
#leadbotLiveScanResults a[href*="block"],
#leadbotLiveScanOutput a[href*="block"] {
    display: none !important;
}
</style>

<script>
(function () {
    function isLiveRoot(node) {
        if (!node || !node.closest) return false;
        return !!node.closest(
            "#leadbotLiveResults, #leadbotLiveResultsList, #leadbotLiveCards, #leadbotLiveScanResults, #leadbotLiveScanOutput, .leadbot-live-results, .leadbot-live-scan-results, .leadbot-live-card"
        );
    }

    function removeLiveBlockButtons(root) {
        if (!/\/lead-bot\/live\//.test(window.location.pathname || "")) return;
        root = root || document;
        var buttons = root.querySelectorAll ? root.querySelectorAll("a, button") : [];
        buttons.forEach(function (btn) {
            if (!isLiveRoot(btn)) return;

            var txt = (btn.innerText || btn.textContent || "").trim().toLowerCase();
            var href = (btn.getAttribute("href") || "").toLowerCase();
            var cls = (btn.className || "").toString().toLowerCase();

            if (
                txt === "block" ||
                txt.indexOf("block") !== -1 ||
                href.indexOf("block") !== -1 ||
                cls.indexOf("lead-block") !== -1
            ) {
                btn.remove();
            }
        });
    }

    removeLiveBlockButtons(document);

    var obs = new MutationObserver(function (mutations) {
        mutations.forEach(function (m) {
            m.addedNodes.forEach(function (node) {
                if (node.nodeType === 1) removeLiveBlockButtons(node);
            });
        });
    });

    obs.observe(document.body, { childList: true, subtree: true });
})();
</script>
<!-- LEADBOT LIVE SCAN REMOVE BLOCK BUTTON END -->




<!-- LEADBOT LIVE SCAN GLOBAL REMOVE BLOCK BUTTON START -->
<style>
/* Hide Block button on live/pre-dashboard scan page only. */
body.leadbot-live-page .lead-block-one-js,
body.leadbot-live-page .leadbot-block-one-js,
body.leadbot-live-page a[href*="block"],
body.leadbot-live-page button[data-action*="block"],
body.leadbot-live-page button[data-action="block"] {
    display: none !important;
}
</style>
<!-- LEADBOT LIVE SCAN GLOBAL REMOVE BLOCK BUTTON END -->

<!-- LEADBOT MOBILE HEADER FIX START -->
<style>
/* Same hamburger pattern as /compare, /history, and report pages
   (see static/css/styles.css "APP MOBILE HAMBURGER NAV" section). This
   page is plain HTML (not Jinja) so it can't share that stylesheet's
   rules directly, but reuses the same class-free JS contract via
   [data-nav-toggle]/[data-nav-overlay] and /static/js/mobile-nav.js. */
.leadbot-dashboard-page .app-nav-toggle {
    display: none;
}

.leadbot-dashboard-page .app-nav-overlay {
    display: none;
}

@media (max-width: 700px) {
    /* .hero > div.leadbot-brand matches the same element as .hero > div:first-child
       (the earlier grid-layout rule) at equal specificity, so being declared last
       here wins the cascade tie and actually forces this flex layout instead of
       that one. Flexbox (not grid + display:contents) so the hamburger's position
       never depends on how tall the title/subtitle block is, and so it renders
       correctly on every engine. A prior version used CSS Grid with
       display:contents to dissolve .leadbot-brand-left and place the logo and
       title on separate grid rows; WebKit has a long-standing bug where
       display:contents on a grid item breaks minmax(0,1fr) sizing for the
       dissolved element's former children, collapsing the title's width toward 0
       and wrapping it one letter per line on real Safari/iOS (Chromium doesn't
       have this bug, which is why that version looked fine in automated checks
       but broke on a real phone). This version keeps the existing DOM (title
       still nested inside .leadbot-brand-left) and only uses plain flexbox:
       .leadbot-brand-left becomes a column (logo, then title, title full width),
       the outer .leadbot-brand row top-aligns .leadbot-brand-left against the
       hamburger so a taller title can never move it, and the hamburger gets a
       small top margin (see its rule further below) to sit centered against the
       fixed-height logo specifically rather than the whole column. Matches the
       same logo-top / hamburger-top-right / title-below structure used on
       /compare, /history, and report.html (see static/css/styles.css). */
    .leadbot-dashboard-page .hero > div.leadbot-brand {
        display: flex !important;
        flex-direction: row !important;
        flex-wrap: nowrap !important;
        align-items: flex-start !important;
        justify-content: space-between !important;
        text-align: left !important;
        gap: 12px !important;
    }

    .leadbot-dashboard-page .leadbot-brand-left {
        display: flex !important;
        flex-direction: column !important;
        align-items: flex-start !important;
        text-align: left !important;
        flex: 1 1 auto !important;
        min-width: 0 !important;
        gap: 6px !important;
    }

    .leadbot-dashboard-page .leadbot-logo-link {
        justify-content: flex-start !important;
        width: auto !important;
        /* Without these the link keeps its intrinsic (logo-sized) width and
           spills past .leadbot-brand-left's flex-shrunk column, which is
           what let the logo slide under the hamburger at 320px. */
        max-width: 100% !important;
        min-width: 0 !important;
    }

    .leadbot-dashboard-page .leadbot-brand-left > div {
        width: 100% !important;
        min-width: 0 !important;
    }

    /* 320px overlap fix.
       At 320px the usable brand row is 236px (320 - 2x14 container padding
       - 2x28 hero padding). The row is [.leadbot-brand-left] + 12px gap +
       [44px hamburger], so the left column shrinks to 180px. The logo,
       however, was pinned at height:54px with width:auto, giving it a fixed
       intrinsic ~221px -- 41px wider than its own column -- so it overflowed
       to the right and sat underneath the hamburger (measured: logo right
       edge 263px vs hamburger left edge 234px = 29px of overlap).
       Swapping the fixed height for max-height + max-width:100% lets the
       logo scale down proportionally only when the column is genuinely too
       narrow. At 375px and up the column is >= 235px, so max-height still
       binds first and the rendered logo is byte-for-byte the same as before
       (verified at 375px and 768px). Aspect ratio is preserved because both
       width and height stay auto. */
    .leadbot-dashboard-page .leadbot-logo {
        height: auto !important;
        max-height: 54px !important;
        max-width: min(225px, 100%) !important;
        width: auto !important;
    }

    .leadbot-dashboard-page .leadbot-brand-left h1 {
        font-size: 20px !important;
        line-height: 1.1 !important;
        margin: 0 !important;
    }

    .leadbot-dashboard-page .leadbot-brand-left p {
        font-size: 12.5px !important;
        line-height: 1.3 !important;
        max-width: 100% !important;
        margin: 0 !important;
    }

    /* #leadbotNav below is position:fixed with z-index:1001 and spans
       right:0 to min(78vw,300px) wide, which physically covers this
       button's location in the header (also at the far right edge) once
       open. Without its own stacking context above the panel, a second
       tap on the hamburger hits the panel instead of the button, so the
       "tap again to close" behavior is unreachable. */
    .leadbot-dashboard-page .app-nav-toggle {
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        width: 44px !important;
        height: 44px !important;
        margin: 5px 0 0 0 !important;
        padding: 0 !important;
        border-radius: 10px !important;
        border: 1px solid rgba(255,255,255,.24) !important;
        background: rgba(255,255,255,.08) !important;
        color: #ffffff !important;
        cursor: pointer !important;
        flex: 0 0 auto !important;
        position: relative !important;
        z-index: 1002 !important;
    }

    .leadbot-dashboard-page .app-nav-toggle svg {
        width: 22px !important;
        height: 22px !important;
        pointer-events: none !important;
    }

    #leadbotNav {
        position: fixed !important;
        top: 0 !important;
        right: 0 !important;
        bottom: 0 !important;
        left: auto !important;
        margin: 0 !important;
        width: min(78vw, 300px) !important;
        max-width: none !important;
        height: 100vh !important;
        box-sizing: border-box !important;
        display: flex !important;
        flex-direction: column !important;
        align-items: stretch !important;
        justify-content: flex-start !important;
        gap: 2px !important;
        padding: 84px 20px 24px !important;
        background: #07152f !important;
        box-shadow: -18px 0 50px rgba(0,0,0,.35) !important;
        transform: translateX(100%) !important;
        visibility: hidden !important;
        transition: transform .2s ease, visibility .2s !important;
        z-index: 1001 !important;
    }

    #leadbotNav.is-open {
        transform: translateX(0) !important;
        visibility: visible !important;
    }

    #leadbotNav a {
        width: 100% !important;
        max-width: none !important;
        min-height: 44px !important;
        display: flex !important;
        align-items: center !important;
        justify-content: flex-start !important;
        text-align: left !important;
        background: transparent !important;
        border: 0 !important;
        border-bottom: 1px solid rgba(255,255,255,.12) !important;
        border-radius: 0 !important;
        padding: 12px 4px !important;
        margin: 0 !important;
        color: #ffffff !important;
        font-weight: 700 !important;
        font-size: 16px !important;
        box-shadow: none !important;
        white-space: normal !important;
    }

    #leadbotNav a:last-child {
        border-bottom: 0 !important;
    }

    .leadbot-dashboard-page .app-nav-overlay {
        position: fixed !important;
        inset: 0 !important;
        background: rgba(5, 10, 20, .5) !important;
        z-index: 1000 !important;
    }

    .leadbot-dashboard-page .app-nav-overlay.is-open {
        display: block !important;
    }

    .leadbot-dashboard-page .container {
        padding: 14px !important;
    }
}
</style>
<!-- LEADBOT MOBILE HEADER FIX END -->

<!-- LEADBOT MOBILE LEAD CARD FIX START -->
<style>
@media (max-width: 700px) {
    /* Reclaim the desktop delete/block-button gutter so the title/domain
       block gets the full card width instead of ~45% of it. */
    .lead-head {
        align-items: stretch !important;
        padding-right: 8px !important;
    }

    .lead-head > div:first-child {
        min-width: 0 !important;
        width: 100% !important;
    }

    /* A page-load script moves this button out of form.lead-contact-edit-form
       into .leadbot-save-details-row, so a plain ".lead-contact-save" class
       selector loses to the existing "button.lead-contact-save" (type+class)
       rule regardless of source order. Match that specificity directly. */
    .lead-contact-save,
    button.lead-contact-save,
    .lead-address-box button,
    .lead-address-box button[type="submit"] {
        min-height: 44px !important;
        padding-top: 10px !important;
        padding-bottom: 10px !important;
        width: 100% !important;
    }
}
</style>
<!-- LEADBOT MOBILE LEAD CARD FIX END -->

<!-- LEADBOT MOBILE READABILITY FIX START -->
<style>
@media (max-width: 700px) {
    /* Several sidebar tools (Exports title, Blocked Domains box, badges,
       Save Details button) were deliberately shrunk for a dense desktop
       sidebar and never scaled back up for mobile, leaving them well under
       comfortable reading/tap size on a phone. Restore readable sizes here
       without touching the desktop-only rules above. */

    #exports {
        font-size: 18px !important;
        line-height: 1.25 !important;
    }

    .leadbot-block-domains-box {
        padding: 14px !important;
    }

    .leadbot-block-domains-box h2 {
        font-size: 16px !important;
        line-height: 1.25 !important;
    }

    .leadbot-block-domains-box label {
        font-size: 12px !important;
    }

    .leadbot-block-domains-box textarea {
        min-height: 72px !important;
        font-size: 15px !important;
        padding: 10px 12px !important;
    }

    .leadbot-block-domains-box .leadbot-secondary-btn {
        min-height: 44px !important;
        padding: 12px 14px !important;
        font-size: 14px !important;
    }

    .leadbot-block-domains-box .help {
        font-size: 12px !important;
        line-height: 1.4 !important;
    }

    .lead-card .badges span {
        font-size: 12.5px !important;
        padding: 7px 11px !important;
    }

    .lead-contact-save,
    button.lead-contact-save {
        font-size: 13px !important;
    }
}
</style>
<!-- LEADBOT MOBILE READABILITY FIX END -->

<!-- LEADBOT MOBILE FORM USABILITY FIX START -->
<style>
@media (max-width: 700px) {
    /* Run Lead Finder was a shrunk-down desktop form: 12px uppercase
       labels, 42-44px inputs at 15px font (triggers mobile zoom-on-focus
       below 16px), a 13px "Advanced settings" toggle, and a 46px start
       button. Bring the whole form up to real mobile-app scale. */
    .container {
        padding: 10px;
    }

    label {
        font-size: 15px;
        margin: 16px 0 7px;
    }

    input,
    select,
    .leadbot-select {
        min-height: 48px;
        font-size: 16px;
    }

    .leadbot-advanced {
        padding: 14px;
    }

    .leadbot-advanced summary {
        font-size: 15px;
        min-height: 24px;
    }

    /* #leadbotStartScanButton / #leadbotRunForm .leadbot-start-btn (ID
       specificity) locks this to 46px/15px elsewhere in this file, so a
       plain class selector loses regardless of !important. Match the ID. */
    .leadbot-start-btn,
    #leadbotStartScanButton,
    #leadbotRunForm .leadbot-start-btn {
        min-height: 52px !important;
        font-size: 16px !important;
    }
}
</style>
<!-- LEADBOT MOBILE FORM USABILITY FIX END -->

<script>
(function () {
    function isLiveScanPage() {
        var path = (window.location.pathname || "").toLowerCase();

        // Strict path-only check.
        // The /lead-bot dashboard can contain text like "Open Desktop" or "Live Scan",
        // so text-based detection wrongly hides dashboard Block buttons.
        return path.indexOf("/lead-bot/live") !== -1;
    }

    function markLivePage() {
        if (isLiveScanPage()) {
            document.body.classList.add("leadbot-live-page");
        }
    }

    function isBlockButton(el) {
        if (!el) return false;

        var txt = (el.innerText || el.textContent || "").trim().toLowerCase();
        var href = (el.getAttribute && el.getAttribute("href") || "").toLowerCase();
        var cls = (el.className || "").toString().toLowerCase();
        var id = (el.id || "").toLowerCase();
        var action = (el.getAttribute && (
            el.getAttribute("data-action") ||
            el.getAttribute("data-mode") ||
            el.getAttribute("name") ||
            ""
        ) || "").toLowerCase();

        return (
            txt === "block" ||
            txt === "🚫 block" ||
            txt.indexOf("block") !== -1 ||
            href.indexOf("block") !== -1 ||
            cls.indexOf("block") !== -1 ||
            id.indexOf("block") !== -1 ||
            action.indexOf("block") !== -1
        );
    }

    function removeBlockButtons(root) {
        if (!/\/lead-bot\/live\//.test(window.location.pathname || "")) return;
        if (!isLiveScanPage()) return;

        markLivePage();

        root = root || document;
        var buttons = root.querySelectorAll ? root.querySelectorAll("a, button") : [];

        buttons.forEach(function (btn) {
            if (isBlockButton(btn)) {
                btn.remove();
            }
        });
    }

    function start() {
        markLivePage();
        removeBlockButtons(document);

        var obs = new MutationObserver(function (mutations) {
            mutations.forEach(function (m) {
                m.addedNodes.forEach(function (node) {
                    if (node.nodeType === 1) {
                        removeBlockButtons(node);
                    }
                });
            });
        });

        obs.observe(document.body, { childList: true, subtree: true });

        // Live cards often render after status polling, so keep sweeping lightly.
        var tries = 0;
        var timer = setInterval(function () {
            tries += 1;
            removeBlockButtons(document);
            if (tries >= 60) clearInterval(timer);
        }, 500);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
</script>
<!-- LEADBOT LIVE SCAN GLOBAL REMOVE BLOCK BUTTON END -->








<!-- LEADBOT PERMANENT INFO BAR FIX START -->
<script>
(function () {
    function titleCase(s) {
        return (s || "")
            .replace(/[_-]+/g, " ")
            .replace(/\s+/g, " ")
            .trim()
            .replace(/\b[a-z]/g, function (m) { return m.toUpperCase(); });
    }

    function parseFromBadKeyword(raw) {
        var cleaned = (raw || "")
            .toLowerCase()
            .replace(/\s+/g, " ")
            .trim();

        // bagel store erie pa 20260612 112100 -> bagel store erie pa
        cleaned = cleaned.replace(/\b20\d{6}\s+\d{6}\b/g, "").trim();

        var parts = cleaned.split(" ").filter(Boolean);

        if (parts.length >= 4) {
            var state = parts.pop();
            var city = parts.pop();

            return {
                keyword: titleCase(parts.join(" ")),
                location: titleCase(city + " " + state)
            };
        }

        return {
            keyword: titleCase(cleaned),
            location: ""
        };
    }

    function parseFromFilename(raw) {
        var name = (raw || "").split("/").pop().split("?")[0].split("#")[0];

        name = name.replace(/\.csv$/i, "");
        name = name.replace(/^leads_+/i, "");
        name = name.replace(/_desktop$/i, "");
        name = name.replace(/_enriched$/i, "");
        name = name.replace(/_\d{8}_\d{6}$/i, "");

        var parts = name.split("_").filter(Boolean);

        if (parts.length >= 3) {
            var state = parts.pop();
            var city = parts.pop();

            return {
                keyword: titleCase(parts.join(" ")),
                location: titleCase(city + " " + state)
            };
        }

        return {
            keyword: titleCase(parts.join(" ")),
            location: ""
        };
    }

    function getCurrentParsedValues() {
        // Best source: URL file param.
        try {
            var params = new URLSearchParams(window.location.search || "");
            var file = params.get("file") || params.get("filename") || params.get("export") || "";
            if (file && /\.csv/i.test(file)) {
                return parseFromFilename(file);
            }
        } catch (e) {}

        // Second source: visible bad keyword value.
        var text = document.body.innerText || "";
        var bad = text.match(/[a-z][a-z\s]+?\s+[a-z]+\s+[a-z]{2}\s+20\d{6}\s+\d{6}/i);
        if (bad) {
            return parseFromBadKeyword(bad[0]);
        }

        // Last source: any CSV in the page.
        var html = document.documentElement.innerHTML || "";
        var files = html.match(/[A-Za-z0-9_-]+\.csv/g) || [];

        for (var i = 0; i < files.length; i++) {
            if (/_desktop\.csv$/i.test(files[i])) {
                return parseFromFilename(files[i]);
            }
        }

        if (files.length) return parseFromFilename(files[0]);

        return { keyword: "", location: "" };
    }

    function findInfoBoxes() {
        var boxes = [];

        document.querySelectorAll("div, section, article").forEach(function (el) {
            var txt = (el.innerText || "").trim();

            if (
                /\bKeyword\b/i.test(txt) &&
                /\bLocation\b/i.test(txt) &&
                /\bLeads\b/i.test(txt) &&
                txt.length < 500
            ) {
                boxes.push(el);
            }
        });

        // Smallest useful containers first.
        boxes.sort(function (a, b) {
            return (a.innerText || "").length - (b.innerText || "").length;
        });

        return boxes.slice(0, 5);
    }

    function setLabelValueInBox(box, label, value) {
        if (!box || !value) return false;

        var changed = false;
        var nodes = Array.from(box.querySelectorAll("b, strong, span, div, p"));

        nodes.forEach(function (node) {
            var txt = (node.innerText || node.textContent || "").trim().toLowerCase();
            if (txt !== label.toLowerCase()) return;

            var parent = node.parentElement;
            if (!parent) return;

            var candidates = Array.from(parent.children).filter(function (child) {
                if (child === node) return false;
                var childText = (child.innerText || child.textContent || "").trim();
                return childText && childText.toLowerCase() !== label.toLowerCase();
            });

            if (candidates.length) {
                if ((candidates[0].textContent || "").trim() !== value) {
                    candidates[0].textContent = value;
                    changed = true;
                }
            } else {
                // Fallback for plain text directly after label.
                var html = parent.innerHTML;
                var re = new RegExp("(" + label + "\\s*</[^>]+>\\s*)([^<]+)", "i");
                var newHtml = html.replace(re, "$1" + value);
                if (newHtml !== html) {
                    parent.innerHTML = newHtml;
                    changed = true;
                }
            }
        });

        return changed;
    }

    function directTextRepair(parsed) {
        if (!parsed.keyword || !parsed.location) return;

        var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);
        var node;

        while ((node = walker.nextNode())) {
            var txt = (node.nodeValue || "").replace(/\s+/g, " ").trim();

            if (/\b20\d{6}\s+\d{6}\b/.test(txt) && txt.toLowerCase().indexOf(".csv") === -1) {
                node.nodeValue = parsed.keyword;
            }

            if (txt.toLowerCase() === "desktop") {
                node.nodeValue = parsed.location;
            }
        }
    }

    function fixInfoBar() {
        var parsed = getCurrentParsedValues();
        if (!parsed.keyword || !parsed.location) return;

        var boxes = findInfoBoxes();

        boxes.forEach(function (box) {
            setLabelValueInBox(box, "Keyword", parsed.keyword);
            setLabelValueInBox(box, "Location", parsed.location);
            setLabelValueInBox(box, "Market", parsed.location);
        });

        directTextRepair(parsed);
    }

    function start() {
        // Fix immediately.
        fixInfoBar();

        // Fix after other scripts/polling rewrite it.
        setTimeout(fixInfoBar, 100);
        setTimeout(fixInfoBar, 500);
        setTimeout(fixInfoBar, 1200);
        setTimeout(fixInfoBar, 2500);

        // Permanent watchdog. Yes, ugly. But the old script is uglier.
        setTimeout(fixInfoBar, 300);
    setTimeout(fixInfoBar, 1200);
    setTimeout(fixInfoBar, 2500);

        var obs = new MutationObserver(function () {
            fixInfoBar();
        });

        obs.observe(document.body, {
            childList: true,
            subtree: true,
            characterData: true
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
</script>
<!-- LEADBOT PERMANENT INFO BAR FIX END -->




<!-- LEADBOT EMPTY EXPORT REDIRECT TO DESKTOP START -->
<script>
(function () {
    function pageIsEmptyDashboard() {
        var txt = (document.body.innerText || "").toLowerCase();
        return (
            txt.indexOf("no leads found yet") !== -1 &&
            txt.indexOf("run the bot or select an export") !== -1
        );
    }

    function currentFile() {
        try {
            var params = new URLSearchParams(window.location.search || "");
            return params.get("file") || params.get("filename") || params.get("export") || "";
        } catch (e) {
            return "";
        }
    }

    function cleanCsvName(s) {
        s = String(s || "");
        var m = s.match(/[A-Za-z0-9_-]+\.csv/i);
        return m ? m[0] : "";
    }

    function findDesktopExport() {
        var cur = cleanCsvName(currentFile());
        var links = Array.from(document.querySelectorAll("a[href], .file-link"));

        var found = [];

        links.forEach(function (a) {
            var href = a.getAttribute("href") || "";
            var txt = a.innerText || "";
            var csv = cleanCsvName(href) || cleanCsvName(txt);

            if (!csv) return;
            if (csv === cur) return;

            var score = 0;
            if (/_desktop\.csv$/i.test(csv)) score += 100;
            if (/\.csv$/i.test(csv)) score += 1;

            found.push({
                csv: csv,
                href: href,
                score: score
            });
        });

        found.sort(function (a, b) {
            return b.score - a.score;
        });

        if (!found.length) return "";

        var best = found[0];

        if (best.href && best.href !== "#" && best.href.indexOf("javascript:") !== 0) {
            if (best.href.indexOf("/lead-bot") !== -1 || best.href.indexOf("file=") !== -1) {
                return best.href;
            }
        }

        return "/lead-bot?file=" + encodeURIComponent(best.csv) + "#results";
    }

    function fixEmptyExport() {
        if (!pageIsEmptyDashboard()) return;

        var href = findDesktopExport();
        if (!href) return;

        console.log("LeadBot empty export selected; redirecting to desktop export:", href);
        window.location.href = href;
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", function () {
            setTimeout(fixEmptyExport, 250);
            setTimeout(fixEmptyExport, 900);
        });
    } else {
        setTimeout(fixEmptyExport, 250);
        setTimeout(fixEmptyExport, 900);
    }
})();
</script>
<!-- LEADBOT EMPTY EXPORT REDIRECT TO DESKTOP END -->


<!-- LEADBOT FORCE LIVE START SUBMIT START -->
<script>
(function () {
    if (window.__leadbotForceLiveStartSubmitInstalled) return;
    window.__leadbotForceLiveStartSubmitInstalled = true;

    function fieldValue(form, name, fallback) {
        var el = form.querySelector('[name="' + name + '"]');
        var value = el ? String(el.value || "").trim() : "";
        return value || fallback || "";
    }

    function numberField(form, hiddenName, displayId, fallback) {
        var hidden = form.querySelector('[name="' + hiddenName + '"]');
        var display = displayId ? document.getElementById(displayId) : null;

        var value = "";

        if (display && String(display.value || "").trim()) {
            value = String(display.value || "").trim();
        } else if (hidden && String(hidden.value || "").trim()) {
            value = String(hidden.value || "").trim();
        }

        value = parseInt(value || fallback, 10);

        if (!Number.isFinite(value) || value < 1) {
            value = fallback;
        }

        return value;
    }

    function buildLiveStartFormData(form) {
        var keyword = fieldValue(form, "keyword", "");
        var market = fieldValue(form, "market", "");
        // The visible form no longer has an Industry field. The backend job
        // schema still stores "industry", so derive it from the keyword the
        // user actually typed rather than requiring a second input.
        var industry = keyword;

        var limit = numberField(form, "limit", "leadbotLimitDisplay", 25);
        var perQueryLimit = numberField(form, "per_query_limit", "leadbotPerQueryLimitDisplay", 12);
        var maxQueries = numberField(form, "max_queries", "leadbotMaxQueriesDisplay", 12);

        var preset = document.getElementById("scanSizePreset");
        if (preset) {
            if (preset.value === "preview") {
                limit = 1;
                perQueryLimit = 4;
                maxQueries = 2;
            } else if (preset.value === "quick") {
                limit = 8;
                perQueryLimit = 8;
                maxQueries = 4;
            } else if (preset.value === "standard") {
                limit = 25;
                perQueryLimit = 12;
                maxQueries = 6;
            } else if (preset.value === "deep") {
                limit = 50;
                perQueryLimit = 12;
                maxQueries = 10;
            }
        }

        var formData = new FormData(form);
        formData.set("keyword", keyword);
        formData.set("market", market);
        formData.set("industry", industry);
        formData.set("limit", String(limit));
        formData.set("per_query_limit", String(perQueryLimit));
        formData.set("max_queries", String(maxQueries));

        return formData;
    }

    function setMarketError(show) {
        var errEl = document.getElementById("leadbotMarketError");
        var marketEl = document.getElementById("leadbotMarketInput");
        if (errEl) errEl.hidden = !show;
        if (marketEl) marketEl.setAttribute("aria-invalid", show ? "true" : "false");
    }

    var LEADBOT_START_BTN_DEFAULT_TEXT = "Start Lead Finder Scan";

    function resetStartScanButton() {
        var btn = document.getElementById("leadbotStartScanButton");
        if (btn) {
            btn.disabled = false;
            btn.textContent = LEADBOT_START_BTN_DEFAULT_TEXT;
        }
    }

    // Rejections (429/403/400/other) land here instead of an alert() +
    // page reload, so a blocked submission never lands the visitor on the
    // same empty/stale results view a genuine zero-lead scan would show --
    // see "The scan completed, but no qualifying leads were found for this
    // search." below, which is the ONLY place that exact copy is used.
    function setStartScanMessage(text, kind) {
        var el = document.getElementById("leadbotStartScanMessage");

        if (!text) {
            if (el) {
                el.hidden = true;
                el.textContent = "";
                el.removeAttribute("data-kind");
            }
            return;
        }

        if (el) {
            el.hidden = false;
            el.textContent = text;
            el.setAttribute("data-kind", kind || "server-error");
        }
    }

    function formatRetryAfterSeconds(value) {
        var seconds = parseInt(value, 10);
        if (!seconds || seconds <= 0) return "";
        if (seconds < 60) return " Try again in about " + seconds + (seconds === 1 ? " second." : " seconds.");
        var minutes = Math.ceil(seconds / 60);
        return " Try again in about " + minutes + (minutes === 1 ? " minute." : " minutes.");
    }

    // A stale embedded CSRF token is recovered automatically -- the
    // visitor never has to understand or click anything for it. Logged-in
    // users get a fresh token from /lead-bot/csrf-token (the same
    // always-current-token endpoint already used elsewhere) and the exact
    // same submission is retried silently, once. Guests use a separate
    // cookie-based double-submit CSRF pair that can only be re-minted by
    // an actual page load (see _ensure_guest_cookies() in app/main.py), so
    // for guests -- and as the final fallback if a logged-in user's retry
    // still 403s -- a real reload happens automatically instead.
    function recoverExpiredSessionAndReload() {
        setStartScanMessage("Your session expired. Refreshing the page...", "session-expired");
        window.location.reload();
    }

    function submitLiveStart(form, isRetry) {
        fetch("/lead-bot/live-start", {
            method: "POST",
            body: buildLiveStartFormData(form),
        }).then(function (resp) {
            if (resp.ok || resp.redirected) {
                window.location.href = resp.url;
                return;
            }

            // A rejected submission always restores the form -- it never
            // redirects or reloads into the results view, since that would
            // be indistinguishable from a scan that actually ran and found
            // nothing.
            resetStartScanButton();

            if (resp.status === 429) {
                var retryText = formatRetryAfterSeconds(resp.headers.get("Retry-After"));
                setStartScanMessage(
                    "Guest scan limit reached. You can run up to 3 guest scans per hour. "
                    + "Create an account for full access or try again later." + retryText,
                    "rate-limit"
                );
                return;
            }

            if (resp.status === 403) {
                if (!isRetry && !window.LEADBOT_IS_GUEST) {
                    fetch("/lead-bot/csrf-token")
                        .then(function (tokenResp) { return tokenResp.ok ? tokenResp.json() : null; })
                        .then(function (data) {
                            if (data && data.csrf_token) {
                                var tokenInput = form.querySelector('input[name="csrf_token"]');
                                if (tokenInput) tokenInput.value = data.csrf_token;
                                window.LEADBOT_CSRF_TOKEN = data.csrf_token;
                                submitLiveStart(form, true);
                            } else {
                                recoverExpiredSessionAndReload();
                            }
                        })
                        .catch(recoverExpiredSessionAndReload);
                    return;
                }

                recoverExpiredSessionAndReload();
                return;
            }

            if (resp.status === 400) {
                setStartScanMessage("Please check the keyword and market fields and try again.", "validation");
                return;
            }

            setStartScanMessage("Something went wrong starting the scan. Please try again in a moment.", "server-error");
        }).catch(function () {
            resetStartScanButton();
            setStartScanMessage("Could not reach the server. Please check your connection and try again.", "network-error");
        });
    }

    function launchLiveStart(event) {
        var form = document.getElementById("leadbotRunForm");
        if (!form) return;

        var keyword = fieldValue(form, "keyword", "");
        var market = fieldValue(form, "market", "");

        setMarketError(!market);

        if (!keyword || !market) {
            if (event) {
                event.preventDefault();
                event.stopPropagation();
                if (event.stopImmediatePropagation) {
                    event.stopImmediatePropagation();
                }
            }

            var marketEl = document.getElementById("leadbotMarketInput");
            var keywordEl = document.getElementById("leadbotKeywordInput");
            if (!market && marketEl) {
                marketEl.focus();
            } else if (!keyword && keywordEl) {
                keywordEl.focus();
            }

            return;
        }

        if (event) {
            event.preventDefault();
            event.stopPropagation();
            if (event.stopImmediatePropagation) {
                event.stopImmediatePropagation();
            }
        }

        var btn = document.getElementById("leadbotStartScanButton");
        if (btn) {
            btn.disabled = true;
            btn.textContent = "Starting Lead Finder...";
        }
        setStartScanMessage("");

        submitLiveStart(form, false);
    }

    var marketInputEl = document.getElementById("leadbotMarketInput");
    if (marketInputEl) {
        marketInputEl.addEventListener("input", function () {
            if (String(marketInputEl.value || "").trim()) {
                setMarketError(false);
            }
        });
    }

    document.addEventListener("click", function (event) {
        var btn = event.target && event.target.closest ? event.target.closest("#leadbotStartScanButton") : null;
        if (!btn) return;
        launchLiveStart(event);
    }, true);

    document.addEventListener("submit", function (event) {
        var form = event.target;
        if (!form || form.id !== "leadbotRunForm") return;
        launchLiveStart(event);
    }, true);
})();
</script>
<!-- LEADBOT FORCE LIVE START SUBMIT END -->
















<!-- LEADBOT REMOVE HANGING DELETE TEXT START -->
<script>
(function () {
    function removeHangingDeleteText() {
        var cardSelectors = [
            ".lead-card",
            ".leadbot-card",
            ".leadbot-lead-card",
            ".lead-result-card"
        ];

        var cards = [];
        cardSelectors.forEach(function (selector) {
            document.querySelectorAll(selector).forEach(function (card) {
                if (cards.indexOf(card) === -1) cards.push(card);
            });
        });

        cards.forEach(function (card) {
            Array.from(card.querySelectorAll("a")).forEach(function (a) {
                var text = (a.textContent || "").trim().toLowerCase();
                var cls = (a.className || "").toString().toLowerCase();

                if (text !== "delete") return;

                // Keep real styled delete buttons/actions.
                if (cls.indexOf("btn") !== -1) return;
                if (cls.indexOf("button") !== -1) return;
                if (cls.indexOf("action") !== -1) return;
                if (cls.indexOf("danger") !== -1) return;
                if (cls.indexOf("pill") !== -1) return;

                // Remove only loose top-level hanging delete links.
                var parent = a.parentElement;
                if (parent === card || parent.parentElement === card) {
                    a.remove();
                }
            });
        });
    }

    document.addEventListener("DOMContentLoaded", removeHangingDeleteText);
    setTimeout(removeHangingDeleteText, 250);
    setTimeout(removeHangingDeleteText, 1000);
})();
</script>
<!-- LEADBOT REMOVE HANGING DELETE TEXT END -->





</body>
</html>
"""

    page = page.replace("__SEO_META__", seo_meta.render_seo_meta_html(seo_meta.LEAD_FINDER_PAGE))
    page = page.replace(
        "__WEBAPP_JSONLD__",
        seo_meta.render_webapplication_jsonld(
            seo_meta.LEAD_FINDER_PAGE.title,
            seo_meta.LEAD_FINDER_PAGE.description,
            seo_meta.LEAD_FINDER_PAGE.canonical_path,
        ),
    )
    page = page.replace("__FILES__", "".join(file_links) if file_links else '<div class="empty">No exports yet.</div>')
    page = page.replace("__BLOCKLIST_PANEL__", render_blocklist_panel(current_user, csrf_token))
    page = page.replace("__SELECTED__", html.escape(selected_name))
    page = page.replace("__COUNT__", str(len(rows)))
    page = page.replace("__DOWNLOAD__", download)
    from agents.leadbot_block_gate import blocklist_owner_key as _lca_owner_key
    page = page.replace("__CARDS__", lead_cards(
        rows, selected_name=selected.name if selected else "", csrf_token=csrf_token,
        owner_key=_lca_owner_key(current_user) if current_user else "",
    ))
    page = page.replace(
        "__HISTORY_NAV_LINK__",
        '<a href="/history">History</a>\n                ' if current_user else "",
    )
    page = page.replace(
        "__AUTH_NAV_LINK__",
        '<a href="/logout">Logout</a>'
        if current_user
        else '<a href="/login">Login</a>\n                <a href="/create-account">Create Account</a>',
    )
    page = page.replace("__CSRF_TOKEN__", html.escape(csrf_token or ""))
    page = page.replace("__IS_GUEST_JS__", "false" if current_user else "true")
    page = page.replace(
        "__GUEST_NOTE__",
        ""
        if current_user
        else (
            '<p class="leadbot-guest-note" style="margin:0 0 16px;color:#64748b;'
            'font-size:12.5px;line-height:1.5;">Guest preview: up to 3 scans per '
            "hour with limited results. No account required for beta testing, "
            "and your contact information is not required.</p>"
        ),
    )

    page = _leadbot_remove_dataforseo_ui_for_non_admin(page, current_user=current_user)
    page = _leadbot_remove_advanced_scan_controls_for_non_admin(page, current_user=current_user)
    if current_user:
        page = page.replace("</body>", _actii_crm_modal(csrf_token) + "</body>")
    return page


def _actii_crm_modal(csrf_token=""):
    """Small review form; source information stays with the server-side import."""
    token = json.dumps(csrf_token or "")
    return f"""
<style>
.lead-crm-action,.leadbot-save-details-row {{ display:flex; flex-wrap:wrap; align-items:center; gap:8px; }}
.leadbot-save-details-row > button,.lead-crm-action > button {{ margin-top:0 !important; }}
.lead-add-crm:disabled {{ opacity:.65; cursor:default; }}
.lead-action-disabled {{ background:#f1f5f9; color:#64748b; border:1px dashed #94a3b8; border-radius:999px; padding:6px 12px; min-height:28px; font:inherit; font-size:10px; line-height:1; font-weight:700; cursor:not-allowed; }}
.lead-action-disabled-why {{ flex-basis:100%; color:#64748b; font-size:11px; }}
@media(max-width:700px) {{ .leadbot-save-details-row > .lead-action-disabled {{ min-height:44px; font-size:12px; flex:1 1 auto; }} }}
.lead-add-crm:focus-visible,.crm-actions button:focus-visible {{ outline:3px solid #2563eb; outline-offset:3px; }}
.lead-crm-result {{ overflow-wrap:anywhere; }}
@media(max-width:700px) {{ .leadbot-save-details-row > .lead-add-crm {{ min-height:44px; font-size:12px; flex:1 1 auto; }} }}
.lead-add-crm {{ background:#123d8b; color:#fff; border:0; border-radius:999px; padding:7px 12px; min-height:28px; font:inherit; font-size:10px; line-height:1; font-weight:700; cursor:pointer; }}
.lead-add-crm:hover,.lead-add-crm:focus-visible {{ background:#0d2f6d; }}
.lead-top-competitor {{ display:inline-flex; align-items:center; background:#fff; color:#123d8b; border:1px solid #123d8b; border-radius:999px; padding:6px 12px; min-height:28px; font-size:10px; line-height:1; font-weight:700; text-decoration:none; }}
.lead-top-competitor:hover,.lead-top-competitor:focus-visible {{ background:#eef3fb; outline:3px solid #2563eb; outline-offset:2px; }}
@media(max-width:700px) {{ .leadbot-save-details-row > .lead-top-competitor {{ min-height:44px; font-size:12px; flex:1 1 auto; justify-content:center; }} }}
.crm-dialog {{ width:min(680px, calc(100vw - 28px)); box-sizing:border-box; max-height:calc(100dvh - 28px); overflow:auto; border:0; border-radius:14px; padding:0; box-shadow:0 22px 70px rgba(15,23,42,.35); }}
.crm-dialog::backdrop {{ background:rgba(15,23,42,.58); }}
.crm-dialog form {{ padding:22px; }}
.crm-dialog h2 {{ margin:0 0 6px; color:#0f2f7f; }}
.crm-dialog p {{ margin:0 0 16px; color:#475569; }}
.crm-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
.crm-grid label {{ display:grid; gap:5px; color:#334155; font-weight:700; font-size:14px; }}
.crm-grid input,.crm-grid textarea {{ box-sizing:border-box; min-width:0; width:100%; border:1px solid #cbd5e1; border-radius:8px; padding:9px; font:inherit; font-size:16px; color:#0f172a; background:#fff; }}
.crm-grid .wide {{ grid-column:1 / -1; }} .crm-grid textarea {{ min-height:92px; resize:vertical; }}
.crm-actions {{ display:flex; justify-content:flex-end; gap:10px; margin-top:18px; }}
.crm-actions button {{ padding:10px 14px; border-radius:8px; border:1px solid #94a3b8; font:inherit; font-weight:700; cursor:pointer; }}
.crm-actions .crm-save {{ background:#123d8b; color:#fff; border-color:#123d8b; }}
.crm-message {{ margin-top:12px !important; font-weight:700; }}
@media (max-width:560px) {{ .crm-grid {{ grid-template-columns:1fr; }} .crm-grid .wide {{ grid-column:auto; }} .crm-dialog form {{ padding:18px; }} }}
</style>
<dialog class="crm-dialog" id="actiiCrmDialog" aria-labelledby="actiiCrmTitle">
  <form id="actiiCrmForm">
    <h2 id="actiiCrmTitle">Add lead to ACT II</h2><p>Review the available details before saving. Blank fields remain blank.</p>
    <div class="crm-grid">
      <label>Business name<input name="company_name" required></label>
      <label>Contact name<input name="person_name"></label>
      <label>Website / domain<input name="website"></label>
      <label>Phone number<input name="phone"></label>
      <label>Email address<input name="email" inputmode="email"></label>
      <label>Business address<input name="address"></label>
      <label>Original search<input name="crm_industry" readonly></label>
      <label>Lead score<input name="lead_score" readonly></label>
      <label class="wide">SEO findings / original reference<textarea name="source_note" readonly></textarea></label>
    </div>
    <p class="crm-message" id="actiiCrmMessage" aria-live="polite"></p>
    <div class="crm-actions"><button type="button" id="actiiCrmCancel">Cancel</button><button class="crm-save" type="submit">Add Contact</button></div>
  </form>
</dialog>
<script type="application/json" id="actiiCrmConfig">{token}</script>
<script src="/static/actii-crm.js?v=2026-11-10-crm-autopickup" defer></script>
<style>
.lead-card-manage {{ display:flex; flex-wrap:wrap; justify-content:flex-end; gap:8px; margin-top:12px; }}
.lead-card-manage button {{ margin:0 !important; border-radius:999px; padding:6px 12px; min-height:28px; font:inherit; font-size:10px; line-height:1; font-weight:700; cursor:pointer; }}
.lead-card-manage .lead-card-block {{ background:#fff !important; color:#334155 !important; border:1px solid #94a3b8 !important; }}
.lead-card-manage .lead-card-delete {{ background:#fff !important; color:#b91c1c !important; border:1px solid #fca5a5 !important; }}
.lead-card-manage .lead-card-block:hover,.lead-card-manage .lead-card-block:focus-visible {{ background:#f1f5f9 !important; }}
.lead-card-manage .lead-card-delete:hover,.lead-card-manage .lead-card-delete:focus-visible {{ background:#fef2f2 !important; }}
.lead-card-manage button:focus-visible,.lead-card-undo button:focus-visible {{ outline:3px solid #2563eb; outline-offset:2px; }}
.lead-card-manage button:disabled {{ opacity:.6; cursor:default; }}
.lead-card-undo {{ display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; border:1px dashed #94a3b8; border-radius:14px; background:#f8fafc; padding:12px 16px; margin:0 0 14px; color:#334155; font-size:13px; }}
.lead-card-undo button {{ background:#123d8b; color:#fff; border:0; border-radius:999px; padding:7px 14px; min-height:28px; font:inherit; font-size:11px; font-weight:700; cursor:pointer; }}
.lead-card-action-error {{ flex-basis:100%; color:#b91c1c; font-size:11px; text-align:right; }}
@media(max-width:700px) {{ .lead-card-manage button,.lead-card-undo button {{ min-height:44px; font-size:12px; flex:1 1 auto; }} }}
</style>
<script src="/static/lead-card-actions.js?v=2026-11-10-block-delete" defer></script>
"""

# === LEADBOT CSV SIZE CAP START ===
# Safety guard:
# Do not let the dashboard read/render giant CSV files.
# A 158 MB export once produced a 165 MB dashboard page and caused browser OOM.
try:
    _LEADBOT_ORIGINAL_READ_CSV_ROWS = read_csv_rows

    LEADBOT_DASHBOARD_MAX_CSV_BYTES = 2 * 1024 * 1024
    LEADBOT_DASHBOARD_MAX_PREVIEW_ROWS = 50

    def _leadbot_find_csv_path_from_args(*args, **kwargs):
        from pathlib import Path

        values = list(args) + list(kwargs.values())

        for value in values:
            if isinstance(value, Path):
                candidates = [value]
            elif isinstance(value, str):
                candidates = [Path(value)]
                if not value.startswith("exports/"):
                    candidates.append(Path("exports") / value)
            else:
                continue

            for candidate in candidates:
                try:
                    if candidate.suffix.lower() == ".csv" and candidate.exists():
                        return candidate
                except Exception:
                    pass

        return None

    def read_csv_rows(*args, **kwargs):
        csv_path = _leadbot_find_csv_path_from_args(*args, **kwargs)

        if csv_path is not None:
            try:
                size_bytes = csv_path.stat().st_size
                if size_bytes > LEADBOT_DASHBOARD_MAX_CSV_BYTES:
                    print(
                        f"[LeadBot dashboard] Large CSV preview skipped: "
                        f"{csv_path} ({round(size_bytes / 1024 / 1024, 2)} MB)"
                    )
                    return []
            except Exception as exc:
                print(f"[LeadBot dashboard] CSV size check failed for {csv_path}: {exc}")

        rows = _LEADBOT_ORIGINAL_READ_CSV_ROWS(*args, **kwargs)

        try:
            if isinstance(rows, list) and len(rows) > LEADBOT_DASHBOARD_MAX_PREVIEW_ROWS:
                return rows[:LEADBOT_DASHBOARD_MAX_PREVIEW_ROWS]
        except Exception:
            pass

        return rows

except NameError:
    print("[LeadBot dashboard] read_csv_rows was not available for CSV size cap.")
# === LEADBOT CSV SIZE CAP END ===
