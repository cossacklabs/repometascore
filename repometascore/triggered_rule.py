from typing import Dict, List


class TriggeredRule:
    type_verbal: str
    field_name: str
    trigger: str
    value: str
    risk_value: float
    # stable id of the config rule, e.g. "location.strong"; None for configs without ids
    rule_id: str
    # where the matched value came from: 'profile', 'commits', 'organization', 'twitter'
    sources: List[str]
    # 'risk' counts towards risk_rating; other categories (e.g. 'social') are reported apart
    category: str
    description: str

    def __init__(self, field_name, type_verbal, trigger, value, risk_value, rule_id=None):
        self.rule_id = rule_id
        self.sources = []
        self.category = 'risk'
        self.field_name = field_name
        self.type_verbal = type_verbal
        self.trigger = trigger
        self.value = value
        self.risk_value = risk_value
        self.description = self.get_print()

    def get_print(self, include_pii: bool = True) -> str:
        result = f"{self.type_verbal}. {self.field_name.capitalize()}. Rule: '{self.trigger}'."
        if include_pii:
            result += f" Value: '{self.value}'"
        return result

    # Without include_pii the matched value (a location, email, bio...) is left out;
    # the rule id, field, trigger and weight still say why the rule fired.
    def get_json(self, include_pii: bool = True) -> Dict:
        result = self.__dict__.copy()
        if not include_pii:
            result.pop('value', None)
            result['description'] = self.get_print(include_pii=False)
        return result
