"""Characterization tests for rule matching with the bundled config.

Known scoring defects are marked xfail(strict=True) with the roadmap PR that fixes them,
so the test starts failing (and must be unmarked) once the fix lands.
"""
import pytest

from repometascore.contributor import Contributor
from repometascore.repo_meta_score import RepoMetaScore
from repometascore.triggered_rule import TriggeredRule
from tests.conftest import DEFAULT_CONFIG


@pytest.fixture
async def score():
    rms = RepoMetaScore(config=DEFAULT_CONFIG)

    async def _score(**profile) -> Contributor:
        contributor = Contributor({'login': 'someone', 'url': 'https://api.github.com/users/someone', **profile})
        return await rms._RepoMetaScore__check_contributor(contributor)
    yield _score
    await rms.close()


async def test_clean_profile_scores_zero(score):
    c = await score(location='Berlin, Germany', email='dev@example.org', company='Acme', bio='I write Go')
    assert c.risk_rating == 0
    assert c.triggered_rules == []


async def test_location_full_phrase_match(score):
    c = await score(location='Moscow, Russia')
    assert c.risk_rating >= 1.0
    assert {r.field_name for r in c.triggered_rules} == {'location'}


async def test_location_does_not_match_inside_words(score):
    c = await score(location='Rustenburg')
    assert c.risk_rating == 0


async def test_email_provider_match(score):
    c = await score(email='someone@yandex.ru')
    assert c.risk_rating >= 1.0


async def test_email_local_part_is_not_a_domain(score):
    c = await score(email='alice.ross@gmail.com')
    assert c.risk_rating == 0


async def test_overlapping_triggers_count_once(score):
    c = await score(location='Saint Petersburg')
    assert c.risk_rating == 1.0


async def test_weak_hits_alone_stay_below_threshold(score, default_config):
    c = await score(login='rustacean')
    assert 0 < c.risk_rating < default_config['risk_boundary_value']


async def test_triggered_rule_carries_rule_id(score):
    c = await score(location='Moscow, Russia')
    assert {r.rule_id for r in c.triggered_rules} == {'location.strong'}
    assert c.get_json()['triggered_rules'][0]['rule_id'] == 'location.strong'


@pytest.fixture
async def score_with(config_file):
    created = []

    async def _score(fields, **profile) -> Contributor:
        rms = RepoMetaScore(config=config_file({'fields': fields}))
        created.append(rms)
        contributor = Contributor({'login': 'someone', 'url': 'https://api.github.com/users/someone', **profile})
        return await rms._RepoMetaScore__check_contributor(contributor)
    yield _score
    for rms in created:
        await rms.close()


ZONE_RULE = {'id': 'x.zone', 'type': 'Considerable', 'risk_value': 1.0, 'match': 'domain', 'triggers': ['ru', 'рф']}


@pytest.mark.parametrize('email, hit', [
    ('dev@mail.example.ru', True),
    ('dev@xn--e1afmkfd.xn--p1ai', True),
    ('dev@пример.рф', True),
    ('dev@foo.rus.example.com', False),
    ('ru@example.com', False),
])
async def test_domain_rule_on_email(score_with, email, hit):
    c = await score_with([{'name': 'emails', 'rules': [ZONE_RULE]}], email=email)
    assert bool(c.triggered_rules) is hit
    if hit:
        assert c.triggered_rules[0].value == email and c.triggered_rules[0].rule_id == 'x.zone'


@pytest.mark.parametrize('blog, hit', [
    ('https://someone.ru/about', True),
    ('someone.ru', True),
    ('https://ru.example.com', False),
    ('https://truckers.example.com', False),
])
async def test_domain_rule_on_blog(score_with, blog, hit):
    c = await score_with([{'name': 'blog', 'rules': [ZONE_RULE]}], blog=blog)
    assert bool(c.triggered_rules) is hit


async def test_domain_rule_is_not_matched_as_text(score_with):
    c = await score_with([{'name': 'location', 'rules': [ZONE_RULE]}], location='ru')
    assert c.triggered_rules == []


