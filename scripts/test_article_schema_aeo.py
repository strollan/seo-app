"""Article schema corrections (AEO): hero image on hand-built guides, verified dates on imported
guides, optional Person author. Offline; uses the app's own renderers."""
import json
import os
import re
import unittest
from unittest import mock

os.environ.setdefault("OPENAI_API_KEY", "test-only-placeholder")

from app import seo_meta  # noqa: E402


def schema_of(html):
    return json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S).group(1))


class ArticleSchemaAeoTests(unittest.TestCase):
    def test_hand_built_guides_get_their_hero_image(self):
        for page in (seo_meta.GOOD_LEAD_PAGE, seo_meta.LEAD_LIST_VS_FINDER_PAGE, seo_meta.CHECK_CONTACTABILITY_LOCAL_BUSINESS_LEADS_PAGE):
            data = schema_of(seo_meta.render_article_jsonld(page))
            self.assertEqual(data["image"], seo_meta.absolute_public_url(page.image_path))
            self.assertTrue(data["image"].startswith("https://"))

    def test_explicit_image_still_wins(self):
        data = schema_of(seo_meta.render_article_jsonld(seo_meta.GOOD_LEAD_PAGE, image_url="https://x.example/i.png"))
        self.assertEqual(data["image"], "https://x.example/i.png")

    def test_page_without_image_gets_no_image(self):
        self.assertNotIn("image", schema_of(seo_meta.render_article_jsonld(seo_meta.RESOURCES_PAGE)))

    def test_imported_guides_have_verified_publication_dates(self):
        for path in ("/local-search-results-before-you-pitch", "/how-to-research-a-local-business-before-sales-outreach",
                     "/how-to-tell-whether-local-business-still-open-before-contact",
                     "/how-to-research-a-plumbing-companys-online-presence-before-outreach"):
            self.assertRegex(seo_meta.guide_published_at(path), r"^2026-11-\d\dT\d\d:\d\d:\d\d\+00:00$")
            self.assertIsNotNone(seo_meta.article_published(path))

    def test_author_defaults_to_organization(self):
        self.assertEqual(schema_of(seo_meta.render_article_jsonld(seo_meta.GOOD_LEAD_PAGE))["author"],
                         {"@type": "Organization", "name": "LeadMeLeads"})

    def test_person_author_only_when_configured(self):
        person = {"name": "A Person", "url": "https://leadmeleads.com/about", "sameAs": ["https://www.linkedin.com/in/x"], "unknown": "dropped"}
        with mock.patch.object(seo_meta, "AUTHOR_PERSON", person):
            author = schema_of(seo_meta.render_article_jsonld(seo_meta.GOOD_LEAD_PAGE))["author"]
        self.assertEqual(author, {"@type": "Person", "name": "A Person", "url": "https://leadmeleads.com/about",
                                  "sameAs": ["https://www.linkedin.com/in/x"]})


if __name__ == "__main__":
    unittest.main()
