"""
Reusable SEO metadata for LeadMeLeads' public pages.

Single source of truth for title/description/canonical/robots/Open-Graph/
Twitter-card markup and the public-page allowlist, so the three indexable
routes (/, /lead-bot, /compare) render consistent tags instead of
duplicating <head> markup across Jinja templates and a hand-built
HTML string (agents/lead_dashboard_agent.py). robots.txt, sitemap.xml,
and the noindex response middleware all read from the same
PUBLIC_INDEXABLE_PATHS set so they can't drift out of sync with each other.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from datetime import datetime

SITE_NAME = "LeadMeLeads"
SITE_BASE_URL = "https://leadmeleads.com"
# These are site-owned editorial facts, rather than package-template values.
# Keep the publisher logo in sync with the established structured metadata.
SITE_AUTHOR = "LeadMeLeads"
# Named human author for Article schema. None keeps the current Organization
# author. Set ONLY with verified details after owner approval, e.g.
# {"name": "...", "url": "https://www.leadmeleads.com/about", "jobTitle": "...", "sameAs": ["https://www.linkedin.com/in/..."]}
AUTHOR_PERSON: dict | None = None
PUBLISHER_LOGO_URL = f"{SITE_BASE_URL}/static/logo.png"

# The only routes meant to be indexed. robots.txt, sitemap.xml, and the
# noindex response middleware (see app/main.py) all key off this set --
# anything not listed here is noindexed by default, so a new dynamic
# route can't accidentally become indexable just by existing.
PUBLIC_INDEXABLE_PATHS = (
    "/",
    "/lead-bot",
    "/compare",
    "/what-makes-a-good-lead",
    "/how-to-find-local-leads",
    "/how-to-verify-local-business-leads-before-outreach",
    "/local-lead-generation",
    "/lead-list-vs-lead-finder",
    "/how-to-find-website-seo-opportunities-in-a-lead-list",
    "/check-contactability-local-business-leads",
    "/compare-prospect-website-to-outranking-competitor",
    "/resources",
    "/privacy-policy",
)

# Static assets are served from here and must never be noindexed or
# disallowed -- that would risk crawlers being told not to fetch CSS/JS.
STATIC_ASSET_PREFIX = "/static/"

# Crawler-control files. These aren't indexable pages -- they're the
# directives crawlers read to decide what to index -- so they must never
# carry X-Robots-Tag: noindex themselves, regardless of the public page
# allowlist above.
CRAWLER_CONTROL_PATHS = ("/robots.txt", "/sitemap.xml")


@dataclass(frozen=True)
class SeoPage:
    title: str
    description: str
    canonical_path: str
    og_type: str = "website"
    # Site-relative path of the article's hero image (e.g. "/static/...").
    # When set, og:image and twitter:image carry its absolute public URL.
    image_path: str | None = None


def canonical_url(canonical_path: str) -> str:
    path = canonical_path if canonical_path.startswith("/") else f"/{canonical_path}"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return f"{SITE_BASE_URL}{path}"


def absolute_public_url(path: str) -> str:
    """Absolute https URL on the public site for a site-relative asset path."""
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError(f"expected a site-relative path, got {path!r}")
    return f"{SITE_BASE_URL}{path}"


# Owner-approved HTML metadata only. Social cards and schema keep their native values.
# A later editorial change to the native field takes precedence over this release.
APPROVED_HTML_METADATA = {'/check-contactability-local-business-leads': {'title': {'before': 'How to Check for Contactability in Local Business Leads | LeadMeLeads', 'after': 'Check Local Business Lead Contactability | LeadMeLeads'}}, '/compare-prospect-website-to-outranking-competitor': {'title': {'before': "Comparing a Prospect's Website to the Competitor That Outranks It | LeadMeLeads", 'after': 'Compare a Prospect’s Site With Outranking Competitors'}}, '/how-to-find-website-seo-opportunities-in-a-lead-list': {'title': {'before': 'How to Find Website and SEO Opportunities in a Local Lead List | LeadMeLeads', 'after': 'Find Website SEO Opportunities in a Lead List | LeadMeLeads'}}, '/how-to-research-a-plumbing-companys-online-presence-before-outreach': {'title': {'before': "How to Research a Plumbing Company's Online Presence Before Outreach", 'after': 'Research a Plumbing Company’s Online Presence Before Outreach'}}}


def approved_html_metadata(page: SeoPage, field: str) -> str:
    current = getattr(page, field)
    edit = APPROVED_HTML_METADATA.get(page.canonical_path, {}).get(field)
    if edit and current in (edit["before"], edit["after"]):
        return edit["after"]
    return current


def render_seo_meta_html(page: SeoPage) -> str:
    """Render the <title> + description/canonical/robots/OG/Twitter block
    for a public, indexable page. Returns one HTML string meant to be
    inserted directly into that page's <head>."""
    title = html.escape(page.title)
    description = html.escape(page.description)
    search_title = html.escape(approved_html_metadata(page, "title"))
    search_description = html.escape(approved_html_metadata(page, "description"))
    canonical = html.escape(canonical_url(page.canonical_path))
    og_type = html.escape(page.og_type)
    site_name = html.escape(SITE_NAME)
    image_tags = ""
    if page.image_path:
        image = html.escape(absolute_public_url(page.image_path))
        image_tags = (
            f'<meta property="og:image" content="{image}">\n'
            f'<meta name="twitter:image" content="{image}">\n'
        )

    return (
        f'<title>{search_title}</title>\n'
        f'<meta name="description" content="{search_description}">\n'
        f'<link rel="canonical" href="{canonical}">\n'
        f'<meta name="robots" content="index, follow">\n'
        f'<meta property="og:title" content="{title}">\n'
        f'<meta property="og:description" content="{description}">\n'
        f'<meta property="og:url" content="{canonical}">\n'
        f'<meta property="og:type" content="{og_type}">\n'
        f'<meta property="og:site_name" content="{site_name}">\n'
        f'<meta name="twitter:card" content="summary_large_image">\n'
        f'<meta name="twitter:title" content="{title}">\n'
        f'<meta name="twitter:description" content="{description}">\n'
        f'{image_tags}'
    )


