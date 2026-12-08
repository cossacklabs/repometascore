"""Pins the rule quality on the labelled profiles (tests/fixtures/labelled_profiles.json).

A rule change that fixes or breaks a case makes this test fail: update KNOWN_WRONG in the
same commit, so every change of precision/recall is visible in review.
Run `python -m tests.precision_report` for the full report.
"""
from tests.precision_report import evaluate, summarize

# profiles the bundled rules currently get wrong, with the roadmap PR expected to fix them
KNOWN_WRONG = {
    # false negatives
    'pos-location-newline': 'PR-15',
    'pos-location-hyphen': 'PR-15',
    'pos-location-federation': 'PR-15',
    'pos-bio-city': 'PR-15',
    'pos-email-rf-idn': 'PR-16',
    'pos-blog-ru': 'PR-16',
    'pos-company-sber': 'PR-15',
    # false positives
    'neg-email-local-part-ros': 'PR-16',
    'neg-email-local-part-ross': 'PR-16',
    'neg-email-local-part-rubin': 'PR-16',
    'neg-email-subdomain-rus': 'PR-16',
    'neg-moscow-idaho': 'PR-18',
    'neg-tula-mexico': 'PR-18',
    'neg-location-donetsk-ua': 'PR-18',
    'neg-location-buy': 'PR-18',
    'neg-company-aws-sns': 'PR-18',
    'neg-company-major': 'PR-18',
    'neg-company-startup': 'PR-18',
    'neg-company-pulse': 'PR-18',
    'neg-bio-rbc': 'PR-18',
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
