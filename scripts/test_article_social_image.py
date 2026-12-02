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


if __name__ == "__main__":
    unittest.main()
