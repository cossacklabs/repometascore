"""Pins the rule quality on the labelled profiles (tests/fixtures/labelled_profiles.json).

A rule change that fixes or breaks a case makes this test fail: update KNOWN_WRONG in the
same commit, so every change of precision/recall is visible in review.
Run `python -m tests.precision_report` for the full report.
"""
from tests.precision_report import evaluate, summarize

# profiles the bundled rules currently get wrong, with the roadmap PR expected to fix them
KNOWN_WRONG = {
    # false negatives
    # a medium signal alone is not enough; its weight waits for the decision model
    'pos-commits-russian-alone': 'weights',
    # false positives
    # needs a gazetteer to tell Moscow, Idaho from Moscow, Russia
    'neg-moscow-idaho': 'gazetteer',
}


async def test_wrong_predictions_match_baseline():
    results, _ = await evaluate()
    wrong = {case['id'] for case, predicted, _ in results if predicted != case['risky']}
    assert wrong - set(KNOWN_WRONG) == set(), 'new wrong predictions (regression)'
    assert set(KNOWN_WRONG) - wrong == set(), 'fixed cases: remove them from KNOWN_WRONG'


async def test_summary_is_consistent():
    results, _ = await evaluate()
    summary = summarize(results)
    assert summary['fp'] + summary['fn'] == len(KNOWN_WRONG)
