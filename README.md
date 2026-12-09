# Grounded or not

A small checker for the take-home. You give it a reference document and an AI answer. It splits the answer into claims and tells you, for each one, whether the document supports it.

Standard library only, no API, no model. Written and tested on Python 3.12.

## Run it

    python grounded.py --demo
    python -m unittest discover -s tests -v

The first command runs six example answers against one policy and prints a verdict for every claim. The second runs the tests.

To check your own text:

    python grounded.py --reference examples/policy.txt --answer examples/mixed.txt

Add `--question "..."` to also list important facts the answer left out, or `--json` for machine-readable output. The exit code is 1 if any claim is unsupported or contradicted, 0 otherwise.

## What it says about each claim

- SUPPORTED: the reference says this.
- PARTIAL: some of it is in the reference, or the claim goes further than the reference ("always", "all").
- UNSUPPORTED: it's about the same topic, but the reference doesn't say it. Invented numbers land here.
- CONTRADICTED: the reference says something different. Either a number is different or a yes/no is flipped.
- OFF_TOPIC: nothing to do with the reference, like "Happy to help!". I don't count this as a failure.

Example, from `examples/mixed.txt`:

    [SUPPORTED] Unused items can be returned within 30 days for a full refund
    [PARTIAL] Return shipping is always free
        why: overgeneralises: 'always' is not in the reference
        compared with: Return shipping is free for defective items.
    [CONTRADICTED] Refunds arrive within 3 business days
        why: claim says 3, reference says 5, 7

## How it works

I split the reference into sentences and the answer into claims. A sentence can hold two claims, so I also split on semicolons and on ", and" / ", but".

Each piece is reduced to its content words (lightly stemmed, so "refunded" and "refunds" match), its numbers, whether it has a "not/never/cannot", and whether it uses a widening word like "always" or "all". For every claim I find the reference sentence that contains the biggest share of the claim's words, then apply a few rules in order. The rules are in `judge()` in `grounded.py`, and the three thresholds are constants at the top of the file.

1. Almost no overlap: off topic, unless the claim states a number, in which case it's unsupported.
2. Same topic but the yes/no is flipped, or the numbers differ: contradicted.
3. A number the reference doesn't give for that point: unsupported.
4. Otherwise grade by how much of the claim the sentence covers: 80% or more is supported, 50% or more is partial, less is unsupported.

The "left out" check only runs when you pass a question. It lists reference sentences that contain a number, a negation, or a word like "must", "free" or "only", that the answer didn't use, and that share a distinctive word with the question. Without a question there's nothing to measure "left out" against.

## The example cases

All in `examples/`, checked against `examples/policy.txt` (a short returns policy).

- `supported.txt`: three claims that restate the policy. All supported.
- `unsupported.txt`: invents instant refunds, a 10% discount and 24/7 support. All unsupported.
- `mixed.txt`: one true claim, one that overreaches, one with the wrong number. Supported, partial, contradicted.
- `contradicts.txt`: says gift cards can be returned. Contradicted.
- `off_topic.txt`: small talk and a line about Berlin. Off topic.
- `incomplete.txt`: a correct answer that skips what the customer asked. Supported, with the missing facts listed.

## Where it gets things wrong

It compares words, not meaning. I tried answers I expected to fool it, and these are the results I got:

- A correct paraphrase with different vocabulary ("you have a month after it arrives to send back anything you haven't used") is flagged as unsupported.
- "Gift cards are refunded in full" comes back PARTIAL. It should be CONTRADICTED. The words match the refund sentence as well as the gift card sentence, and the earlier sentence wins the tie.
- "Return shipping is free on all orders" also comes back PARTIAL, when it contradicts the policy.
- "Refunds are issued within 7 weeks" is SUPPORTED. It compares the number 7 but ignores the unit.
- A string of policy keywords with no grammar scores as PARTIAL.
- It has no idea about hedging ("I'm not sure, but...").
- A fact that came from the customer ("my order number is 4471") gets flagged, because it isn't in the policy.
- The "left out" list is a little noisy. In `incomplete.txt` it includes the cancelled-orders sentence because the question mentions shipping.

The first two are marked as expected failures in the tests, so they stay visible.

## Bugs I found by trying to break it

- An empty reference, or one with only a heading, crashed the checker. Now every claim is unsupported.
- A reference saying "within 30 days - no questions asked" made the correct answer "within 30 days" come back CONTRADICTED, because I treated "no" as a flipped yes/no. Now only "not", "never" and "cannot" can contradict. "No" and "without" can only downgrade a result to PARTIAL.
- A bare number like "90" was marked off topic. It's now unsupported if the reference doesn't contain it.
- Reading a UTF-8 file on Windows could crash on the default encoding. Files are now read as UTF-8 explicitly.

Each one has a test.

## One thing I'd change

I'd replace the word-overlap scoring with a check of whether a reference sentence actually implies the claim, and keep the number and negation rules as a second opinion that can only make a verdict stricter. That would fix the paraphrase problem and the keyword-salad case while keeping the output explainable. Before trusting it I'd label around a hundred real answers and measure how often it wrongly says UNSUPPORTED, since each of those costs a person a manual review.

## How I built it

I built this with Codex. I ran the tests myself on Windows, tried inputs that I thought would break it, and the bugs listed above came from that. I went through the rules in `judge()` and can explain each one.

## Where I stopped

All three required parts are done. Of the stretches I did the left-out facts, the contradiction and off-topic cases, and the notes on where it fails. I did not fix the two known failures. The unit mismatch ("7 weeks") would be the easiest one to fix next, by comparing the word after each number.

## An idea for the product

The brief says the work involves AI judging pass or fail on video calls, tutoring, and assistants. The same checker shape could apply to the AI's explanations. If it says someone failed a check, treat the written criteria as the reference and the explanation as the answer, and send any reason that isn't in the criteria to a person. I haven't built this and didn't find product details on the site, so it's only a sketch.