NOINDEX_META_HTML = '<meta name="robots" content="noindex, nofollow">\n'


HOME_PAGE = SeoPage(
    title="LeadMeLeads — Find Local Leads Worth Contacting",
    description=(
        "Find local business leads by keyword and location. Review website "
        "gaps, contact details, and clear reasons each lead may be worth "
        "contacting."
    ),
    canonical_path="/",
)

LEAD_FINDER_PAGE = SeoPage(
    title="Local Lead Finder | LeadMeLeads",
    description=(
        "Find local business leads by keyword and location, review contact "
        "details, and prioritize businesses worth contacting."
    ),
    canonical_path="/lead-bot",
)

COMPARE_PAGE = SeoPage(
    title="Website SEO Comparison Tool | LeadMeLeads",
    description=(
        "Compare two websites and uncover practical SEO opportunities, "
        "missing page elements, and clear recommendations in minutes."
    ),
    canonical_path="/compare",
)

GOOD_LEAD_PAGE = SeoPage(
    title="What Makes a Good Lead? A Practical Guide | LeadMeLeads",
    description=(
        "Learn what makes a good lead, how to identify businesses worth "
        "contacting, and why quality matters more than collecting more names."
    ),
    canonical_path="/what-makes-a-good-lead",
    image_path="/static/images/resources/what-makes-a-good-lead-hero.webp",
)

FIND_LOCAL_LEADS_PAGE = SeoPage(
    title="How to Find Local Leads: A Step-by-Step Process | LeadMeLeads",
    description=(
        "Learn how to find local businesses worth reviewing, check contact "
        "details and website signals, and organize prospects before outreach."
    ),
    canonical_path="/how-to-find-local-leads",
    image_path="/static/images/resources/how-to-find-local-leads-hero.webp",
)

VERIFY_LOCAL_BUSINESS_LEADS_PAGE = SeoPage(
    title="Verify Local Business Leads Before Outreach | LeadMeLeads",
    description=(
        "Learn how to verify local business leads before outreach by checking "
        "business status, websites, contact details, locations, and visible "
        "opportunities."
    ),
    canonical_path="/how-to-verify-local-business-leads-before-outreach",
    image_path="/static/images/resources/verify-local-business-leads-before-outreach-hero.webp",
)

LOCAL_LEAD_GENERATION_PAGE = SeoPage(
    title="Local Lead Generation: A Practical Guide for Finding Prospects",
    description=(
        "Compare practical local lead generation methods, from referrals and "
        "directories to search-based prospect research for outbound outreach."
    ),
    canonical_path="/local-lead-generation",
    image_path="/static/images/resources/local-lead-generation-without-giant-list-hero.webp",
)

