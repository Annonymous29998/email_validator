import tempfile
import unittest
from pathlib import Path

from validator import (
    classify_rcpt_code,
    is_valid_email_format,
    normalize_email,
    parse_args,
    parse_email_text,
    read_emails_from_file,
)


class FormatTests(unittest.TestCase):
    def test_accepts_common_addresses(self):
        self.assertTrue(is_valid_email_format("user.name+tag@sub.example.co.uk"))
        self.assertTrue(is_valid_email_format("a@b.co"))

    def test_rejects_bad_addresses(self):
        self.assertFalse(is_valid_email_format(""))
        self.assertFalse(is_valid_email_format("not-an-email"))
        self.assertFalse(is_valid_email_format("user@domain"))
        self.assertFalse(is_valid_email_format(".user@example.com"))
        self.assertFalse(is_valid_email_format("user.@example.com"))
        self.assertFalse(is_valid_email_format("user..name@example.com"))
        self.assertFalse(is_valid_email_format("user@example..com"))


class NormalizeTests(unittest.TestCase):
    def test_lowercases_domain_only(self):
        self.assertEqual(normalize_email("  Ada@Example.COM  "), "Ada@example.com")


class SmtpCodeTests(unittest.TestCase):
    def test_accept_reject_temp(self):
        self.assertEqual(classify_rcpt_code(250), "accept")
        self.assertEqual(classify_rcpt_code(251), "accept")
        self.assertEqual(classify_rcpt_code(550), "reject")
        self.assertEqual(classify_rcpt_code(450), "temp")
        self.assertEqual(classify_rcpt_code(421), "temp")


class FileAndCliTests(unittest.TestCase):
    def test_reads_unique_emails_and_skips_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "emails.txt"
            path.write_text(
                "# header\n"
                " Ada@Example.COM \n"
                "Ada@example.com\n"
                "\n"
                "bob@example.com\n",
                encoding="utf-8",
            )
            emails = read_emails_from_file(str(path))
            self.assertEqual(emails, ["Ada@example.com", "bob@example.com"])

    def test_parse_args_defaults(self):
        args = parse_args([])
        self.assertEqual(args.input_file, "emails.txt")
        self.assertEqual(args.workers, 10)
        self.assertEqual(args.timeout, 10)

    def test_parse_email_text_splits_commas(self):
        emails = parse_email_text("one@example.com, two@example.com; three@example.com")
        self.assertEqual(
            emails,
            ["one@example.com", "two@example.com", "three@example.com"],
        )


if __name__ == "__main__":
    unittest.main()
