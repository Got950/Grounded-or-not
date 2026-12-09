#!/usr/bin/env python3
"""grounded.py - a small, deterministic "is this answer in the document?" checker.

Give it a reference text and an AI answer. It splits the answer into claims and
gives each one a verdict:

    SUPPORTED     the reference says this
    PARTIAL       some of it is in the reference, some is not (or it overreaches)
    UNSUPPORTED   on topic, but the reference does not say it
    CONTRADICTED  the reference says something different (number or yes/no flipped)
    OFF_TOPIC     nothing to do with the reference (greetings, small talk)

How it works (no models, no network, standard library only):
    1. Split the reference into sentences and the answer into claims.
    2. Reduce each to content-word stems, plus numbers, negation and "always/all/any" words.
    3. For each claim, find the reference sentence that covers most of its words.
    4. Apply a handful of readable rules (see `judge`) to turn that into a verdict.

Usage:
    python grounded.py --reference examples/policy.txt --answer examples/mixed.txt
    python grounded.py --demo
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

SUPPORTED = "SUPPORTED"
PARTIAL = "PARTIAL"
UNSUPPORTED = "UNSUPPORTED"
CONTRADICTED = "CONTRADICTED"
OFF_TOPIC = "OFF_TOPIC"

# Verdicts that mean "do not trust this claim".
BAD = {UNSUPPORTED, CONTRADICTED}

# ---- thresholds: the only numbers you need to tune --------------------------
OFF_TOPIC_BELOW = 0.20   # share of claim words found in best sentence; below = unrelated
PARTIAL_BELOW = 0.50     # below this (but on topic) = the reference doesn't say it
SUPPORTED_AT = 0.80      # at or above this = the reference says it

STOPWORDS = set(
    """a an the is are was were be been being am to of in on for and or but if then so
    you your yours we our ours us it its that this these those can could may might will
    would shall should with within by at as from also just there their they them i my me
    do does did have has had who which what when where how than too very get gets got
    please thanks thank hello hi""".split()
)
# Strong negators flip the meaning of a sentence. Weak ones ("no questions asked",
# "no later than") often don't, so they never cause CONTRADICTED on their own.
STRONG_NEGATIONS = {"not", "never", "cannot"}
WEAK_NEGATIONS = {"no", "without", "none", "neither", "nor"}
# Words that widen a claim. If the claim says "always" and the reference doesn't, flag it.
QUANTIFIERS = {"all", "always", "every", "any", "everyone", "everything", "unlimited", "guaranteed"}
NUMBER_WORDS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "twelve": 12, "fourteen": 14, "thirty": 30, "sixty": 60,
    "ninety": 90,
}
# A few hand-written synonyms. Deliberately tiny: this is a known weak spot.
SYNONYMS = {"sent": "issu", "send": "issu", "sends": "issu", "give": "issu", "given": "issu", "gives": "issu"}

IMPORTANT_CUES = re.compile(r"\b(must|required|only|unless|except|never|free|full|deadline)\b", re.I)


# ---- text -> features -------------------------------------------------------
def stem(word: str) -> str:
    """Very light stemmer: refunds/refunded/refunding -> refund. Not linguistically clever."""
    if word in SYNONYMS:
        return SYNONYMS[word]
    if not word.endswith("ss"):
        for suffix in ("ing", "ed", "es", "s", "ly"):
            if word.endswith(suffix) and len(word) - len(suffix) >= 3:
                word = word[: -len(suffix)]
                if len(word) > 3 and word[-1] == word[-2] and word[-1] != "s":
                    word = word[:-1]  # shipping -> shipp -> ship
                break
    if word.endswith("e") and len(word) > 4:
        word = word[:-1]  # issue/issued -> issu
    return word


@dataclass
class Features:
    words: dict            # stem -> original word (for readable reasons)
    nums: set
    negated: bool          # strong negation present
    quants: set
    weak_neg: bool = False  # "no", "without", ...


def analyse(text: str) -> Features:
    t = text.lower().replace("\u2019", "'")
    t = t.replace("can't", "cannot").replace("won't", "will not")
    t = re.sub(r"n't\b", " not", t)
    words, nums, quants, negated, weak_neg = {}, set(), set(), False, False
    for tok in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?|[a-z]+", t):
        if tok[0].isdigit():
            nums.add(float(tok.replace(",", "")))
        elif tok in NUMBER_WORDS:
            nums.add(float(NUMBER_WORDS[tok]))
        elif tok in STRONG_NEGATIONS:
            negated = True
        elif tok in WEAK_NEGATIONS:
            weak_neg = True
        elif tok in QUANTIFIERS:
            quants.add(tok)
        elif tok not in STOPWORDS:
            words.setdefault(stem(tok), tok)
    return Features(words, nums, negated, quants, weak_neg)


def split_sentences(text: str, drop_headings: bool = False) -> list[str]:
    """Split by line and by sentence end. With drop_headings, short lines with no
    closing punctuation (titles like 'Returns and refunds policy') are ignored."""
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    parts = [p.strip(" \t-*\u2022") for p in parts]
    parts = [p for p in parts if p]
    if drop_headings:
        parts = [p for p in parts if p[-1] in ".!?:" or len(p.split()) > 6]
    return parts


def split_claims(answer: str) -> list[str]:
    """Answer splitting: sentences, then ';' and ', and/but' so one sentence can hold two claims."""
    claims = []
    for sentence in split_sentences(answer):
        for piece in re.split(r";|,\s*(?:and|but)\s+", sentence):
            piece = piece.strip(" .")
            if piece:
                claims.append(piece)
    return claims


def fmt(numbers: set) -> str:
    return ", ".join(str(int(n)) if n == int(n) else str(n) for n in sorted(numbers))


# ---- the verdict logic ------------------------------------------------------
@dataclass
class ClaimResult:
    claim: str
    verdict: str
    reason: str
    evidence: str = ""     # the reference sentence it was compared against
    score: float = 0.0     # share of the claim's content words found in that sentence
    evidence_index: int = -1


def coverage(claim: Features, ref: Features) -> float:
    if not claim.words:
        return 0.0
    return len(claim.words.keys() & ref.words.keys()) / len(claim.words)


def judge(claim_text: str, ref_sents: list[str], ref_feats: list[Features]) -> ClaimResult:
    cf = analyse(claim_text)
    if not cf.words:
        ref_nums = set().union(*(rf.nums for rf in ref_feats)) if ref_feats else set()
        if cf.nums and not cf.nums <= ref_nums:
            return ClaimResult(claim_text, UNSUPPORTED, f"states {fmt(cf.nums)}, which is not in the reference")
        return ClaimResult(claim_text, OFF_TOPIC, "nothing checkable in this sentence")

    if not ref_feats:  # empty reference, or nothing but headings: nothing can support the claim
        return ClaimResult(claim_text, UNSUPPORTED, "the reference has no content to support this")

    # Tie-break towards the earlier sentence so results are stable.
    cov, i = max(((coverage(cf, rf), -idx) for idx, rf in enumerate(ref_feats)))
    i = -i
    rf, evidence = ref_feats[i], ref_sents[i]

    def result(verdict: str, reason: str) -> ClaimResult:
        return ClaimResult(claim_text, verdict, reason, evidence, round(cov, 2), i)

    # 1. Barely any overlap with the document.
    if cov < OFF_TOPIC_BELOW:
        if cf.nums:  # a specific figure with no support is worse than small talk
            return result(UNSUPPORTED, f"states {fmt(cf.nums)} but nothing in the reference matches")
        return ClaimResult(claim_text, OFF_TOPIC, "unrelated to the reference", "", round(cov, 2))

    # 2. Clearly about the same thing as one sentence - does it say the opposite?
    if cov >= PARTIAL_BELOW and cf.negated != rf.negated:
        return result(CONTRADICTED, "reference says the opposite (yes/no is flipped)")
    if cov >= PARTIAL_BELOW and cf.nums and rf.nums and not cf.nums <= rf.nums:
        return result(CONTRADICTED, f"claim says {fmt(cf.nums)}, reference says {fmt(rf.nums)}")

    # 3. Specific figure the reference never gives for this point.
    if cf.nums and not cf.nums <= rf.nums:
        return result(UNSUPPORTED, f"{fmt(cf.nums)} does not appear in the reference")

    # 4. Grade by how much of the claim the sentence covers.
    missing = sorted(cf.words[s] for s in cf.words.keys() - rf.words.keys())
    if cov >= SUPPORTED_AT:
        extra = sorted(cf.quants - rf.quants)
        if extra:
            return result(PARTIAL, f"overgeneralises: '{extra[0]}' is not in the reference")
        if cf.weak_neg != rf.weak_neg:
            return result(PARTIAL, "one side says 'no/without' and the other doesn't - check by hand")
        return result(SUPPORTED, "reference says this")
    if cov >= PARTIAL_BELOW:
        return result(PARTIAL, "not in the reference: " + ", ".join(missing))
    return result(UNSUPPORTED, "on topic, but the reference does not say this: " + ", ".join(missing))


# ---- the report -------------------------------------------------------------
@dataclass
class Report:
    claims: list = field(default_factory=list)
    left_out: list = field(default_factory=list)

    @property
    def verdicts(self) -> list[str]:
        return [c.verdict for c in self.claims]

    @property
    def overall(self) -> str:
        v = [x for x in self.verdicts if x != OFF_TOPIC]
        if not v:
            return OFF_TOPIC
        if all(x == SUPPORTED for x in v):
            return SUPPORTED
        if all(x in BAD for x in v):
            return CONTRADICTED if CONTRADICTED in v else UNSUPPORTED
        return "MIXED"


def left_out_facts(ref_sents, ref_feats, cited: set, question: str) -> list[str]:
    """Important reference sentences that no claim relied on.

    'Important' = has a number, a negation, or a word like must/free/only/unless.
    Only sentences relevant to the question count (otherwise every short answer
    would be told it forgot everything). Words found in most reference sentences
    (like "return" in a returns policy) don't count as relevance.
    """
    n = len(ref_feats)
    common = {w for rf in ref_feats for w in rf.words if sum(w in o.words for o in ref_feats) > n / 2}
    relevant_words = analyse(question).words.keys() - common
    out = []
    for idx, (sent, rf) in enumerate(zip(ref_sents, ref_feats)):
        if idx in cited:
            continue
        if not (rf.nums or rf.negated or IMPORTANT_CUES.search(sent)):
            continue
        if not (relevant_words & rf.words.keys()):
            continue
        out.append(sent)
    return out


def check(reference: str, answer: str, question: str | None = None) -> Report:
    ref_sents = split_sentences(reference, drop_headings=True)
    ref_feats = [analyse(s) for s in ref_sents]
    report = Report()
    for claim in split_claims(answer):
        report.claims.append(judge(claim, ref_sents, ref_feats))
    # "Left out" only means something relative to what was asked, so it needs a question.
    if question:
        cited = {c.evidence_index for c in report.claims if c.verdict in (SUPPORTED, PARTIAL, CONTRADICTED)}
        report.left_out = left_out_facts(ref_sents, ref_feats, cited, question)
    return report


# ---- CLI --------------------------------------------------------------------
def render(report: Report) -> str:
    lines = []
    for c in report.claims:
        lines.append(f"[{c.verdict}] {c.claim}")
        lines.append(f"    why: {c.reason}")
        if c.evidence and c.verdict != OFF_TOPIC:
            lines.append(f"    compared with: {c.evidence}")
    if report.left_out:
        lines.append("Left out (in the reference, not in the answer):")
        lines.extend(f"    - {s}" for s in report.left_out)
    counts = {v: report.verdicts.count(v) for v in dict.fromkeys(report.verdicts)}
    lines.append(f"Overall: {report.overall}   ({', '.join(f'{n} {v.lower()}' for v, n in counts.items())})")
    return "\n".join(lines)


DEMO_CASES = [
    ("supported", "supported.txt", None),
    ("unsupported", "unsupported.txt", None),
    ("in between", "mixed.txt", None),
    ("contradicts the policy", "contradicts.txt", None),
    ("off topic", "off_topic.txt", None),
    ("leaves things out", "incomplete.txt",
     "How long do I have to return an item, and what does return shipping cost?"),
]


def run_demo(folder: Path) -> None:
    reference = read_text(folder / "policy.txt")
    for title, filename, question in DEMO_CASES:
        print(f"\n=== {title}  ({filename}) ===")
        print(render(check(reference, read_text(folder / filename), question)))


def read_text(path) -> str:
    """UTF-8 (with or without BOM) regardless of the OS default; never crash on odd bytes."""
    return Path(path).read_text(encoding="utf-8-sig", errors="replace")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):  # Windows consoles often can't print every character
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description="Check which parts of an AI answer a reference text supports.")
    p.add_argument("--reference", help="path to the reference document")
    p.add_argument("--answer", help="path to the AI answer")
    p.add_argument("--question", help="optional: the customer's question, used to decide what counts as 'left out'")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    p.add_argument("--demo", action="store_true", help="run the bundled example cases")
    args = p.parse_args(argv)

    if args.demo:
        run_demo(Path(__file__).parent / "examples")
        return 0
    if not (args.reference and args.answer):
        p.error("give --reference and --answer, or use --demo")

    report = check(read_text(args.reference), read_text(args.answer), args.question)
    print(json.dumps({"overall": report.overall, **asdict(report)}, indent=2) if args.json else render(report))
    return 1 if any(v in BAD for v in report.verdicts) else 0  # non-zero = something ungrounded


if __name__ == "__main__":
    sys.exit(main())