@pytest.mark.parametrize('email', ['x@пример.рф', 'x@xn--e1afmkfd.xn--p1ai', 'x@site.москва', 'x@site.moscow',
                                   'x@site.tatar', 'x@сайт.рус', 'x@сайт.дети'])
async def test_russian_zones_in_email(score, email):
    c = await score(email=email)
    assert c.risk_rating >= 1.0


@pytest.mark.parametrize('email, hit', [
    ('x@yandex.kz', True), ('x@ya.kz', True), ('x@yandex.by', True), ('x@mail.ua', True), ('x@rambler.ua', True),
    ('x@gmail.com', False), ('x@hotmail.ua', False), ('x@ukr.net', False),
])
async def test_mail_providers(score, email, hit):
    c = await score(email=email)
    assert (c.risk_rating >= 1.0) is hit


@pytest.mark.parametrize('blog, hit', [
    ('https://someone.ru', True), ('пример.рф', True), ('http://www.xn--e1afmkfd.xn--p1ai/blog', True),
    ('https://someone.dev', False), ('https://ru.wikipedia.org/wiki/x', False),
])
async def test_russian_zones_in_blog(score, blog, hit):
    c = await score(blog=blog)
    assert (c.risk_rating >= 1.0) is hit


@pytest.mark.parametrize('location', ['ＭＯＳＣＯＷ', 'Озёрск'])
async def test_unicode_variants_match(score, location):
    c = await score(location=location)
    assert c.risk_rating >= 1.0


@pytest.mark.parametrize('location', ['Saint-Petersburg', 'Engineer\nMoscow', 'Khanty Mansiysk', 'Ростов-на-Дону'])
async def test_location_words_are_split_on_any_separator(score, location):
    c = await score(location=location)
    assert c.risk_rating >= 1.0


async def test_location_country_code_alone_is_weak(score):
    c = await score(location='Somewhere, RU')
    assert 0 < c.risk_rating < 1.0


@pytest.mark.parametrize('profile, weak_hit', [
    ({'bio': 'Rust, performance, compilers'}, False),
    ({'bio': 'Moving from RU to DE'}, True),
    ({'name': 'Ross Geller'}, False),
    ({'name': 'Ivan RU'}, True),
])
async def test_short_weak_triggers_match_whole_words(score, profile, weak_hit):
    c = await score(**profile)
    assert any(r.rule_id in ('bio.weak', 'names.weak') for r in c.triggered_rules) is weak_hit


@pytest.mark.parametrize('profile', [
    {'location': 'Russian Federation'}, {'location': 'Moscow, РФ'}, {'location': 'SPb'}, {'location': 'Мск'},
    {'company': '@sberbank'}, {'bio': 'Переехал из России'}, {'bio': 'российский разработчик'},
])
async def test_aliases(score, profile):
    c = await score(**profile)
    assert c.risk_rating >= 1.0


async def test_rossi_surname_is_not_russia(score):
    c = await score(bio='Карло Росси')
    assert c.risk_rating == 0


@pytest.mark.parametrize('bio, hit', [
    ('Living in Kazan, writing Go', True),
    ('Живу в Москве', True),
    ('Nizhny Novgorod based', True),
    ('perm and color specialist', False),
    ('Tula is a nice name', False),
    ('Moving to St. Petersburg, Florida', False),
])
async def test_bio_mentions_unambiguous_city(score, bio, hit):
    c = await score(bio=bio)
    assert any(r.rule_id == 'bio.location' for r in c.triggered_rules) is hit


@pytest.mark.parametrize('profile, triggers', [
    ({'location': 'Saint Petersburg'}, {'saint petersburg'}),
    ({'location': 'Petersburg or Saint Petersburg'}, {'saint petersburg', 'petersburg'}),
    ({'login': 'iamrussia'}, {'russia'}),
    ({'email': 'x@yandex.ru'}, {'yandex', 'yandex.ru'}),
])
async def test_longest_match_per_span_is_kept(score, profile, triggers):
    c = await score(**profile)
    assert {r.trigger for r in c.triggered_rules} == triggers