LEAD_LIST_VS_FINDER_PAGE = SeoPage(
    title="Lead Lists vs Lead Finders: Which Is Better for Prospecting?",
    description=(
        "Compare purchased lead lists with active lead finders across freshness, "
        "targeting, contact data, research time, and prospect relevance."
    ),
    canonical_path="/lead-list-vs-lead-finder",
    image_path="/static/images/resources/lead-lists-vs-lead-finders-hero.webp",
)

FIND_WEBSITE_SEO_OPPORTUNITIES_IN_LEAD_LIST_PAGE = SeoPage(
    title=(
        "How to Find Website and SEO Opportunities in a Local Lead List | "
        "LeadMeLeads"
    ),
    description=(
        "A practical framework for auditing a local lead list to spot "
        "website and SEO gaps worth prioritizing before outreach."
    ),
    canonical_path="/how-to-find-website-seo-opportunities-in-a-lead-list",
    image_path="/static/images/resources/website-seo-opportunities-lead-list-hero.png",
)

CHECK_CONTACTABILITY_LOCAL_BUSINESS_LEADS_PAGE = SeoPage(
    title=(
        "How to Check for Contactability in Local Business Leads | LeadMeLeads"
    ),
    description=(
        "A practical, diagnostic guide to checking contactability in local "
        "business leads so you can prioritize outreach and research using "
        "observable contact signals."
    ),
    canonical_path="/check-contactability-local-business-leads",
    image_path="/static/images/resources/contactability-lead-check-hero.png",
)

COMPARE_PROSPECT_WEBSITE_TO_OUTRANKING_COMPETITOR_PAGE = SeoPage(
    title=(
        "Comparing a Prospect's Website to the Competitor That Outranks It | "
        "LeadMeLeads"
    ),
    description=(
        "How to compare a sales prospect's site against the competitor "
        "outranking it in search: what to measure, and how to present the "
        "gap without overclaiming."
    ),
    canonical_path="/compare-prospect-website-to-outranking-competitor",
    image_path="/static/images/resources/compare-outranking-competitor-hero.png",
)

RESOURCES_PAGE = SeoPage(
    title="Lead Generation Resources | LeadMeLeads",
    description=(
        "Explore practical guides to finding, reviewing, and organizing local "
        "business prospects for thoughtful outreach."
    ),
    canonical_path="/resources",
)

PRIVACY_POLICY_PAGE = SeoPage(
    title="Privacy Policy | LeadMeLeads",
    description=(
        "Read the LeadMeLeads privacy policy, including how Slayer Status "
        "uses WhatsApp Business Platform information."
    ),
    canonical_path="/privacy-policy",
)

ACCESSIBILITY_PAGE = SeoPage(
    title="Accessibility | LeadMeLeads",
    description=(
        "How LeadMeLeads works toward WCAG 2.2 AA, known limitations, and "
        "how to report an accessibility problem."
    ),
    canonical_path="/accessibility",
)

# Single source of truth for the /what-makes-a-good-lead FAQ: the same
# list drives both the visible FAQ section (rendered by the Jinja
# template) and the FAQPage JSON-LD below, so the schema can never drift
# from what a visitor actually sees on the page.
GOOD_LEAD_FAQ = [
    {
        "question": "What makes a good lead?",
        "answer": (
            "A good lead is a business that fits your target market, is "
            "reachable, and gives you a clear reason to reach out. It is "
            "not about how many contacts you have -- it is about how many "
            "of them are actually worth pursuing."
        ),
    },
    {
        "question": "How do I find good leads?",
        "answer": (
            "Start with a specific search instead of a purchased list -- "
            "a keyword and a location narrows results to businesses that "
            "plausibly fit what you sell. Then review each business "
            "individually: is it reachable, does it match your target "
            "market, and is there a real, specific reason to contact it."
        ),
    },
    {
        "question": "What is the difference between a good lead and a qualified lead?",
        "answer": (
            "A good lead is a business worth a first outreach attempt; a "
            "qualified lead is one that has been confirmed, usually "
            "through a conversation, to have real need, budget, and "
            "timing. LeadMeLeads helps you find good leads worth "
            "contacting -- qualifying them still happens through your own "
            "outreach and discovery process."
        ),
    },
    {
        "question": "Are local leads better?",
        "answer": (
            "Local leads are not automatically better, but local context "
            "usually makes outreach easier. Businesses that share your "
            "market, region, or local search competition are simpler to "
            "research and reference specifically, which tends to make a "
            "first message land better than something generic."
        ),
    },
    {
        "question": "Is buying a large lead list worth it?",
        "answer": (
            "Usually not, unless the list is genuinely targeted and "
            "current. Most purchased lead lists mix outdated contact "
            "information with businesses that do not match your target "
            "market, so a large list often means more time spent "
            "filtering rather than more real opportunities."
        ),
    },
]

