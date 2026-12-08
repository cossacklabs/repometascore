"""Sanctioned organizations matched by the domains they run, from a local snapshot.

The snapshot is a file given in the sanctions_snapshot setting; none is bundled, so the
check is off by default (examples/sanctions.example.json shows the format). It lists
for every entity its domains, the legal basis, a reference and the dates it is in force.
Only entries in force on the scan date are reported, with basis and dates. Nothing is
fetched: the snapshot works offline and is updated by hand from the State Register of
Sanctions.
"""
import datetime
import json
from typing import Dict, List, Optional

from .domains import domain_matches


class Sanctions:
    def __init__(self, path: str, today: datetime.date = None):
        with open(path, encoding='utf-8') as file:
            snapshot = json.load(file)
        self.retrieved = snapshot.get('retrieved')
        self.today = today or datetime.date.today()
        self.entities = [entity for entity in snapshot.get('entities', []) if self.in_force(entity)]

    def in_force(self, entity: Dict) -> bool:
        start = entity.get('from')
        end = entity.get('until')
        if start and datetime.date.fromisoformat(start) > self.today:
            return False
        return not end or datetime.date.fromisoformat(end) >= self.today

    # entities whose domains cover `host`: 'mail.yandex.ru' matches Yandex's 'yandex.ru'
    def match(self, host: str) -> List[Dict]:
        return [entity for entity in self.entities
                if any(domain_matches(host, domain) for domain in entity.get('domains', []))]

    @staticmethod
    def describe(entity: Dict) -> str:
        dates = f"in force from {entity.get('from') or '?'}"
        if entity.get('until'):
            dates += f" until {entity['until']}"
        reference = f", {entity['reference']}" if entity.get('reference') else ''
        return f"{entity['name']}: {entity.get('basis', '')}, {dates}{reference}"


def load(path: Optional[str] = None) -> Sanctions:
    return Sanctions(path)
