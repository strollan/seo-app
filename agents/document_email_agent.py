"""Bounded, same-business-domain public PDF email evidence. No outreach."""
from pathlib import Path
import re
import sys
import subprocess
import time
from urllib.parse import urljoin, urlsplit, urldefrag
from bs4 import BeautifulSoup
from agents.crawl_agent import _pin_context
from agents.url_safety import validate_public_url
from agents.lead_contact_quality_agent import assess_contact_quality
import requests

MAX_DOCUMENTS = 2
MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 100000
PARSER = sys.executable
EMAIL = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+[.][A-Z]{2,}", re.I)
ROLES = {"hello", "info", "contact", "office", "sales", "inquiries", "enquiries", "orders", "catering", "events", "team", "support", "admin", "service", "reservations"}

def host(url):
    try:
        h = (urlsplit(url).hostname or "").lower().rstrip(".")
        return h[4:] if h.startswith("www.") else h
    except ValueError:
        return ""

def allowed(url, business_url):
    try:
        u = urlsplit(url)
        return bool(host(business_url) and host(url) == host(business_url) and
                    u.scheme == "https" and not u.username and not u.password and
                    u.port in (None, 443) and not u.query and u.path.lower().endswith(".pdf"))
    except ValueError:
        return False

def document_links(business_url, pages):
    found = {}
    for page_url, html in pages:
        if host(page_url) != host(business_url):
            continue
        for a in BeautifulSoup(html or "", "html.parser").find_all("a", href=True):
            url = urldefrag(urljoin(page_url, a["href"]))[0]
            if allowed(url, business_url):
                label = a.get_text(" ", strip=True).lower() + " " + urlsplit(url).path.lower()
                rank = 0 if any(x in label for x in ("catering", "contact", "menu", "brochure", "packet", "event")) else 1
                found[url] = min(rank, found.get(url, 1))
    return sorted(found, key=lambda u: (found[u], u))[:MAX_DOCUMENTS]

def fetch_pdf(url, business_url):
    if not allowed(url, business_url):
        return b""
    checked = validate_public_url(url)
    deadline = time.monotonic() + 8
    with _pin_context(checked, url):
        with requests.get(url, stream=True, allow_redirects=False, verify=True,
                          timeout=(2, 3), headers={"User-Agent": "LeadMeLeads contact research"}) as r:
            if r.status_code != 200 or "application/pdf" not in r.headers.get("Content-Type", "").lower():
                return b""
            if int(r.headers.get("Content-Length") or 0) > MAX_BYTES:
                return b""
            body = bytearray()
            for chunk in r.iter_content(16384):
                if time.monotonic() > deadline or len(body) + len(chunk) > MAX_BYTES:
                    return b""
                body.extend(chunk)
            return bytes(body) if body.startswith(b"%PDF-") else b""

# Parser subprocess: no external requests, bounded CPU, address space and pages.
_WORKER = """import sys,io,resource
resource.setrlimit(resource.RLIMIT_CPU,(3,3))
resource.setrlimit(resource.RLIMIT_AS,(384*1024*1024,384*1024*1024))
from pypdf import PdfReader
r=PdfReader(io.BytesIO(sys.stdin.buffer.read(2097153)),strict=False)
if r.is_encrypted: sys.exit(2)
left=100000
for i in range(min(len(r.pages),8)):
 t=(r.pages[i].extract_text() or "")[:left]
 print(t)
 left-=len(t)
 if left<=0:break
"""
def parse_pdf(data):
    if not data.startswith(b"%PDF-") or len(data) > MAX_BYTES:
        return ""
    proc = subprocess.run([PARSER, "-I", "-c", _WORKER], input=data,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5,
                          env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"})
    return proc.stdout.decode("utf-8", "replace")[:MAX_TEXT] if proc.returncode == 0 else ""

def discover_document_emails(business_url, pages, fetch=fetch_pdf, parse=parse_pdf):
    records = []
    for source in document_links(business_url, pages):
        try:
            text = parse(fetch(source, business_url))
            for email in sorted(set(x.lower() for x in EMAIL.findall(text or ""))):
                if email.split("@",1)[0] not in ROLES:
                    continue
                quality = assess_contact_quality(emails=[email], website=business_url, phone="", contact_page_url="")
                if email not in quality["trusted_emails"]:
                    continue
                records.append({"email":email, "source_url":source, "status":"published_document_unverified",
                                "delivery_verified":False})
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, requests.RequestException):
            continue
        except Exception:
            # Document research must not fail the original homepage/contact lookup.
            continue
    return records[:12]
