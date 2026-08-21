import unittest
from unittest import mock

import requests

import sheets
from app import (
    extract_company_name,
    extract_emails,
    extract_services,
    find_contact_links,
    parse_html,
    extract_socials,
    extract_phones,
    extract_location,
    dedupe_phones,
    rank_phones,
)



class ScraperHeuristicTests(unittest.TestCase):
    def make_page(self, html: str, url: str = "https://example.com"):
        return parse_html(html, url)

    def test_extracts_company_name_from_title(self):
        page = self.make_page("<title>Acme Consulting - Home</title>")
        self.assertEqual(extract_company_name(page), "Acme Consulting")

    def test_extracts_visible_and_mailto_emails(self):
        page = self.make_page(
            """
            <p>Email hello@example.com today.</p>
            <a href="mailto:sales@example.com">Sales</a>
            <script>hidden@example.com</script>
            """
        )
        self.assertEqual(
            extract_emails(page),
            ["hello@example.com", "sales@example.com"],
        )

    def test_finds_same_site_contact_links(self):
        page = self.make_page(
            """
            <a href="/contact">Contact us</a>
            <a href="https://external.test/contact">External contact</a>
            """
        )
        self.assertEqual(find_contact_links(page), ["https://example.com/contact"])

    def test_extracts_services_from_nav_and_section(self):
        page = self.make_page(
            """
            <header>
              <nav>
                <a href="/services/cloud-migration">Cloud Migration</a>
              </nav>
            </header>
            <section>
              <h2>Services</h2>
              <h3>Data Analytics</h3>
              <li>Managed Security</li>
              <li>Services</li>
              <li>© Acme Consulting</li>
              <a href="/contact">Contact</a>
            </section>
            """
        )
        self.assertEqual(
            extract_services(page),
            ["Security", "Analytics", "Cloud Migration"],
        )

    def test_extracts_service_like_headings_without_services_section(self):
        page = self.make_page(
            """
            <main>
              <h1>Growth Marketing Agency For Startups</h1>
              <h3>Strategy</h3>
              <h3>Paid Media Management</h3>
              <h3>Analytics</h3>
              <h3>Reporting</h3>
              <h3>SEO & AI SEO</h3>
              <h3>Creative</h3>
            </main>
            """
        )
        self.assertEqual(
            extract_services(page),
            [
                "PPC",
                "SEO",
                "Analytics",
                "Creative",
                "Strategy",
            ],
        )

    def test_categorizes_website_hosting_and_drops_case_study_noise(self):
        page = self.make_page(
            """
            <section>
              <h2>Services</h2>
              <h3>Websites</h3>
              <h3>Analytics</h3>
              <h3>Compliance</h3>
              <h3>Hosting Solutions</h3>
              <h3>Rodeo Austin</h3>
              <p>Page load time 35% faster on average with a 5.76% bounce rate improvement.</p>
              <h3>Web Maintenance</h3>
              <h3>Site Health/Performance Optimization</h3>
              <h3>Performance Hosting & Security</h3>
            </section>
            """
        )
        self.assertEqual(
            extract_services(page),
            ["Websites", "Hosting", "Maintenance", "Security", "Compliance", "Analytics"],
        )

    def test_categorizes_design_agency_services(self):
        page = self.make_page(
            """
            <section>
              <h2>Services</h2>
              <h3>Website Design</h3>
              <h3>SEO</h3>
              <h3>Web Development</h3>
              <h3>Mobile Design</h3>
              <h3>Brand Awareness</h3>
              <h3>Social</h3>
              <h3>Graphic Design</h3>
              <h3>Digital Marketing</h3>
              <h3>Web Maintenance</h3>
              <h3>Art Direction</h3>
              <h3>Logo Design</h3>
              <h3>Typography & Color</h3>
              <h3>Brand Guidelines</h3>
              <h3>Signage</h3>
              <h3>Packaging</h3>
            </section>
            """
        )
        self.assertEqual(
            extract_services(page),
            [
                "SEO",
                "Social Media",
                "Websites",
                "Digital Marketing",
                "Maintenance",
                "Mobile Design",
                "Branding",
                "Graphic Design",
                "Creative",
            ],
        )

    def test_extracts_social_links(self):
        page = self.make_page(
            """
            <a href="https://www.linkedin.com/company/some-corp/">LinkedIn</a>
            <a href="http://facebook.com/somecorp">Facebook</a>
            <a href="https://twitter.com/some_corp">Twitter</a>
            <a href="https://youtube.com/c/somecorp">YouTube</a>
            <a href="https://instagram.com/some.corp">Instagram</a>
            <a href="https://tiktok.com/@somecorp">TikTok</a>
            <a href="/about">About</a>
            """
        )
        socials = extract_socials(page)
        self.assertEqual(socials.get("linkedin"), "https://www.linkedin.com/company/some-corp")
        self.assertEqual(socials.get("facebook"), "http://facebook.com/somecorp")
        self.assertEqual(socials.get("twitter"), "https://twitter.com/some_corp")
        self.assertEqual(socials.get("youtube"), "https://youtube.com/c/somecorp")
        self.assertEqual(socials.get("instagram"), "https://instagram.com/some.corp")
        self.assertEqual(socials.get("tiktok"), "https://tiktok.com/@somecorp")

    def test_extracts_phone_numbers(self):
        page = self.make_page(
            """
            <p>Call us at +1 (555) 123-4567 or fax at +1-555-987-6543.</p>
            <a href="tel:+15551112222">Click to Call</a>
            """
        )
        self.assertEqual(
            extract_phones(page),
            ["+1 (555) 123-4567", "+1-555-987-6543", "+15551112222"],
        )

    def test_extracts_telephone_from_json_ld(self):
        page = self.make_page(
            """
            <script type="application/ld+json">
            {"@context": "https://schema.org", "@type": "LocalBusiness",
             "telephone": "+1 (415) 555-0100"}
            </script>
            """
        )
        self.assertEqual(extract_phones(page), ["+1 (415) 555-0100"])

    def test_ranks_structured_data_between_tel_and_visible_text(self):
        entries = [
            ("0403 454 199", False, False, False),      # visible text
            ("+61 2 9351 1111", False, False, True),    # JSON-LD / structured
            ("+61 1300 799 751", True, False, False),   # tel: link
        ]
        self.assertEqual(
            rank_phones(entries, limit=3, country="au"),
            ["1300 799 751", "+61 2 9351 1111", "+61 403 454 199"],
        )

    def test_extracts_valid_au_phone_numbers(self):
        page = self.make_page(
            """
            <p>Call 0403 454 199 or 1300 799 751.</p>
            <a href="tel:+61403454199">Call now</a>
            """
        )
        phones = extract_phones(page, country="au")
        self.assertIn("0403 454 199", phones)
        self.assertIn("1300 799 751", phones)
        self.assertIn("+61403454199", phones)

    def test_rejects_year_sequences_as_phones(self):
        page = self.make_page("Established 2006 2007 2008 2009 2010 2011 in business.")
        self.assertEqual(extract_phones(page), [])
        self.assertEqual(extract_phones(self.make_page("Covering 2022 2023 2024 seasons.")), [])

    def test_rejects_invalid_au_number_shapes_under_au_hint(self):
        self.assertEqual(
            extract_phones(self.make_page("Call 73 630 143 190."), country="au"),
            [],
        )

    def test_extracts_only_valid_au_phones_from_mixed_page(self):
        page = self.make_page(
            """
            <p>Established 2006 2007 2008 2009 2010 2011 in business.</p>
            <p>Call 0403 454 199 or 73 630 143 190.</p>
            <p>Ring 1300799751 for service.</p>
            """
        )
        self.assertEqual(
            extract_phones(page, country="au"),
            ["0403 454 199", "1300799751"],
        )

    def test_rejects_abn_keeps_real_phone(self):
        # Exact regression: "ABN 73 630 143 190" is an identifier, not a phone,
        # but the real number on the same page must still be extracted.  The
        # fix is contextual, so it must hold with no country hint, with "au",
        # and with the real Google Maps batch hint ("Sydney, New South Wales").
        page = self.make_page(
            """
            <p>ABN 73 630 143 190</p>
            <p>Phone: +61 403 454 199</p>
            """
        )
        for country in (None, "au", "Sydney, New South Wales"):
            with self.subTest(country=country):
                self.assertEqual(
                    extract_phones(page, country=country),
                    ["+61 403 454 199"],
                )

    def test_rejects_business_identifier_labeled_numbers(self):
        # Every one of these numbers is formatted like a phone and would pass
        # plausibility on its own; the preceding label must keep it out.
        cases = [
            "ABN 73 630 143 190",
            "ACN 601 234 567",
            "ABN/ACN 73 630 143 190",
            "Australian Business Number 73 630 143 190",
            "Australian Company Number 601 234 567",
            "Company Number 123 456 789",
            "Registration Number 555 123 456",
            "Business Number 555 123 456",
            "VAT 123 456 789",
            "VAT Number 123 456 789",
            "Tax ID 73-6301431",
            "Tax Number 12-345-678",
            "EIN 12-3456789",
            "GST 123 456 789",
            "CRN 123 456 789",
            "DUNS 123 456 789",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    extract_phones(self.make_page(f"<p>{text}</p>")),
                    [],
                )

    def test_identifier_label_elsewhere_does_not_reject_phone(self):
        # The ABN at the top of the page is rejected by its own label, but a
        # real phone elsewhere on the page must not be affected by that label.
        page = self.make_page(
            """
            <h2>ABN 12 345 678 901</h2>
            <p>Our ABN is listed above.</p>
            <div id="contact">Call us on +1 (555) 123-4567.</div>
            """
        )
        self.assertEqual(extract_phones(page), ["+1 (555) 123-4567"])

    def test_identifier_label_not_adjacent_keeps_number(self):
        # The adjacency rule is conservative: when the label and the digits are
        # separated by other words, the number is not classified as an
        # identifier and is left to the normal plausibility checks.
        self.assertEqual(
            extract_phones(
                self.make_page("<p>Our ABN is listed below 73 630 143 190.</p>")
            ),
            ["73 630 143 190"],
        )

    def test_formats_au_geographic_and_mobile_as_international(self):
        self.assertEqual(
            rank_phones([("0403 454 199", False, False)], limit=1, country="au"),
            ["+61 403 454 199"],
        )
        self.assertEqual(
            rank_phones([("02 9351 1111", False, False)], limit=1, country="au"),
            ["+61 2 9351 1111"],
        )
        self.assertEqual(
            rank_phones([("+61 403 454 199", False, False)], limit=1, country="au"),
            ["+61 403 454 199"],
        )

    def test_keeps_au_service_numbers_domestic(self):
        self.assertEqual(
            rank_phones([("1300 799 751", False, False)], limit=1, country="au"),
            ["1300 799 751"],
        )
        self.assertEqual(
            rank_phones([("1800 123 456", False, False)], limit=1, country="au"),
            ["1800 123 456"],
        )
        self.assertEqual(
            rank_phones([("1300799751", False, False)], limit=1, country="au"),
            ["1300 799 751"],
        )

    def test_dedupes_au_numbers_across_country_code_forms(self):
        self.assertEqual(
            dedupe_phones(["0403 454 199", "+61 403 454 199"], country="au"),
            ["+61 403 454 199"],
        )

    def test_dedupes_au_equivalent_forms_without_hint(self):
        # Every AU spelling of the same mobile collapses to one number even
        # with no country hint: the "+61" prefix and the bare "04" shape mark
        # the number as Australian on their own.
        entries = [
            ("0403 454 199", False, False),
            ("+61 403 454 199", False, False),
            ("+61403454199", False, False),
            ("+61 (0)403 454 199", False, False),
        ]
        # limit=2 returns a single entry, proving the four forms dedupe to
        # one underlying number, exported in the normalized "+61" form.
        self.assertEqual(
            rank_phones(entries, limit=2),
            ["+61 403 454 199"],
        )

    def test_formats_bare_au_service_number_without_hint(self):
        # A bare 1300 number (no "+61", no "au" hint) still gets the domestic
        # service formatting applied.
        self.assertEqual(
            rank_phones([("1300799751", False, False)], limit=1),
            ["1300 799 751"],
        )

    def test_rejects_fake_au_number_without_hint(self):
        # "+61-123-456-789" has no 10-digit Australian national form, so it is
        # rejected even when the country hint is absent.
        self.assertEqual(
            extract_phones(self.make_page("Call +61-123-456-789.")),
            [],
        )

    def test_au_normalization_under_real_batch_location_hint(self):
        # The Google Maps batch passes the search location (e.g. "Sydney, New
        # South Wales") as the country argument, not the literal "au".  The AU
        # rules must still fire off the "+61" prefix and the bare 04/13/180
        # national shapes, or this whole fix silently stops working in batch.
        location = "Sydney, New South Wales"
        entries = [
            ("0403 454 199", False, False),
            ("+61 403 454 199", False, False),
            ("+61403454199", False, False),
            ("+61 (0)403 454 199", False, False),
        ]
        self.assertEqual(
            rank_phones(entries, limit=1, country=location),
            ["+61 403 454 199"],
        )
        self.assertEqual(
            rank_phones([("1300799751", False, False)], limit=1, country=location),
            ["1300 799 751"],
        )
        self.assertEqual(
            extract_phones(self.make_page("Call +61-123-456-789."), country=location),
            [],
        )

    def test_preserves_au_extension_through_formatting(self):
        self.assertEqual(
            rank_phones([("+61 403 454 199 ext. 205", True, False)], limit=1, country="au"),
            ["+61 403 454 199 ext. 205"],
        )

    def test_dedupes_phone_numbers_by_normalized_value(self):
        # Same number in several formats collapses to one, most-readable copy.
        self.assertEqual(
            dedupe_phones([
                "3107498797",
                "(310) 749-8797",
                "+13107498797",
                "+1 310-749-8797",
            ]),
            ["+1 310-749-8797"],
        )
        # A genuinely different number is preserved.
        self.assertEqual(
            dedupe_phones([
                "+1 (415) 555-0100",
                "415-555-0100",
            ]),
            ["+1 (415) 555-0100"],
        )

    def test_dedupes_phone_numbers_with_extensions(self):
        # A bare trailing digit-run is ambiguous noise (a suite or stray
        # number), so it collapses to the main line.
        self.assertEqual(
            dedupe_phones(["323-346-9393", "323-346-9393 3000"]),
            ["323-346-9393"],
        )
        # An explicitly-marked extension is a different dialable destination,
        # so the main line and the extension copy both survive.
        self.assertEqual(
            dedupe_phones(["(310) 749-8797", "(310) 749-8797 x1234"]),
            ["(310) 749-8797", "(310) 749-8797 x1234"],
        )
        self.assertEqual(
            dedupe_phones(["+1 415-555-0100", "+1 415-555-0100 ext. 42"]),
            ["+1 415-555-0100", "+1 415-555-0100 ext. 42"],
        )
        # A genuinely different number is preserved; its bare noise is dropped.
        self.assertEqual(
            dedupe_phones(["323-346-9393", "323-346-9300 5000"]),
            ["323-346-9393", "323-346-9300"],
        )
        # International numbers are never corrupted by extension stripping.
        self.assertEqual(
            dedupe_phones(["+44 20 7946 0958", "+442079460958"]),
            ["+44 20 7946 0958"],
        )

    def test_keeps_most_readable_phone_format(self):
        # Several formats of the same number collapse to the most readable one.
        self.assertEqual(
            dedupe_phones(["+12133825888", "(213) 382-5888", "2133825888"]),
            ["(213) 382-5888"],
        )
        # The country code is kept when it is the readable version.
        self.assertEqual(
            dedupe_phones(["+1 (415) 555-0100", "4155550100"]),
            ["+1 (415) 555-0100"],
        )

    def test_preserves_extension_as_distinct_destination(self):
        # "+1 213-382-5888" and "+1 213-382-5888 ext 205" are different
        # destinations and both must be exported.
        self.assertEqual(
            dedupe_phones(["+1 213-382-5888", "+1 213-382-5888 ext 205"]),
            ["+1 213-382-5888", "+1 213-382-5888 ext 205"],
        )
        # The same extension in a different marker is one destination.
        self.assertEqual(
            dedupe_phones(["+1 213-382-5888 ext 205", "+1 213-382-5888 x205"]),
            ["+1 213-382-5888 ext 205"],
        )

    def test_filters_zip_suite_and_id_noise(self):
        # ZIP codes, suite numbers, page IDs, and ZIP+phone pairs must never
        # be exported as phone numbers.
        page = self.make_page(
            """
            <p>Los Angeles, CA 90048</p>
            <p>Suite 3000</p>
            <p>Item id 12345678</p>
            <p>Los Angeles, CA 90027 323-741-8080</p>
            <p>Call (310) 749-8797</p>
            """
        )
        self.assertEqual(extract_phones(page), ["(310) 749-8797"])

    def test_filters_junk_number_shapes(self):
        # "3000 600 375" and "+00 123 456 789" look phone-like but are not
        # dialable numbers (a 4-digit first run and a "00" country code are
        # structurally impossible), so they must never be exported.
        page = self.make_page(
            """
            <p>Reach us at 3000 600 375 or +00 123 456 789.</p>
            <p>Or call the office at (310) 749-8797.</p>
            """
        )
        self.assertEqual(extract_phones(page), ["(310) 749-8797"])

    def test_ranks_phone_numbers_by_source_and_format(self):
        # tel: links beat Contact-page numbers beat homepage-only numbers;
        # malformed captures sink to the bottom. Each entry is a distinct
        # dialable number so ranking, not dedup, decides the winner.
        entries = [
            ("2133825888", False, False),        # bare homepage number
            ("(310) 749-8797", False, True),     # formatted on a Contact page
            ("+1 (415) 555-0100", True, False),  # tel: link on the homepage
            ("310) 555-0199", False, False),     # malformed capture
        ]
        self.assertEqual(
            rank_phones(entries, limit=2),
            ["+1 (415) 555-0100", "+1 (310) 749-8797"],
        )

    def test_ranks_tel_destination_even_when_readable_copy_wins_display(self):
        # The same destination is a bare tel: link AND a readable body-text
        # copy. Dedup displays the readable copy, but the destination keeps its
        # tel: signal, so it still outranks a Contact-page number.
        entries = [
            ("(310) 749-8797", False, True),     # formatted on a Contact page
            ("+18665007070", True, False),       # bare tel: link, same destination
            ("(866) 500-7070", False, False),    # readable copy of that destination
            ("323-346-9393", False, False),      # separate, homepage-only number
        ]
        self.assertEqual(
            rank_phones(entries, limit=2),
            ["+1 (866) 500-7070", "+1 (310) 749-8797"],
        )

    def test_formats_us_numbers_consistently(self):
        # Every common US spelling of the same number normalizes to
        # "+1 (AAA) BBB-CCCC".
        for spelling in ["2133825888", "(213)3825888", "213.382.5888", "+12133825888"]:
            self.assertEqual(
                rank_phones([(spelling, False, False)], limit=1),
                ["+1 (213) 382-5888"],
            )

    def test_normalizes_mixed_us_formats(self):
        # The mixed formats seen in real sheets all become "+1 (AAA) BBB-CCCC".
        self.assertEqual(
            sorted(rank_phones([
                ("(213) 383-3377", False, False),
                ("213.507.1853", False, False),
                ("+1-213-382-5888", False, False),
                ("+1 310 770 8730", False, False),
            ], limit=4)),
            sorted([
                "+1 (213) 383-3377",
                "+1 (213) 382-5888",
                "+1 (213) 507-1853",
                "+1 (310) 770-8730",
            ]),
        )

    def test_preserves_extension_through_formatting(self):
        # Formatting normalizes the main number but keeps the extension verbatim.
        self.assertEqual(
            rank_phones([("+1 213-382-5888 ext. 205", True, False)], limit=1),
            ["+1 (213) 382-5888 ext. 205"],
        )

    def test_preserves_international_country_codes(self):
        # Non-US country codes are kept exactly as written; only US numbers
        # get normalized.
        self.assertEqual(
            sorted(rank_phones([
                ("+44 20 7946 0958", False, False),   # UK
                ("+63 2 123 4567", False, False),     # Philippines
                ("+61 3 9999 9999", False, False),    # Australia
            ], limit=3)),
            sorted([
                "+44 20 7946 0958",
                "+63 2 123 4567",
                "+61 3 9999 9999",
            ]),
        )

    def test_limits_exported_phone_count(self):
        # At most two highest-quality numbers are exported per business.
        entries = [
            ("(213) 382-5888", False, False),
            ("(310) 749-8797", False, False),
            ("(415) 555-0100", False, False),
        ]
        self.assertEqual(len(rank_phones(entries, limit=2)), 2)

    def test_extracts_location_heuristics(self):
        page = self.make_page(
            """
            <div>
              <p>Our headquarters is located at 123 Main Street, Suite 400, Austin, TX 78701.</p>
            </div>
            """
        )
        self.assertEqual(
            extract_location(page),
            "Our headquarters is located at 123 Main Street, Suite 400, Austin, TX 78701.",
        )


    def test_deobfuscates_emails(self):
        page = self.make_page(
            """
            <p>Email us at: info [at] example [dot] com</p>
            <p>Or support(at)example.com</p>
            <p>Or sales at example dot com</p>
            """
        )
        self.assertEqual(
            extract_emails(page),
            ["info@example.com", "sales@example.com", "support@example.com"],
        )


