"""Run with:  python -m unittest discover -s tests -v"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import grounded as g  # noqa: E402

EXAMPLES = ROOT / "examples"
POLICY = (EXAMPLES / "policy.txt").read_text()


def run(name, question=None):
    return g.check(POLICY, (EXAMPLES / name).read_text(), question)


class CoreCases(unittest.TestCase):
    """The three cases the brief asks for: supported, not supported, in between."""

    def test_supported(self):
        report = run("supported.txt")
        self.assertEqual(report.verdicts, [g.SUPPORTED] * 3)
        self.assertEqual(report.overall, g.SUPPORTED)

    def test_unsupported(self):
        report = run("unsupported.txt")
        self.assertEqual(report.verdicts, [g.UNSUPPORTED] * 3)
        self.assertEqual(report.overall, g.UNSUPPORTED)

    def test_in_between(self):
        report = run("mixed.txt")
        self.assertEqual(report.verdicts, [g.SUPPORTED, g.PARTIAL, g.CONTRADICTED])
        self.assertEqual(report.overall, "MIXED")
        # The wrong number is called out, with both numbers in the reason.
        self.assertIn("3", report.claims[2].reason)
        self.assertIn("5, 7", report.claims[2].reason)


class Stretches(unittest.TestCase):
    def test_contradiction_flipped_yes_no(self):
        report = run("contradicts.txt")
        self.assertEqual(report.verdicts, [g.CONTRADICTED])

    def test_off_topic_is_not_called_unsupported(self):
        report = run("off_topic.txt")
        self.assertEqual(report.verdicts, [g.OFF_TOPIC] * 2)

    def test_left_out_facts_need_a_question(self):
        q = "How long do I have to return an item, and what does return shipping cost?"
        report = run("incomplete.txt", q)
        self.assertIn("Customers may return unused items within 30 days of delivery for a full refund.", report.left_out)
        self.assertIn("Return shipping is free for defective items.", report.left_out)
        # The sentence the answer did use is not reported as left out.
        self.assertFalse(any("original payment method" in s for s in report.left_out))
        # Without a question there is nothing to measure "left out" against.
        self.assertEqual(run("incomplete.txt").left_out, [])


class Pieces(unittest.TestCase):
    def test_one_sentence_can_hold_two_claims(self):
        self.assertEqual(
            g.split_claims("Refunds take 5 days, and gift cards cannot be returned."),
            ["Refunds take 5 days", "gift cards cannot be returned"],
        )

    def test_headings_are_not_evidence(self):
        self.assertEqual(g.split_sentences("Returns policy\nItems can be returned.", drop_headings=True),
                         ["Items can be returned."])

    def test_cant_is_a_negation(self):
        self.assertTrue(g.analyse("Gift cards can't be returned").negated)


class EdgeCases(unittest.TestCase):
    def test_empty_reference_supports_nothing(self):
        # Used to crash with "max() iterable argument is empty".
        self.assertEqual(g.check("", "Items can be returned.").verdicts, [g.UNSUPPORTED])
        self.assertEqual(g.check("Returns policy", "Items can be returned.").verdicts, [g.UNSUPPORTED])

    def test_empty_answer_has_no_claims(self):
        report = g.check(POLICY, "")
        self.assertEqual(report.claims, [])
        self.assertEqual(report.overall, g.OFF_TOPIC)


    def test_no_questions_asked_is_not_a_contradiction(self):
        # A weak "no" in the reference must not flip a correct answer to CONTRADICTED.
        ref = "Items can be returned within 30 days - no questions asked."
        verdict = g.check(ref, "Items can be returned within 30 days.").verdicts[0]
        self.assertNotEqual(verdict, g.CONTRADICTED)

    def test_bare_number_not_in_reference_is_flagged(self):
        self.assertEqual(g.check(POLICY, "90").verdicts, [g.UNSUPPORTED])
        self.assertEqual(g.check(POLICY, "30").verdicts, [g.OFF_TOPIC])  # 30 is in the policy

    def test_windows_line_endings(self):
        crlf = "Returns policy\r\nRefunds take 5 days.\r\nGift cards are final sale.\r\n"
        self.assertEqual(g.check(crlf, "Refunds take 5 days.").verdicts, [g.SUPPORTED])

    def test_non_ascii_and_bom_files_do_not_crash(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            ref, ans = Path(d, "r.txt"), Path(d, "a.txt")
            ref.write_bytes("\ufeffItems can be returned within 30 days \u2014 no \u0101 fuss.\n".encode("utf-8"))
            ans.write_text("Items can be returned within 30 days.", encoding="utf-8")
            report = g.check(g.read_text(ref), g.read_text(ans))
            self.assertEqual(len(report.claims), 1)


class KnownLimitations(unittest.TestCase):
    """Things the checker SHOULD get right but doesn't (see README). If one of these
    starts passing, delete the decorator: the checker got better."""

    @unittest.expectedFailure
    def test_invented_claim_that_reuses_policy_words(self):
        self.assertEqual(g.check(POLICY, "Gift cards are refunded in full.").verdicts, [g.CONTRADICTED])

    @unittest.expectedFailure
    def test_wrong_unit_is_caught(self):
        answer = "Refunds are issued within 7 weeks after we receive the return."
        self.assertNotEqual(g.check(POLICY, answer).verdicts, [g.SUPPORTED])


class CLI(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "grounded.py"), *args], capture_output=True, text=True)

    def test_exit_code_signals_ungrounded_answer(self):
        ref = str(EXAMPLES / "policy.txt")
        self.assertEqual(self.cli("--reference", ref, "--answer", str(EXAMPLES / "supported.txt")).returncode, 0)
        self.assertEqual(self.cli("--reference", ref, "--answer", str(EXAMPLES / "mixed.txt")).returncode, 1)

    def test_demo_runs(self):
        result = self.cli("--demo")
        self.assertEqual(result.returncode, 0)
        self.assertIn("in between", result.stdout)


if __name__ == "__main__":
    unittest.main()