FIND_LOCAL_LEADS_FAQ = [
    {
        "question": "What is a local lead?",
        "answer": (
            "A local lead is a business in a defined geographic market that "
            "plausibly fits what you sell and is worth reviewing for outreach. "
            "It is not automatically a qualified buyer."
        ),
    },
    {
        "question": "How do I find local business leads?",
        "answer": (
            "Choose a specific service or business type and a real market, find "
            "businesses through search or a lead finder, then check each "
            "business for fit, reachable contact details, and useful context."
        ),
    },
    {
        "question": "What should I check before contacting a local business?",
        "answer": (
            "Check that the business serves the market you target, its website "
            "and contact details appear current, and you have a specific reason "
            "for reaching out. Verify important details yourself before sending."
        ),
    },
    {
        "question": "Does a low Google position make a business a qualified lead?",
        "answer": (
            "No. Search position can provide context for your research, but it "
            "does not prove need, budget, authority, timing, or willingness to "
            "buy. Qualification happens through direct conversation."
        ),
    },
]

LOCAL_LEAD_GENERATION_FAQ = [
    {
        "question": "What is local lead generation?",
        "answer": (
            "Local lead generation is the process of creating or identifying "
            "potential business opportunities within a defined geographic "
            "market. It can include inbound marketing, referrals, networking, "
            "directories, and outbound prospect research."
        ),
    },
    {
        "question": "What is the difference between inbound and outbound local lead generation?",
        "answer": (
            "Inbound methods encourage potential customers to contact you, while "
            "outbound methods involve finding relevant businesses and starting "
            "the conversation yourself. They solve different parts of growth."
        ),
    },
    {
        "question": "Are directories useful for local lead generation?",
        "answer": (
            "Directories can be useful for discovering businesses in a category "
            "or area, but entries may be incomplete or outdated. Treat them as "
            "a starting point and verify each business before outreach."
        ),
    },
    {
        "question": "Does LeadMeLeads generate inbound customer inquiries?",
        "answer": (
            "No. LeadMeLeads helps users find and review local businesses for "
            "outbound outreach. It does not run inbound campaigns or claim that "
            "the businesses it finds are ready to buy."
        ),
    },
]

LEAD_LIST_VS_FINDER_FAQ = [
    {
        "question": "What is the main difference between a lead list and a lead finder?",
        "answer": (
            "A lead list is a prepared dataset you receive at once, while a lead "
            "finder lets you search for prospects using current targeting choices "
            "and review the results before outreach."
        ),
    },
    {
        "question": "Are purchased lead lists always bad?",
        "answer": (
            "No. A reputable, recent, well-targeted list can make sense when you "
            "need broad coverage and have a process for verification, filtering, "
            "and compliant outreach."
        ),
    },
    {
        "question": "Does a lead finder guarantee accurate contact information?",
        "answer": (
            "No. Public business information can change, so contact data from any "
            "source should be checked before use. A lead finder can make review "
            "easier, but it cannot eliminate stale or incomplete data."
        ),
    },
    {
        "question": "Which option is better for local prospecting?",
        "answer": (
            "A lead finder is often better when geographic precision and "
            "business-by-business review matter. A purchased list may be more "
            "efficient when scale and standardized coverage matter more."
        ),
    },
]


def _jsonld_script(data: dict) -> str:
    return f'<script type="application/ld+json">{json.dumps(data, separators=(",", ":"))}</script>'


def render_faq_jsonld(faq_items: list) -> str:
    """FAQPage JSON-LD built directly from the same faq_items list the
    calling template renders as visible copy, so schema and visible
    content can't drift out of sync with each other."""
    return _jsonld_script({
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["question"],
                "acceptedAnswer": {
                    "@type": "Answer",
                    "text": item["answer"],
                },
            }
            for item in faq_items
        ],
    })


def render_homepage_jsonld() -> str:
    """Organization + WebSite JSON-LD for the homepage only. Verified
    facts only: name, canonical site URL, and the logo asset this app
    actually serves at /static/logo.png. Deliberately excludes
    SearchAction (no real public search-results URL to point it at),
    ratings, pricing, customer counts, founding dates, social profiles,
    or geographic-coverage claims -- none of those are verifiable here."""
    organization = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": SITE_NAME,
        "url": SITE_BASE_URL,
        "logo": f"{SITE_BASE_URL}/static/logo.png",
    }
    website = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": SITE_NAME,
        "url": SITE_BASE_URL,
    }
    return _jsonld_script(organization) + "\n" + _jsonld_script(website)


