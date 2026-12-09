"""
Regression tests for og:image / twitter:image on article pages.

Every article (the hand-built guides and every imported guide) must emit
og:image and twitter:image carrying the absolute public URL of the hero image
the page actually shows, and that URL must resolve to a real static file.
Non-article pages (home, compare, resources, ...) must not get one invented.
"""

import html
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("OPENAI_API_KEY", "test-placeholder-not-a-real-key")

from fastapi.testclient import TestClient

import app.main as appmain
import app.seo_meta as seo_meta
from app import imported_guides

OG_IMAGE_RE = re.compile(r'<meta property="og:image" content="([^"]+)">')
TW_IMAGE_RE = re.compile(r'<meta name="twitter:image" content="([^"]+)">')
HERO_IMG_RE = re.compile(r'<figure class="article-hero[^"]*">\s*<img src="([^"]+)"')

ARTICLE_PAGES = [
    seo_meta.GOOD_LEAD_PAGE,
    seo_meta.FIND_LOCAL_LEADS_PAGE,
    seo_meta.VERIFY_LOCAL_BUSINESS_LEADS_PAGE,
    seo_meta.LOCAL_LEAD_GENERATION_PAGE,
    seo_meta.LEAD_LIST_VS_FINDER_PAGE,
    seo_meta.FIND_WEBSITE_SEO_OPPORTUNITIES_IN_LEAD_LIST_PAGE,
    seo_meta.CHECK_CONTACTABILITY_LOCAL_BUSINESS_LEADS_PAGE,
    seo_meta.COMPARE_PROSPECT_WEBSITE_TO_OUTRANKING_COMPETITOR_PAGE,
]
NON_ARTICLE_PATHS = ["/", "/compare", "/resources", "/privacy-policy"]


class ArticleSocialImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(appmain.app)

    def assert_social_image_matches_hero(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        body = response.text
        og = OG_IMAGE_RE.findall(body)
        tw = TW_IMAGE_RE.findall(body)
        hero = HERO_IMG_RE.findall(body)
        self.assertEqual(len(og), 1, f"{path}: og:image count")
        self.assertEqual(len(tw), 1, f"{path}: twitter:image count")
        self.assertTrue(hero, f"{path}: no hero image found on page")
        og_url = html.unescape(og[0])
        self.assertEqual(og_url, html.unescape(tw[0]), path)
        self.assertEqual(og_url, seo_meta.SITE_BASE_URL + html.unescape(hero[0]), path)
        self.assertTrue(og_url.startswith("https://leadmeleads.com/static/"), og_url)
        asset = ROOT / "app" / og_url.removeprefix(seo_meta.SITE_BASE_URL + "/")
        self.assertTrue(asset.is_file(), f"{path}: {asset} missing")
        static_response = self.client.get(og_url.removeprefix(seo_meta.SITE_BASE_URL))
        self.assertEqual(static_response.status_code, 200, og_url)
        return og_url

    def test_hand_built_articles_use_their_hero(self):
        for page in ARTICLE_PAGES:
            with self.subTest(page=page.canonical_path):
                self.assert_social_image_matches_hero(page.canonical_path)

    def test_every_imported_guide_uses_its_hero(self):
        guides = imported_guides.load_imported_guides()
        self.assertTrue(guides)
        for slug, guide in guides.items():
            with self.subTest(slug=slug):
                url = self.assert_social_image_matches_hero(f"/{slug}")
                self.assertEqual(url, seo_meta.SITE_BASE_URL + guide["hero_image"]["url"])

    def test_non_article_pages_have_no_social_image(self):
        for path in NON_ARTICLE_PATHS:
            with self.subTest(path=path):
                body = self.client.get(path).text
                self.assertNotIn('property="og:image"', body)
                self.assertNotIn('name="twitter:image"', body)

    def test_absolute_public_url_rejects_non_site_paths(self):
        for bad in ["static/x.png", "//evil.example/x.png", "https://evil.example/x.png"]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    seo_meta.absolute_public_url(bad)


class ProductionSeoReconciliationTests(unittest.TestCase):
    def test_search_titles_preserve_social_titles_and_images(self):
        from dataclasses import replace
        for path, fields in seo_meta.APPROVED_HTML_METADATA.items():
            with self.subTest(path=path):
                edit = fields["title"]
                page = seo_meta.SeoPage(title=edit["before"], description="Native description",
                                        canonical_path=path, og_type="article",
                                        image_path="/static/hero.png")
                output = seo_meta.render_seo_meta_html(page)
                self.assertIn("<title>" + html.escape(edit["after"]) + "</title>", output)
                self.assertIn('property="og:title" content="' + html.escape(edit["before"]) + '"', output)
                self.assertIn('name="twitter:title" content="' + html.escape(edit["before"]) + '"', output)
                self.assertIn('property="og:image" content="https://leadmeleads.com/static/hero.png"', output)
                self.assertIn('name="twitter:image" content="https://leadmeleads.com/static/hero.png"', output)
                self.assertIn("<title>Later editorial title</title>",
                              seo_meta.render_seo_meta_html(replace(page, title="Later editorial title")))

    def test_public_redirect_preserves_query(self):
        client = TestClient(appmain.app)
        for path in ["/resources", "/check-contactability-local-business-leads"]:
            with self.subTest(path=path):
                response = client.get(path + "/?source=acceptance%20test", follow_redirects=False)
                self.assertEqual(response.status_code, 308)
                self.assertEqual(response.headers["location"], path + "?source=acceptance%20test")
        for path in ["/", "/unknown-path/", "/resources//"]:
            self.assertIsNone(seo_meta.public_permanent_redirect_path(path))

    def test_preserved_editorial_links_resolve(self):
        client = TestClient(appmain.app)
        expected = {
            "/check-google-business-profile-before-outreach": ["/how-to-tell-whether-local-business-still-open-before-contact", "/lead-bot"],
            "/how-to-research-a-local-business-before-sales-outreach": ["/how-to-research-a-plumbing-companys-online-presence-before-outreach", "/compare"],
            "/website-clues-sales-call-questions": ["/website-seo-gaps-personalized-outreach", "/compare"],
            "/how-to-find-local-leads": ["/how-to-verify-local-business-leads-before-outreach", "/local-search-results-before-you-pitch"],
            "/what-makes-a-good-lead": ["/how-to-find-website-seo-opportunities-in-a-lead-list"],
            "/how-to-find-website-seo-opportunities-in-a-lead-list": ["/identifying-website-maintenance-clues-during-prospecting", "/compare", "/spot-weak-local-service-pages"],
            "/how-to-verify-local-business-leads-before-outreach": ["/how-to-research-a-local-business-before-sales-outreach"],
        }
        for source, targets in expected.items():
            page = client.get(source)
            self.assertEqual(page.status_code, 200, source)
            for target in targets:
                with self.subTest(source=source, target=target):
                    self.assertIn('href="' + target + '"', page.text)
                    self.assertIn(target, seo_meta.public_indexable_paths())
                    response = client.get(target, follow_redirects=False)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotIn("noindex", response.headers.get("x-robots-tag", "").lower())


if __name__ == "__main__":
    unittest.main()