class RejectedSheetTests(unittest.TestCase):
    """Tests for the Rejected-sheet write path (mocked gspread, no network)."""

    def setUp(self):
        # Reset module-level caches so tests stay independent of run order.
        sheets._client_cache.clear()
        sheets._spreadsheet_cache.clear()
        sheets._worksheet_cache.clear()
        sheets._rejected_verified_headers.clear()

    def _make_worksheet(self, col_count: int = 9, existing: list[list[str]] | None = None):
        ws = mock.MagicMock()
        ws.col_count = col_count
        ws.get_all_values.return_value = existing if existing is not None else [[""] * col_count]
        return ws

    def test_ensure_rejected_headers_expands_grid_when_schema_is_wider(self):
        # A pre-existing tab with a 9-column grid must be widened before the
        # 10-header schema is written (previously raised the 400 grid error).
        ws = self._make_worksheet(col_count=9, existing=[["H%d" % i for i in range(9)]])
        headers = ["C%d" % i for i in range(10)]
        with mock.patch.object(sheets, "_get_worksheet", return_value=ws):
            sheets._ensure_rejected_headers(mock.MagicMock(), "creds", "spr", headers)
        ws.add_cols.assert_called_once_with(1)
        # The 10th header now reaches column J instead of overflowing the grid.
        ws.update_cell.assert_any_call(1, 10, "C9")
        # No rows are appended or cleared: existing data is left untouched.
        ws.append_row.assert_not_called()
        ws.clear.assert_not_called()

    def test_ensure_rejected_headers_does_not_expand_when_schema_fits(self):
        ws = self._make_worksheet(col_count=9, existing=[["H"] * 9])
        with mock.patch.object(sheets, "_get_worksheet", return_value=ws):
            sheets._ensure_rejected_headers(mock.MagicMock(), "creds2", "spr2", ["A", "B", "C"])
        ws.add_cols.assert_not_called()

    def test_append_rejected_rows_sends_all_rows_in_one_request(self):
        ws = mock.MagicMock()
        rows = [
            ["Acme", "https://acme.com", "no email"],
            ["Beta", "https://beta.com", "no phone"],
        ]
        headers = ["Business Name", "Website", "Reject Reason"]
        with (
            mock.patch.object(sheets, "_get_gspread_client", return_value=mock.MagicMock()),
            mock.patch.object(sheets, "_get_spreadsheet", return_value=mock.MagicMock()),
            mock.patch.object(sheets, "_ensure_rejected_headers", return_value=ws) as ensure,
        ):
            sheets.append_rejected_rows("creds3", "spr3", headers, rows)
        ensure.assert_called_once_with(mock.ANY, "creds3", "spr3", headers)
        ws.append_rows.assert_called_once_with(rows)

    def test_append_rejected_rows_expands_grid_then_batches(self):
        # Exercises the real _ensure_rejected_headers: the grid widens, then all
        # rows go out in a single append_rows() request.
        ws = self._make_worksheet(col_count=9, existing=[["H"] * 9])
        with (
            mock.patch.object(sheets, "_get_gspread_client", return_value=mock.MagicMock()),
            mock.patch.object(sheets, "_get_spreadsheet", return_value=mock.MagicMock()),
            mock.patch.object(sheets, "_get_worksheet", return_value=ws),
        ):
            sheets.append_rejected_rows("creds4", "spr4", ["A"] * 10, [["x"] * 10])
        ws.add_cols.assert_called_once_with(1)
        ws.append_rows.assert_called_once_with([["x"] * 10])

    def test_append_rejected_rows_noop_on_empty_rows(self):
        ws = mock.MagicMock()
        with (
            mock.patch.object(sheets, "_get_gspread_client", return_value=mock.MagicMock()),
            mock.patch.object(sheets, "_get_spreadsheet", return_value=mock.MagicMock()),
            mock.patch.object(sheets, "_ensure_rejected_headers", return_value=ws),
        ):
            sheets.append_rejected_rows("creds5", "spr5", ["A"], [])
        ws.append_rows.assert_not_called()

    def test_get_gspread_client_sets_explicit_timeout(self):
        # The Rejected-sheet client must wait at most 30s per request so a hung
        # API call cannot block the batch flush indefinitely.
        client = mock.MagicMock()
        with (
            mock.patch.object(sheets, "resolve_credentials_path", return_value="creds.json"),
            mock.patch.object(sheets, "Credentials"),
            mock.patch.object(sheets, "gspread") as gspread_mock,
        ):
            gspread_mock.authorize.return_value = client
            returned = sheets._get_gspread_client("anything")
        client.http_client.set_timeout.assert_called_once_with(sheets.GSPREAD_TIMEOUT)
        self.assertIs(returned, client)

    def test_is_timeout_error_detects_requests_read_timeout(self):
        # The exact failure seen in production: Read timed out. (read timeout=30).
        exc = requests.exceptions.ReadTimeout("Read timed out. (read timeout=30)")
        self.assertTrue(sheets.is_timeout_error(exc))

    def test_is_timeout_error_walks_cause_chain(self):
        # A generic exception chained from a timeout must still be detected.
        try:
            try:
                raise requests.exceptions.ReadTimeout("Read timed out.")
            except requests.exceptions.ReadTimeout as cause:
                raise ValueError("wrapped") from cause
        except ValueError as exc:
            self.assertTrue(sheets.is_timeout_error(exc))

    def test_is_timeout_error_ignores_other_errors(self):
        self.assertFalse(sheets.is_timeout_error(ValueError("boom")))
        self.assertFalse(sheets.is_timeout_error(RuntimeError("boom")))


if __name__ == "__main__":
    unittest.main()