def render_webapplication_jsonld(name: str, description: str, canonical_path: str) -> str:
    """WebApplication JSON-LD for a single tool page (Lead Finder,
    Compare). Verified facts only -- name, description, and canonical
    URL taken from the page's own SeoPage entry, no ratings, pricing,
    or user counts, none of which are verifiable here."""
    return _jsonld_script({
        "@context": "https://schema.org",
        "@type": "WebApplication",
        "name": name,
        "description": description,
        "url": canonical_url(canonical_path),
        "applicationCategory": "BusinessApplication",
        "operatingSystem": "Web",
    })


# Verified first public publication of each guide: the production checkout's
# reflog time for the first `git pull --ff-only origin main` that contained
# the guide's public route (hand-built) or imported record. A guide missing
# from this map shows no visible date and gets no datePublished.
GUIDE_PUBLISHED_AT = {
    "/what-makes-a-good-lead": "2026-07-24T18:25:19+00:00",
    "/how-to-find-local-leads": "2026-07-25T15:52:37+00:00",
    "/local-lead-generation": "2026-07-25T15:52:37+00:00",
    "/lead-list-vs-lead-finder": "2026-07-25T15:52:37+00:00",
    "/how-to-verify-local-business-leads-before-outreach": "2026-08-03T20:04:49+00:00",
    "/how-to-find-website-seo-opportunities-in-a-lead-list": "2026-08-29T22:40:23+00:00",
    "/check-contactability-local-business-leads": "2026-09-03T21:06:30+00:00",
    "/compare-prospect-website-to-outranking-competitor": "2026-09-03T21:11:31+00:00",
    "/spot-inconsistent-business-details-lead-research": "2026-10-01T17:47:05+00:00",
    "/website-seo-gaps-personalized-outreach": "2026-10-01T17:47:05+00:00",
    "/organizing-lead-research-notes-faster-outreach": "2026-10-02T17:48:17+00:00",
    "/shortlist-best-prospects-50-lead-search": "2026-10-04T19:37:41+00:00",
    "/check-google-business-profile-before-outreach": "2026-10-05T20:50:52+00:00",
    "/website-clues-sales-call-questions": "2026-10-05T20:55:12+00:00",
    "/spot-weak-local-service-pages": "2026-10-14T19:18:46+00:00",
    "/identifying-website-maintenance-clues-during-prospecting": "2026-10-27T17:09:11+00:00",
    # Imported guides: Slayer's verified production deployment time (workflows.deployment_at,
    # the same deploy whose commit is recorded in Slayer's publication record).
    "/local-search-results-before-you-pitch": "2026-11-03T17:01:12+00:00",
    "/how-to-research-a-local-business-before-sales-outreach": "2026-11-10T17:01:23+00:00",
    "/how-to-tell-whether-local-business-still-open-before-contact": "2026-11-17T21:22:22+00:00",
    "/how-to-research-a-plumbing-companys-online-presence-before-outreach": "2026-11-24T17:03:43+00:00",
}


def guide_published_at(path: str) -> str | None:
    return GUIDE_PUBLISHED_AT.get(path)


def article_published(path: str) -> dict[str, str] | None:
    """Visible "Published" line data, derived from the same timestamp as
    the Article schema's datePublished so the two cannot disagree."""
    published_at = guide_published_at(path)
    if not published_at:
        return None
    published = datetime.fromisoformat(published_at)
    return {
        "iso": published.date().isoformat(),
        "display": f"{published:%B} {published.day}, {published.year}",
    }


def _author(default_name: str) -> dict:
    if AUTHOR_PERSON and AUTHOR_PERSON.get("name"):
        person = {"@type": "Person", "name": AUTHOR_PERSON["name"]}
        for key in ("url", "jobTitle", "sameAs", "image"):
            if AUTHOR_PERSON.get(key):
                person[key] = AUTHOR_PERSON[key]
        return person
    return {"@type": "Organization", "name": default_name}


