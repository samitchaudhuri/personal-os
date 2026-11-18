"""Hermetic tests for ULC Gmail Pull → Filter → Store.

Run: ./.venv/bin/python -m unittest discover -s tests -v   (from inbound-feeds/)

These do not call Google or the live vault. Window math, Intake Rules ingress,
batch frontmatter, and gmail_id dedupe are the spec.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import intake  # noqa: E402
import oauth_loop as loop  # noqa: E402

HERE = Path(__file__).resolve().parent
FIXTURE_VAULT = HERE / "fixtures" / "vault"
GMAIL_PLAIN = HERE / "fixtures" / "gmail" / "plain_message.json"
OWNER = "samit.chaudhuri@ultimatelongevitycenters.com"
PERSONAL_OWNER = "samit.chaudhuri@gmail.com"
# Production reads these from the shell; the tests pin them so they stay hermetic.
os.environ[intake.MAILBOX_OWNER_ENV_VARS[intake.SOURCE_ULC_GMAIL]] = OWNER
os.environ[intake.MAILBOX_OWNER_ENV_VARS[intake.SOURCE_PERSONAL_GMAIL]] = PERSONAL_OWNER


def _msg(**kwargs) -> intake.ParsedMessage:
    defaults = dict(
        gmail_id="msg-1",
        thread_id="thread-1",
        from_header=f"Someone <someone@example.com>",
        to_header=f"Samit Chaudhuri <{OWNER}>",
        cc_header="",
        date_header="Tue, 11 Aug 2026 09:00:00 -0700",
        subject="Hello",
        body="Hello",
        headers={},
        attachment_names=[],
        thread_excerpt="",
    )
    defaults.update(kwargs)
    return intake.ParsedMessage(**defaults)


class TestWindow(unittest.TestCase):
    def test_recent_ledger_wins(self):
        self.assertEqual(
            intake.after_date(date(2026, 8, 7), date(2026, 8, 13)),
            date(2026, 8, 7),
        )

    def test_stale_ledger_uses_seven_days(self):
        self.assertEqual(
            intake.after_date(date(2026, 5, 1), date(2026, 8, 13)),
            date(2026, 8, 6),
        )

    def test_missing_ledger_uses_seven_days(self):
        self.assertEqual(
            intake.after_date(None, date(2026, 8, 13)),
            date(2026, 8, 6),
        )

    def test_gmail_query_shape(self):
        self.assertEqual(
            intake.gmail_after_query(date(2026, 8, 7)),
            "after:2026/08/07 -category:promotions",
        )

    def test_gmail_query_with_before(self):
        self.assertEqual(
            intake.gmail_after_query(date(2026, 8, 7), date(2026, 8, 8)),
            "after:2026/08/07 before:2026/08/08 -category:promotions",
        )

    def test_date_chunks_default_one_day_each(self):
        self.assertEqual(
            intake.date_chunks(date(2026, 8, 7), date(2026, 8, 9)),
            [
                (date(2026, 8, 7), date(2026, 8, 8)),
                (date(2026, 8, 8), date(2026, 8, 9)),
                (date(2026, 8, 9), date(2026, 8, 10)),
            ],
        )

    def test_date_chunks_same_day(self):
        self.assertEqual(
            intake.date_chunks(date(2026, 8, 7), date(2026, 8, 7)),
            [(date(2026, 8, 7), date(2026, 8, 8))],
        )

    def test_date_chunks_wider_window(self):
        self.assertEqual(
            intake.date_chunks(date(2026, 8, 1), date(2026, 8, 6), window_days=3),
            [
                (date(2026, 8, 1), date(2026, 8, 4)),
                (date(2026, 8, 4), date(2026, 8, 7)),
            ],
        )

    def test_date_chunks_rejects_non_positive_window(self):
        with self.assertRaises(ValueError):
            intake.date_chunks(date(2026, 8, 7), date(2026, 8, 9), window_days=0)


class TestLedger(unittest.TestCase):
    def test_fixture_ledger_date(self):
        text = (FIXTURE_VAULT / "Management/Intake/Intake Ledger.md").read_text()
        self.assertEqual(intake.parse_ledger_date(text), date(2026, 8, 7))

    def test_missing_file(self):
        self.assertIsNone(intake.load_ledger_date(Path("/no/such/Intake Ledger.md")))

    def test_unparsable(self):
        self.assertIsNone(intake.parse_ledger_date("---\nlast_processed_batch_date: nope\n---\n"))


class TestContacts(unittest.TestCase):
    def setUp(self):
        self.contacts = intake.load_contacts(FIXTURE_VAULT)
        self.by_name = {c.name: c for c in self.contacts}

    def test_loads_people_contacts_only(self):
        self.assertIn("Don Michael", self.by_name)
        self.assertIn("Gabriel Arechiga", self.by_name)
        self.assertIn("Jack Santaniello", self.by_name)
        self.assertIn("Samit Chaudhuri", self.by_name)
        self.assertNotIn("Naseem Taleb", self.by_name)

    def test_email_and_name_only(self):
        self.assertEqual(
            self.by_name["Don Michael"].emails,
            {"don@ultimatelongevitycenters.com"},
        )
        self.assertEqual(self.by_name["Gabriel Arechiga"].emails, set())

    def test_self_flag(self):
        self.assertTrue(self.by_name["Samit Chaudhuri"].is_self)
        self.assertFalse(self.by_name["Don Michael"].is_self)

    def test_vendor_domains_include_shumaker_not_gmail(self):
        domains = intake.vendor_domains(self.contacts, "ulc_gmail")
        self.assertIn("shumaker.com", domains)
        self.assertIn("ultimatelongevitycenters.com", domains)
        self.assertIn("sequelbrands.com", domains)
        self.assertNotIn("gmail.com", domains)


class TestClassify(unittest.TestCase):
    def setUp(self):
        self.contacts = intake.load_contacts(FIXTURE_VAULT)
        self.watch = intake.load_watchlists(FIXTURE_VAULT)
        self.domains = intake.vendor_domains(self.contacts, "ulc_gmail", self.watch)

    def _classify(self, message: intake.ParsedMessage) -> intake.Classification:
        return intake.classify(
            message,
            self.contacts,
            source="ulc_gmail",
            known_domains=self.domains,
            watch=self.watch,
        )

    def test_people_email_keep(self):
        result = self._classify(
            _msg(
                from_header="Don Michael <don@ultimatelongevitycenters.com>",
                subject="Biweekly notes",
                body="Can we talk Saturday about the site pipeline.",
            )
        )
        self.assertEqual(result.ingress, "keep")
        self.assertEqual(result.reason, "people_contact")
        self.assertFalse(result.needs_review)

    def test_people_display_name_keep(self):
        result = self._classify(
            _msg(
                from_header="Gabriel Arechiga <gabriel@franchiseconsult.example>",
                subject="Marin is open",
                body="San Rafael / Marin County is open. Talk to Cam.",
            )
        )
        self.assertEqual(result.ingress, "keep")
        self.assertEqual(result.reason, "people_contact")

    def test_self_does_not_keep_everything(self):
        result = self._classify(
            _msg(
                from_header=f"Samit Chaudhuri <{OWNER}>",
                to_header="Promo Bot <deals@retail-blast.example>",
                subject="Re: 50% off blenders",
                body="Thanks, not interested.",
            )
        )
        self.assertEqual(result.ingress, "drop")
        self.assertEqual(result.reason, "cold_outreach")

    def test_personal_mailbox_owner_does_not_keep_everything(self):
        result = intake.classify(
            _msg(
                from_header="Samit Chaudhuri <samit.chaudhuri@gmail.com>",
                to_header="Promo Bot <deals@retail-blast.example>",
                subject="Re: 50% off blenders",
                body="Thanks, not interested.",
            ),
            self.contacts,
            source="personal_gmail",
            known_domains=self.domains,
            watch=self.watch,
        )
        self.assertEqual(result.ingress, "drop")
        self.assertEqual(result.reason, "cold_outreach")

    def test_calendar_rsvp_drops_even_from_people(self):
        result = self._classify(
            _msg(
                from_header="Don Michael <don@ultimatelongevitycenters.com>",
                subject="Accepted: ULC biweekly",
                body="Don Michael has accepted this invitation.\nView this event in Google Calendar.",
            )
        )
        self.assertEqual(result.ingress, "drop")
        self.assertEqual(result.reason, "calendar_rsvp")

    def test_marketing_list_unsubscribe(self):
        result = self._classify(
            _msg(
                from_header="News <hello@newsletter.example>",
                subject="This week in franchising",
                body="Open our newsletter. Click unsubscribe at the bottom.",
                headers={"list-unsubscribe": "<mailto:unsub@newsletter.example>"},
            )
        )
        self.assertEqual(result.ingress, "drop")
        self.assertEqual(result.reason, "marketing")

    def test_receipt_drops(self):
        result = self._classify(
            _msg(
                from_header="Stripe <receipts@stripe.com>",
                subject="Your receipt from Acme",
                body="Payment received for $12.00. Thank you.",
            )
        )
        self.assertEqual(result.ingress, "drop")
        self.assertEqual(result.reason, "receipt")

    def test_receipt_with_dispute_does_not_drop(self):
        result = self._classify(
            _msg(
                from_header="Lisa Cave <lcave@shumaker.com>",
                subject="Your receipt / invoice",
                body="Please withdraw or void this invoice. It does not match our arrangement.",
            )
        )
        self.assertEqual(result.ingress, "keep")
        self.assertEqual(result.reason, "vendor_thread")

    def test_franchise_substance_keep(self):
        result = self._classify(
            _msg(
                from_header="Ops Desk <ops@sequelbrands.com>",
                subject="LOI deadline for Campbell",
                body="Please review the letter of intent and site build-out step by Friday.",
            )
        )
        self.assertEqual(result.ingress, "keep")
        self.assertEqual(result.reason, "franchise_ops")

    def test_franchise_calendar_accept_still_drops(self):
        result = self._classify(
            _msg(
                from_header="Ops Desk <ops@sequelbrands.com>",
                subject="Accepted: training calendar",
                body="Invitation from Google Calendar. View this event.",
            )
        )
        self.assertEqual(result.ingress, "drop")
        self.assertEqual(result.reason, "calendar_rsvp")

    def test_new_sender_known_vendor_domain_borderline(self):
        result = self._classify(
            _msg(
                from_header="New Associate <associate@shumaker.com>",
                subject="Introducing myself",
                body="I just joined the firm and wanted to say hello.",
            )
        )
        self.assertEqual(result.ingress, "borderline")
        self.assertTrue(result.needs_review)
        self.assertEqual(result.reason, "new_sender_known_domain")

    def test_replied_thread_keeps_unknown_domain(self):
        # 2026-09-22: Samit's own reply to a recruiter on an unknown domain
        # dropped as cold outreach, so the whole thread missed intake.
        result = self._classify(
            _msg(
                from_header=f"Samit Chaudhuri <{OWNER}>",
                to_header="Erica Recruiter <erica@talentfirm.example>",
                subject="Re: CTO search",
                body="Happy to talk. Which company is it?",
                owner_in_thread=True,
            )
        )
        self.assertEqual(result.ingress, "keep")
        self.assertEqual(result.reason, "replied_thread")

    def test_replied_thread_does_not_rescue_marketing(self):
        result = self._classify(
            _msg(
                from_header="Deals <deals@retail-blast.example>",
                subject="Re: 50% off blenders",
                body="More deals inside.",
                headers={"list-unsubscribe": "<mailto:u@retail-blast.example>"},
                owner_in_thread=True,
            )
        )
        self.assertEqual(result.ingress, "drop")
        self.assertEqual(result.reason, "marketing")

    def test_cold_outreach_drops(self):
        result = self._classify(
            _msg(
                from_header="Pat Sales <pat@coldpipe.example>",
                subject="Quick question about your franchise",
                body="We help franchisees rank on Google. Are you free Thursday?",
            )
        )
        self.assertEqual(result.ingress, "drop")
        self.assertEqual(result.reason, "cold_outreach")

    def test_mixed_household_legal_borderline(self):
        result = self._classify(
            _msg(
                from_header="Trust Desk <desk@estateplanner.example>",
                subject="Living trust managers for HoldCo",
                body="Draft living-trust language that also names the HoldCo.",
            )
        )
        self.assertEqual(result.ingress, "borderline")
        self.assertEqual(result.reason, "mixed_household_legal")

    def test_attachment_pack_borderline(self):
        result = self._classify(
            _msg(
                from_header="Filings <docs@formaco.example>",
                subject="Articles packet",
                body="See attached.",
                attachment_names=["Articles of Organization.pdf"],
            )
        )
        self.assertEqual(result.ingress, "borderline")
        self.assertEqual(result.reason, "attachment_pack")


# The lists as they were hardcoded in intake.py before they moved into Intake Rules.md.
OLD_FRANCHISE_DOMAINS = frozenset({"sequelbrands.com", "ultimatelongevitycenters.com"})
OLD_SUBSTANCE = re.compile(
    r"\b(decision|deadline|loi|letter of intent|site|build-?out|"
    r"please (reply|confirm|review|advise)|need(s)? a reply|"
    r"entity|formation|lease|compliance|franchise|counsel|invoice|"
    r"amendment|operating agreement|articles of organization|"
    r"holdco|opco)\b",
    re.I,
)


class TestWatchlists(unittest.TestCase):
    def test_live_and_fixture_rules_match_old_constants(self):
        for root in (intake.default_vault_root(), FIXTURE_VAULT):
            watch = intake.load_watchlists(root)
            self.assertEqual(watch.domains, OLD_FRANCHISE_DOMAINS)
            probes = [
                "decision", "deadline", "LOI", "letter of intent", "site", "website",
                "build-out", "buildout", "build out", "please reply", "Please Advise",
                "need a reply", "needs a reply", "need reply", "entity", "entities",
                "formation", "lease", "released", "compliance", "franchise",
                "franchisee", "counsel", "invoice", "amendment", "operating agreement",
                "articles of organization", "holdco", "holdcos", "opco", "opcode",
            ]
            for text in probes:
                with self.subTest(root=str(root), text=text):
                    self.assertEqual(
                        bool(watch.subjects.search(f"about the {text} today")),
                        bool(OLD_SUBSTANCE.search(f"about the {text} today")),
                    )

    def test_missing_heading_raises(self):
        with self.assertRaises(intake.RulesError):
            intake.parse_watchlists("# Intake Rules\n\n### Watched sender domains\n\n- a.com\n")

    def test_empty_list_raises(self):
        text = "### Watched sender domains\n\n- a.com\n\n### Watched subject words\n\nnothing\n"
        with self.assertRaises(intake.RulesError):
            intake.parse_watchlists(text)

    def test_bad_domain_raises(self):
        text = "### Watched sender domains\n\n- bob@a.com\n\n### Watched subject words\n\n- lease\n"
        with self.assertRaises(intake.RulesError):
            intake.parse_watchlists(text)

    def test_edit_in_file_changes_matching(self):
        text = (
            "### Watched sender domains\n\nintro prose\n\n- New.Example\n\n"
            "### Watched subject words\n\n- permit\n"
        )
        watch = intake.parse_watchlists(text)
        self.assertEqual(watch.domains, frozenset({"new.example"}))
        self.assertTrue(watch.subjects.search("Permit status"))
        self.assertFalse(watch.subjects.search("permits"))


class TestGmailParse(unittest.TestCase):
    def test_prefers_plain_over_html(self):
        resource = json.loads(GMAIL_PLAIN.read_text())
        parsed = intake.parse_gmail_resource(resource)
        self.assertEqual(parsed.gmail_id, "msg-plain-1")
        self.assertIn("LOI deadline", parsed.body)
        self.assertNotIn("HTML body should not win", parsed.body)
        self.assertEqual(parsed.subject, "LOI deadline Friday")

    def test_html_only_strips_tags(self):
        html = "<p>Please confirm the <b>lease</b> by Friday.</p>"
        encoded = intake.base64.urlsafe_b64encode(html.encode()).decode().rstrip("=")
        resource = {
            "id": "html-1",
            "threadId": "t-html",
            "payload": {
                "mimeType": "text/html",
                "headers": [{"name": "Subject", "value": "Lease"}],
                "body": {"data": encoded},
            },
        }
        parsed = intake.parse_gmail_resource(resource)
        self.assertIn("Please confirm the lease by Friday.", parsed.body)
        self.assertNotIn("<p>", parsed.body)


class TestPullMessages(unittest.TestCase):
    def _patched_fetch(self, ids):
        return (
            patch.object(intake, "list_message_ids", return_value=ids),
            patch.object(intake, "get_message", return_value={"threadId": "t"}),
            patch.object(intake, "thread_context", return_value=("", False)),
            patch.object(
                intake,
                "parse_gmail_resource",
                side_effect=lambda r, e: _msg(gmail_id="x"),
            ),
        )

    def test_message_pause_throttles_between_fetches_not_before_first(self):
        patches = self._patched_fetch(["a", "b", "c"])
        with patches[0], patches[1], patches[2], patches[3]:
            with patch.object(intake.time, "sleep") as sleep_mock:
                messages, skipped = intake.pull_messages(
                    Mock(), "q", message_pause=0.3
                )
        self.assertEqual(len(messages), 3)
        self.assertEqual(skipped, 0)
        self.assertEqual(sleep_mock.call_count, 2)
        sleep_mock.assert_called_with(0.3)

    def test_dupes_are_skipped_without_sleeping_or_fetching(self):
        patches = self._patched_fetch(["a", "b"])
        with patches[0], patches[1] as get_mock, patches[2], patches[3]:
            with patch.object(intake.time, "sleep") as sleep_mock:
                messages, skipped = intake.pull_messages(
                    Mock(), "q", seen={"a"}, message_pause=0.3
                )
        self.assertEqual(skipped, 1)
        self.assertEqual(len(messages), 1)
        get_mock.assert_called_once()
        self.assertEqual(get_mock.call_args.args[1], "b")
        sleep_mock.assert_not_called()

    def test_owner_sent_in_thread_or_message_sets_flag(self):
        cases = [
            (("", True), {"threadId": "t"}, True),
            (("", False), {"threadId": "t", "labelIds": ["SENT"]}, True),
            (("", False), {"threadId": "t", "labelIds": ["INBOX"]}, False),
        ]
        for context, resource, expected in cases:
            with self.subTest(context=context, resource=resource):
                with patch.object(intake, "list_message_ids", return_value=["a"]), \
                        patch.object(intake, "get_message", return_value=resource), \
                        patch.object(intake, "thread_context", return_value=context):
                    messages, _ = intake.pull_messages(Mock(), "q")
                self.assertEqual(messages[0].owner_in_thread, expected)

    def test_thread_context_detects_sent_label_on_any_message(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            "messages": [
                {"id": "cur", "labelIds": ["INBOX"], "snippet": "current"},
                {"id": "mine", "labelIds": ["SENT"], "snippet": "my reply"},
            ]
        }
        session = Mock()
        session.get.return_value = response
        excerpt, owner_sent = intake.thread_context(session, "t", "cur")
        self.assertEqual(excerpt, "my reply")
        self.assertTrue(owner_sent)

    def test_default_pauses_match_quota_safe_values(self):
        args = intake.parse_args([])
        self.assertEqual(args.message_pause_seconds, 1.0)
        self.assertEqual(args.pause_seconds, 60.0)

    def test_zero_message_pause_never_sleeps(self):
        patches = self._patched_fetch(["a", "b", "c"])
        with patches[0], patches[1], patches[2], patches[3]:
            with patch.object(intake.time, "sleep") as sleep_mock:
                intake.pull_messages(Mock(), "q", message_pause=0.0)
        sleep_mock.assert_not_called()


class TestStore(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.vault = self.tmp / "vault"
        shutil.copytree(FIXTURE_VAULT, self.vault)
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_filename_and_frontmatter(self):
        dest = intake.pulled_path(self.vault, date(2026, 8, 13))
        self.assertEqual(dest.name, "2026-08-13 Pulled ULC Gmail.md")
        self.assertNotIn("Raw Inputs", dest.name)
        message = _msg(
            gmail_id="keep-1",
            from_header="Don Michael <don@ultimatelongevitycenters.com>",
            subject="Site ask",
            body="Please reply about the Campbell LOI.",
        )
        pulled_at = datetime(2026, 8, 13, 17, 0, tzinfo=timezone.utc)
        counts, path = intake.filter_and_store(
            [message],
            vault_root=self.vault,
            source="ulc_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=pulled_at,
        )
        self.assertEqual(path, dest)
        self.assertEqual(counts.keep, 1)
        text = dest.read_text()
        self.assertIn("source: ULC Gmail", text)
        self.assertIn("account: ulc", text)
        self.assertIn("status: unprocessed", text)
        self.assertIn("pulled: 2026-08-13T17:00:00+00:00", text)
        self.assertIn("gmail_id: keep-1", text)
        self.assertIn("ingress: keep", text)
        self.assertNotIn("source: ulc\n", text)
        self.assertNotIn("source: gmail", text)

    def test_personal_gmail_filename_and_frontmatter(self):
        dest = intake.pulled_path(
            self.vault, date(2026, 8, 13), "personal_gmail"
        )
        self.assertEqual(dest.name, "2026-08-13 Pulled Personal Gmail.md")
        self.assertNotIn("Raw Inputs", dest.name)
        message = _msg(
            gmail_id="keep-personal-1",
            from_header="Don Michael <don@ultimatelongevitycenters.com>",
            subject="Site ask",
            body="Please reply about the Campbell LOI.",
        )
        counts, path = intake.filter_and_store(
            [message],
            vault_root=self.vault,
            source="personal_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=datetime(2026, 8, 13, 17, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(path, dest)
        self.assertEqual(counts.keep, 1)
        text = dest.read_text()
        self.assertIn("source: Personal Gmail", text)
        self.assertIn("account: personal", text)
        self.assertIn("status: unprocessed", text)
        self.assertNotIn("source: ULC Gmail", text)
        self.assertFalse(
            (self.vault / "Management/Intake/2026-08-13 Pulled ULC Gmail.md").exists()
        )

    def test_skips_existing_gmail_id(self):
        message = _msg(
            gmail_id="already-stored-id",
            from_header="Don Michael <don@ultimatelongevitycenters.com>",
            subject="Duplicate",
            body="Please reply about the site.",
        )
        counts, _ = intake.filter_and_store(
            [message],
            vault_root=self.vault,
            source="ulc_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=datetime(2026, 8, 13, tzinfo=timezone.utc),
        )
        self.assertEqual(counts.skipped_dupe, 1)
        self.assertEqual(counts.keep, 0)
        self.assertFalse(
            (self.vault / "Management/Intake/2026-08-13 Pulled ULC Gmail.md").exists()
        )

    def test_personal_dedupe_does_not_use_ulc_ids(self):
        message = _msg(
            gmail_id="already-stored-id",
            from_header="Don Michael <don@ultimatelongevitycenters.com>",
            subject="Same id different mailbox",
            body="Please reply about the site.",
        )
        counts, dest = intake.filter_and_store(
            [message],
            vault_root=self.vault,
            source="personal_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=datetime(2026, 8, 13, tzinfo=timezone.utc),
        )
        self.assertEqual(counts.skipped_dupe, 0)
        self.assertEqual(counts.keep, 1)
        self.assertTrue(dest.exists())

    def test_drops_are_not_written(self):
        message = _msg(
            gmail_id="drop-1",
            from_header="Pat Sales <pat@coldpipe.example>",
            subject="Buy my SEO",
            body="Are you free Thursday?",
        )
        counts, dest = intake.filter_and_store(
            [message],
            vault_root=self.vault,
            source="ulc_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=datetime(2026, 8, 13, tzinfo=timezone.utc),
        )
        self.assertEqual(counts.drop, 1)
        self.assertFalse(dest.exists())

    def test_borderline_needs_review(self):
        message = _msg(
            gmail_id="border-1",
            from_header="New Associate <associate@shumaker.com>",
            subject="Hello",
            body="I just joined the firm.",
        )
        counts, dest = intake.filter_and_store(
            [message],
            vault_root=self.vault,
            source="ulc_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=datetime(2026, 8, 13, tzinfo=timezone.utc),
        )
        self.assertEqual(counts.borderline, 1)
        text = dest.read_text()
        self.assertIn("ingress: borderline", text)
        self.assertIn("needs_review: true", text)

    def test_does_not_write_five_management_folders(self):
        message = _msg(
            gmail_id="keep-folders",
            from_header="Don Michael <don@ultimatelongevitycenters.com>",
            subject="Site ask",
            body="Please reply about the Campbell LOI.",
        )
        intake.filter_and_store(
            [message],
            vault_root=self.vault,
            source="ulc_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=datetime(2026, 8, 13, tzinfo=timezone.utc),
        )
        for folder in (
            "Management/Portfolios",
            "Management/Decisions",
            "Management/Context",
            "Management/Playbooks",
        ):
            self.assertFalse((self.vault / folder).exists())
        self.assertFalse(
            (self.vault / "Management/Intake/2026-08-13 Raw Inputs.md").exists()
        )

    def test_refuses_raw_inputs_store_path(self):
        raw = self.vault / "Management/Intake/2026-08-13 Raw Inputs.md"
        with self.assertRaises(ValueError):
            intake.store_batch(raw, "nope", self.vault)

    def test_dry_run_writes_nothing(self):
        message = _msg(
            gmail_id="dry-1",
            from_header="Don Michael <don@ultimatelongevitycenters.com>",
            subject="Site ask",
            body="Please reply about the Campbell LOI.",
        )
        counts, dest = intake.filter_and_store(
            [message],
            vault_root=self.vault,
            source="ulc_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=datetime(2026, 8, 13, tzinfo=timezone.utc),
            dry_run=True,
        )
        self.assertEqual(counts.keep, 1)
        self.assertFalse(dest.exists())

    def test_same_day_merge_appends(self):
        pulled_at = datetime(2026, 8, 13, tzinfo=timezone.utc)
        first = _msg(
            gmail_id="keep-a",
            from_header="Don Michael <don@ultimatelongevitycenters.com>",
            subject="First",
            body="Please reply about the site.",
        )
        second = _msg(
            gmail_id="keep-b",
            from_header="Gabriel Arechiga <gabriel@franchiseconsult.example>",
            subject="Second",
            body="Marin is open. Talk to Cam.",
        )
        intake.filter_and_store(
            [first],
            vault_root=self.vault,
            source="ulc_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=pulled_at,
        )
        intake.filter_and_store(
            [second],
            vault_root=self.vault,
            source="ulc_gmail",
            run_date=date(2026, 8, 13),
            pulled_at=pulled_at,
        )
        text = (self.vault / "Management/Intake/2026-08-13 Pulled ULC Gmail.md").read_text()
        self.assertEqual(text.count("gmail_id: keep-a"), 1)
        self.assertEqual(text.count("gmail_id: keep-b"), 1)


class TestCli(unittest.TestCase):
    def test_default_source_is_ulc_gmail(self):
        args = intake.parse_args([])
        self.assertEqual(args.source, "ulc_gmail")

    def test_accepts_personal_gmail(self):
        args = intake.parse_args(["--source", "personal_gmail"])
        self.assertEqual(args.source, "personal_gmail")

    def test_missing_token_exits_2_without_oauth(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg"
            vault = Path(tmp) / "vault"
            shutil.copytree(FIXTURE_VAULT, vault)
            with patch("sys.stderr", StringIO()) as err:
                with patch.object(intake, "pull_messages") as pull:
                    with patch.object(loop, "run_desktop_oauth") as oauth:
                        code = intake.main(
                            [
                                "--vault",
                                str(vault),
                                "--config-dir",
                                str(cfg),
                            ]
                        )
            self.assertEqual(code, 2)
            self.assertIn("oauth_loop.py", err.getvalue())
            pull.assert_not_called()
            oauth.assert_not_called()

    def test_chunks_by_day_and_persists_before_rate_limit_stops_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            shutil.copytree(FIXTURE_VAULT, vault)
            today = date.today()
            ledger = vault / "Management/Intake/Intake Ledger.md"
            ledger.write_text(
                "---\n"
                f"last_processed_batch_date: {(today - timedelta(days=2)).isoformat()}\n"
                "---\n\n# Intake ledger\n"
            )
            msg_a = _msg(
                gmail_id="chunk-a",
                subject="A",
                from_header="Don Michael <don@ultimatelongevitycenters.com>",
            )
            msg_b = _msg(
                gmail_id="chunk-b",
                subject="B",
                from_header="Don Michael <don@ultimatelongevitycenters.com>",
            )
            rate_limit_error = intake.AuthError("Gmail list returned 403 (rateLimitExceeded)")
            with patch.object(
                intake,
                "pull_messages",
                side_effect=[([msg_a], 0), ([msg_b], 0), rate_limit_error],
            ) as pull:
                with patch.object(intake.time, "sleep") as sleep_mock:
                    with patch.object(
                        intake, "load_token_credentials", return_value=object()
                    ):
                        with patch.object(
                            loop, "authorized_session", return_value=Mock()
                        ):
                            with patch("sys.stderr", StringIO()) as err:
                                code = intake.main(
                                    ["--vault", str(vault), "--pause-seconds", "5"]
                                )
            self.assertEqual(code, 1)
            self.assertEqual(pull.call_count, 3)
            self.assertIn("rateLimitExceeded", err.getvalue())
            # paused between each pair of consecutive chunks (3 chunks -> 2 pauses)
            self.assertEqual(sleep_mock.call_count, 2)
            sleep_mock.assert_called_with(5.0)
            text = (
                vault / f"Management/Intake/{today.isoformat()} Pulled ULC Gmail.md"
            ).read_text()
            self.assertIn("gmail_id: chunk-a", text)
            self.assertIn("gmail_id: chunk-b", text)

    def test_pause_seconds_zero_skips_sleep(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            shutil.copytree(FIXTURE_VAULT, vault)
            today = date.today()
            ledger = vault / "Management/Intake/Intake Ledger.md"
            ledger.write_text(
                "---\n"
                f"last_processed_batch_date: {(today - timedelta(days=1)).isoformat()}\n"
                "---\n\n# Intake ledger\n"
            )
            with patch.object(
                intake, "pull_messages", return_value=([], 0)
            ):
                with patch.object(intake.time, "sleep") as sleep_mock:
                    with patch.object(
                        intake, "load_token_credentials", return_value=object()
                    ):
                        with patch.object(
                            loop, "authorized_session", return_value=Mock()
                        ):
                            code = intake.main(
                                ["--vault", str(vault), "--pause-seconds", "0"]
                            )
            self.assertEqual(code, 0)
            sleep_mock.assert_not_called()

    def test_gmail_401_exits_1_with_force_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            shutil.copytree(FIXTURE_VAULT, vault)
            session = Mock()
            session.get.return_value = Mock(status_code=401)
            with patch.object(intake, "load_token_credentials", return_value=object()):
                with patch.object(loop, "authorized_session", return_value=session):
                    with patch("sys.stderr", StringIO()) as err:
                        code = intake.main(["--vault", str(vault)])
            self.assertEqual(code, 1)
            self.assertIn("--force", err.getvalue())


if __name__ == "__main__":
    unittest.main()


class TestScopedPull(unittest.TestCase):
    SINCE = "2026-10-08T12:00:00-07:00"

    def _ms(self, iso):
        return int(datetime.fromisoformat(iso).timestamp() * 1000)

    def _run(self, vault, out, messages, extra=None):
        argv = ["--vault", str(vault), "--out", str(out)] + (extra or [])
        with patch.object(intake, "pull_messages", return_value=(messages, 0)) as pull:
            with patch.object(intake, "load_token_credentials", return_value=object()):
                with patch.object(loop, "authorized_session", return_value=Mock()):
                    with patch("sys.stdout", StringIO()) as out_io:
                        code = intake.main(argv)
        return code, pull, out_io.getvalue()

    def _vault(self, tmp):
        vault = Path(tmp) / "vault"
        shutil.copytree(FIXTURE_VAULT, vault)
        return vault

    def test_scoped_query_combines_since_epoch_and_query(self):
        since = intake.parse_since(self.SINCE)
        self.assertEqual(
            intake.scoped_query("from:marsh", since),
            f"after:{int(since.timestamp())} from:marsh",
        )
        self.assertEqual(intake.scoped_query("from:marsh", None), "from:marsh")
        self.assertEqual(intake.scoped_query(None, since), f"after:{int(since.timestamp())}")

    def test_since_without_offset_is_local_time(self):
        self.assertIsNotNone(intake.parse_since("2026-10-08T12:00").tzinfo)

    def test_internal_date_is_parsed_and_bad_values_become_zero(self):
        self.assertEqual(intake._internal_ms({"internalDate": "1790000000000"}), 1790000000000)
        self.assertEqual(intake._internal_ms({"internalDate": "x"}), 0)
        self.assertEqual(intake._internal_ms({}), 0)

    def test_writes_outside_the_vault_and_leaves_vault_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._vault(tmp)
            out = Path(tmp) / "scratch"
            before = sorted(p.name for p in (vault / "Management/Intake").iterdir())
            msg = _msg(
                gmail_id="s1",
                from_header="Don Michael <don@ultimatelongevitycenters.com>",
                internal_ms=self._ms("2026-10-08T13:00:00-07:00"),
            )
            code, pull, text = self._run(
                vault, out, [msg], ["--since", self.SINCE, "--query", "from:don"]
            )
            self.assertEqual(code, 0)
            written = list(out.glob("Thread Pull *.md"))
            self.assertEqual(len(written), 1)
            self.assertIn("gmail_id: s1", written[0].read_text())
            expected = intake.newest_message_time([msg]).isoformat(timespec="seconds")
            self.assertIn(f"newest message: {expected}", text)
            after = sorted(p.name for p in (vault / "Management/Intake").iterdir())
            self.assertEqual(before, after)
            self.assertIn("from:don", pull.call_args.args[1])
            self.assertEqual(pull.call_args.args[3], set())

    def test_messages_at_or_before_since_are_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._vault(tmp)
            out = Path(tmp) / "scratch"
            old = _msg(
                gmail_id="old",
                from_header="Don Michael <don@ultimatelongevitycenters.com>",
                internal_ms=self._ms(self.SINCE),
            )
            code, _, text = self._run(vault, out, [old], ["--since", self.SINCE])
            self.assertEqual(code, 0)
            self.assertIn("pulled: 0", text)
            self.assertIn("nothing to write", text)
            self.assertFalse(out.exists())

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._vault(tmp)
            out = Path(tmp) / "scratch"
            msg = _msg(
                gmail_id="s2",
                from_header="Don Michael <don@ultimatelongevitycenters.com>",
                internal_ms=self._ms("2026-10-08T13:00:00-07:00"),
            )
            code, _, text = self._run(vault, out, [msg], ["--query", "x", "--dry-run"])
            self.assertEqual(code, 0)
            self.assertIn("dry-run", text)
            self.assertFalse(out.exists())

    def test_out_is_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._vault(tmp)
            with patch("sys.stderr", StringIO()) as err:
                with patch.object(intake, "pull_messages") as pull:
                    code = intake.main(["--vault", str(vault), "--query", "x"])
            self.assertEqual(code, 2)
            self.assertIn("--out", err.getvalue())
            pull.assert_not_called()

    def test_out_under_intake_or_brain_folders_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._vault(tmp)
            for rel in ("Management/Intake", "Management/Team/sub"):
                with self.subTest(rel=rel):
                    with patch("sys.stderr", StringIO()) as err:
                        with patch.object(intake, "pull_messages") as pull:
                            code = intake.main(
                                ["--vault", str(vault), "--query", "x", "--out", str(vault / rel)]
                            )
                    self.assertEqual(code, 2)
                    self.assertIn("must not go under", err.getvalue())
                    pull.assert_not_called()

    def test_auth_error_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._vault(tmp)
            with patch.object(intake, "load_token_credentials", return_value=object()):
                with patch.object(loop, "authorized_session", return_value=Mock()):
                    with patch.object(intake, "pull_messages", side_effect=intake.AuthError("boom")):
                        with patch("sys.stderr", StringIO()) as err:
                            code = intake.main(
                                ["--vault", str(vault), "--query", "x", "--out", str(Path(tmp) / "o")]
                            )
            self.assertEqual(code, 1)
            self.assertIn("boom", err.getvalue())

    def test_ledger_date_is_not_read_or_advanced(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._vault(tmp)
            ledger = vault / "Management/Intake/Intake Ledger.md"
            before = ledger.read_text() if ledger.exists() else None
            self._run(vault, Path(tmp) / "scratch", [], ["--query", "x"])
            after = ledger.read_text() if ledger.exists() else None
            self.assertEqual(before, after)
