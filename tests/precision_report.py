"""Run the bundled rules over the labelled profiles and report precision and recall.

    uv run python -m tests.precision_report

Rule matching only: no network requests are made.
"""
import asyncio
import json
from collections import Counter
from pathlib import Path

from repometascore.contributor import Contributor
from repometascore.repo_meta_score import RepoMetaScore

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'labelled_profiles.json'
CONFIG = Path(__file__).resolve().parent.parent / 'repometascore' / 'data' / 'config.json'


async def evaluate(config=str(CONFIG)):
    """Return (results, per_rule) where results is a list of (case, predicted_risky, rule_ids)."""
    rms = RepoMetaScore(config=config)
    boundary = rms.config.get('risk_boundary_value', 0.95)
    results = []
    per_rule = Counter()
    try:
        for case in json.loads(FIXTURES.read_text(encoding='utf-8'))['profiles']:
            contributor = Contributor({'login': 'someone', 'url': 'https://api.github.com/users/someone',
                                       **case['profile']})
            contributor = await rms._RepoMetaScore__check_contributor(contributor)
            predicted = contributor.risk_rating >= boundary
            rule_ids = sorted({rule.rule_id for rule in contributor.triggered_rules})
            for rule_id in rule_ids:
                per_rule[(rule_id, case['risky'])] += 1
            results.append((case, predicted, rule_ids))
    finally:
        await rms.close()
    return results, per_rule


def summarize(results):
    tp = sum(1 for case, predicted, _ in results if predicted and case['risky'])
    fp = sum(1 for case, predicted, _ in results if predicted and not case['risky'])
    fn = sum(1 for case, predicted, _ in results if not predicted and case['risky'])
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    return {'tp': tp, 'fp': fp, 'fn': fn, 'precision': round(precision, 3), 'recall': round(recall, 3)}


def main():
    results, per_rule = asyncio.run(evaluate())
    summary = summarize(results)
    print(f"profiles: {len(results)}  " + "  ".join(f"{k}: {v}" for k, v in summary.items()))
    print("\nper rule (hits on risky / on not risky profiles):")
    for rule_id in sorted({rule_id for rule_id, _ in per_rule}):
        print(f"  {rule_id:28} {per_rule[(rule_id, True)]:3} / {per_rule[(rule_id, False)]:3}")
    print("\nwrong predictions:")
    for case, predicted, rule_ids in results:
        if predicted != case['risky']:
            kind = 'false positive' if predicted else 'false negative'
            print(f"  {kind:15} {case['id']:32} {', '.join(rule_ids) or '-'}")


if __name__ == '__main__':
    main()