def render_article_jsonld(
    page: SeoPage,
    *,
    author: str = SITE_AUTHOR,
    modified_at: str | None = None,
    published_at: str | None = None,
    image_url: str | None = None,
) -> str:
    """Minimal Article JSON-LD for a guide/resource page. Only fields
    directly backed by visible on-page content (headline, description,
    canonical URL, publisher). An imported local guide may have a record
    modification timestamp, but never receives datePublished until a real
    public-publication record exists."""
    data = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": page.title,
        "description": page.description,
        "mainEntityOfPage": canonical_url(page.canonical_path),
        "author": _author(author),
        "publisher": {
            "@type": "Organization",
            "name": SITE_NAME,
            "logo": {
                "@type": "ImageObject",
                "url": PUBLISHER_LOGO_URL,
            },
        },
    }
    # Hand-built guides carry their hero image on the SeoPage (also used for
    # og:image); use it so Article rich results have the required image.
    if not image_url and page.image_path:
        image_url = absolute_public_url(page.image_path)
    if image_url:
        data["image"] = image_url
    if modified_at:
        data["dateModified"] = modified_at
    # A local import is explicitly not a publication event. Callers must pass
    # a confirmed public timestamp to include this property.
    if published_at:
        data["datePublished"] = published_at
    return _jsonld_script(data)


def render_not_found_html() -> str:
    """Branded 404 page for unmatched routes. Deliberately static and
    self-contained -- no request data (path, query string, referrer) is
    echoed back into the page, so there is nothing here for a crafted
    URL to inject into the response."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Page Not Found | {SITE_NAME}</title>
<meta name="robots" content="noindex, nofollow">
<style>
body {{
    margin: 0;
    min-height: 100vh;
    display: grid;
    place-items: center;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
    background: #0f172a;
    color: #0f172a;
}}
.notfound-card {{
    width: min(480px, calc(100vw - 32px));
    background: white;
    border-radius: 20px;
    padding: 36px;
    box-shadow: 0 24px 70px rgba(0,0,0,.32);
    box-sizing: border-box;
    text-align: center;
}}
h1 {{ margin: 0 0 8px; font-size: 26px; }}
p {{ margin: 0 0 22px; color: #64748b; }}
.notfound-links {{ display: flex; flex-wrap: wrap; gap: 10px; justify-content: center; }}
.notfound-links a {{
    padding: 10px 16px;
    border-radius: 10px;
    background: #eff6ff;
    color: #1e3a8a;
    font-weight: 700;
    text-decoration: none;
}}
</style>
</head>
<body>
<main class="notfound-card">
<h1>Page Not Found</h1>
<p>The page you're looking for doesn't exist or may have moved.</p>
<div class="notfound-links">
<a href="/">Home</a>
<a href="/lead-bot">Lead Finder</a>
<a href="/compare">Compare</a>
<a href="/resources">Resources</a>
</div>
</main>
</body>
</html>
"""


def should_apply_noindex_header(path: str) -> bool:
    """True for any route that must never be indexed -- everything
    except the public allowlist, static assets, and the crawler-control
    files themselves. Deny-list-based exclusions rather than an
    allow-list of private routes, so a new private route added later is
    noindexed by default."""
    if path in public_indexable_paths():
        return False
    if path in CRAWLER_CONTROL_PATHS:
        return False
    if path.startswith(STATIC_ASSET_PREFIX):
        return False
    return True


def public_indexable_paths() -> tuple[str, ...]:
    """Static public pages plus validated locally imported guide records."""
    from app import imported_guides
    return (*PUBLIC_INDEXABLE_PATHS, *imported_guides.public_paths())


def public_permanent_redirect_path(path: str) -> str | None:
    """Only the single trailing-slash alias of a known public page."""
    if not path.endswith("/") or path == "/":
        return None
    target = path[:-1]
    return target if target in public_indexable_paths() else None


def render_robots_txt() -> str:
    lines = [
        "User-agent: *",
        "Disallow: /login",
        "Disallow: /logout",
        "Disallow: /signup",
        "Disallow: /create-account",
        "Disallow: /forgot-password",
        "Disallow: /reset-password",
        "Disallow: /settings",
        "Disallow: /save-settings",
        "Disallow: /history",
        "Disallow: /analyze",
        "Disallow: /export-pdf",
        "Disallow: /reports/",
        "Disallow: /admin",
        "Disallow: /lead-bot/",
        "Disallow: /api/",
        "",
        f"Sitemap: {SITE_BASE_URL}/sitemap.xml",
    ]
    return "\n".join(lines) + "\n"


def render_sitemap_xml() -> str:
    urls = "\n".join(
        f"<url><loc>{html.escape(canonical_url(path))}</loc></url>"
        for path in public_indexable_paths()
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}\n"
        "</urlset>\n"
    )