async def test_same_trigger_from_several_sources_counts_once():
    c = Contributor({'login': 'someone'})
    # 'Moscow' in the profile and in an organization's location
    c.add_triggered_rules([TriggeredRule('location', 'Strong', 'moscow', 'moscow', 1.0, 'location.strong'),
                           TriggeredRule('location', 'Strong', 'moscow', 'moscow, russia', 1.0, 'location.strong')])
    assert c.risk_rating == 1.0


async def test_weak_evidence_is_capped_below_boundary(score_with):
    weak = {'id': 'x.weak', 'type': 'Weak', 'risk_value': 0.3, 'match': 'word', 'triggers': ['aa', 'bb', 'cc', 'dd']}
    c = await score_with([{'name': 'bio', 'rules': [weak]}], bio='aa bb cc dd')
    assert c.risk_rating == 0.5


async def test_strong_hits_are_capped_per_field_but_add_across_fields(score):
    c = await score(location='Moscow, Russia, Kazan', email='x@yandex.ru')
    assert c.risk_rating == 2.0


RUSSIAN_COMMITS = ['Исправлена ошибка в парсере', 'Добавлены тесты для сборки']


@pytest.mark.parametrize('profile, hit', [
    ({'commit_messages': RUSSIAN_COMMITS + ['fix typo']}, True),
    ({'commit_messages': ['Исправлена ошибка в парсере'] + ['fix'] * 5}, False),          # only one
    ({'commit_messages': RUSSIAN_COMMITS + ['fix'] * 30}, False),                          # under 10 %
    ({'commit_messages': ['Виправлено помилку в парсері', 'Додано тести для збірки']}, False),
    ({'bio': 'Пишу на Go и немного на Rust'}, True),
    ({'bio': 'Пишу на Go і трохи на Rust'}, False),
])
async def test_russian_text_rule(score, profile, hit):
    c = await score(**profile)
    hits = [r for r in c.triggered_rules if r.rule_id == 'russian_text.medium']
    assert bool(hits) is hit
    if hit:
        assert len(hits) == 1 and c.risk_rating == 0.6


async def test_russian_text_adds_to_evidence_from_another_field(score):
    c = await score(commit_messages=RUSSIAN_COMMITS, email='x@example.su', login='rusdev')
    # 0.6 (medium) + 0.3 (.su) + 0.1 ('rus' in login) = 1.0
    assert c.risk_rating == 1.0


@pytest.mark.parametrize('profile', [
    {'company': 'Major League Hacking', 'bio': 'Building on AWS SNS'},
    {'location': 'Perm, Tula'},
])
async def test_two_ambiguous_hits_in_one_field_are_one_medium_hit(score, profile):
    c = await score(**profile)
    assert 0 < c.risk_rating < 0.95


@pytest.mark.parametrize('profile', [
    {'bio': 'Backend dev. On weekends I fly gliders.'},
    {'bio': 'Proud American. Red, white & blue.'},
    {'company': 'Endesa Energia'},
    {'company': 'Sistema Ambiental'},
])
async def test_generic_words_in_company_names_need_a_second_signal(score, profile):
    c = await score(**profile)
    assert c.risk_rating < 0.95


async def test_ambiguous_word_inside_a_strong_company_name_is_not_reported(score):
    c = await score(company='Major Group')
    assert [(r.rule_id, r.trigger) for r in c.triggered_rules] == [('company.strong', 'major group')]


@pytest.mark.parametrize('company', ['Ozon Tech', '@ozon-tech', 'ozon.ru'])
async def test_ozon_with_its_qualifier_is_strong(score, company):
    assert (await score(company=company)).risk_rating >= 1.0


async def test_ozone_is_not_ozon(score):
    assert (await score(company='Ozone Networks')).risk_rating == 0
