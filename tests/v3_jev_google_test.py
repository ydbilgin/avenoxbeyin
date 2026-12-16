"""Gemini's Decisions API as an optional Jev provider: explicit opt-in, translation, per-model calibration, rollback.

Offline: every transport is a fake that answers in the shape the Gemini Decisions API returned live on
2026-12-11 with synthetic text (full-precision probabilities, `legend`, `confidence`, `usage.total_input_tokens`,
no `model` field). The API takes no `state` object ("Unknown parameter 'state'"); the same state goes as JSON
text in `input`. These tests say nothing about model quality; docs/v3/JEV.md (Gemini) has the measurement.
"""
import http.server
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest.mock import patch

from v3_package_helpers import ROOT, isolated_env, run_python, windows_runtime_env

SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
ENTRY = ROOT / 'scripts/beyin_entry.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
from beyin_v3_memory_assessment import assess_memory

GEMINI_KEY = 'MARKERGEMINIKEYNEVERREAL'
TS_KEY = 'MARKERTSKEYNEVERREAL'
OR_KEY = 'MARKERORKEYNEVERREAL'
QUERY = 'MARKERQUERY how do we deploy the quartz site'
ENDPOINT = 'https://generativelanguage.googleapis.com/v1beta/decisions'
TYPESAFE_ENDPOINT = 'https://api.typesafe.ai/v1/systemone'
V1, V2 = 'gemini-decision-1', 'gemini-decision-2'
# A name the API pattern accepts but nobody measured: its scores must never apply.
UNMEASURED = 'gemini-decision-9'
SECRET = 'sk-' + 'a' * 40


def gemini_answer(question, noul=0.9, score=1.8):
    """One answer in the shape the Gemini Decisions API returned (2026-12-11, synthetic text)."""
    if question['type'] == 'noul':
        return dict(type='noul', noul=noul, confidence=max(noul, 1 - noul))
    if question['type'] == 'score':
        return dict(type='score', score=score, confidence=0.832026,
                    probabilities={'0': 0.032558503251935794, '2': 0.8320263946262272, '1': 0.13541510212183694},
                    legend={str(i): text for i, text in enumerate(question['criteria'])})
    options = list(question['criteria'])
    rest = 0.2 / (len(options) - 1)
    return dict(type='choice', choice=options[0], confidence=0.8,
                probabilities={k: 0.8 if i == 0 else rest for i, k in enumerate(options)})


class Fake:
    """Records every call; answers like the Gemini Decisions API unless a test overrides `reply`."""

    def __init__(self):
        self.calls, self.reply = [], None

    def __call__(self, endpoint, body, key, timeout):
        self.calls.append(dict(endpoint=endpoint, body=body, key=key, timeout=timeout))
        if self.reply is not None:
            return self.reply(body)
        if 'state' in body:  # what the live API says to Jev's own body
            raise ValueError('state_rejected_by_api')
        return dict(answers={name: gemini_answer(q) for name, q in body['questions'].items()},
                    usage=dict(total_tokens=318, total_input_tokens=318, total_output_tokens=0,
                               input_tokens_by_modality=[dict(modality='text', tokens=318)]))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'state'
        self.environ(GEMINI_API_KEY=GEMINI_KEY)

    def environ(self, **values):
        patcher = patch.dict(os.environ, {**windows_runtime_env(), **values}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, config):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'jev.json').write_text(json.dumps(config), encoding='utf-8')

    def saved(self):
        return json.loads((self.state / 'jev.json').read_text(encoding='utf-8'))

    def cards(self, count=2):
        return [dict(id='c%d' % i, title='Kart %d' % i, statement='MARKERCARD%d not metni.' % i,
                     scope='project:demo', domains=['note']) for i in range(count)]

    def notes(self, count=2):
        return [dict(id='k%d' % i, title='Not %d' % i, excerpt='MARKERNOTE%d kisa metin.' % i,
                     project='demo', status='active', updated_at='2026-09-20') for i in range(count)]

    def items(self, count=2):
        return [dict(id='k%d' % i, claim='Iddia %d.' % i, quotes=['alinti %d' % i], context=['Kaynak MARKERITEM%d.' % i])
                for i in range(count)]

    def memory(self):
        return [dict(claim='Kisa notlar tercih ediliyor.', project='demo',
                     evidence=[dict(quote='kisa notlar', context='Demo icin kisa notlar kullanalim.', updated_at='2026-09-20')],
                     prior=[dict(statement='Eski karar.', updated_at='2026-09-01')])]

    def requests(self):
        return [('retrieval', QUERY, self.cards(), None), ('memory_review', QUERY, self.cards(), ['Requested relationship']),
                ('evidence_review', QUERY, self.cards(1), ['Do the quotes support the claim?']),
                ('auto_context', QUERY, self.notes(), None), ('answer_check', '', self.items(), None),
                ('memory_assessment', '', self.memory(), None)]

    def evaluate(self, purpose='retrieval', query=QUERY, candidates=None, facets=None, transport=None, **kw):
        return client.evaluate(self.state, query, self.cards() if candidates is None else candidates, purpose=purpose,
                               facets=facets, transport=transport, **kw)

    def log_text(self):
        path = self.state / 'jev-calls.jsonl'
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def log(self):
        return [json.loads(line) for line in self.log_text().splitlines()]

    def cache_text(self):
        folder = self.state / '.cache/jev'
        return ''.join(p.read_text(encoding='utf-8') for p in folder.glob('*.json')) if folder.exists() else ''


class ExplicitChoiceTest(Case):
    def test_a_gemini_key_alone_never_sends_anything_to_google(self):
        self.environ(GEMINI_API_KEY=GEMINI_KEY, TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY)
        # Each setting still reaches its own provider with its own key; only Google is never chosen.
        for config, expected in (({}, None), (dict(mode='shadow'), (TYPESAFE_ENDPOINT, TS_KEY)),
                                 (dict(mode='on', provider='typesafe'), (TYPESAFE_ENDPOINT, TS_KEY)),
                                 (dict(mode='on', provider='openrouter'), (client.OPENROUTER_ENDPOINT, OR_KEY)),
                                 (dict(mode='on', provider='vercel'), (TYPESAFE_ENDPOINT, TS_KEY))):
            with self.subTest(config=config):
                if config:
                    self.write(config)
                fake = Fake()
                self.evaluate(transport=fake)
                self.assertEqual([(c['endpoint'], c['key']) for c in fake.calls], [expected] if expected else [])
                self.assertNotIn('google', client.status(self.state))

    def test_choosing_google_saves_a_block_with_the_measured_default(self):
        status = client.set_mode(self.state, 'shadow', provider='google')
        self.assertEqual(self.saved(), dict(mode='shadow', provider='google', google=dict(model=V2)))
        self.assertEqual((status['mode'], status['provider']), ('shadow', 'google'))
        self.assertNotIn('shadow_only', status)
        self.assertEqual(status['google'], dict(model=V2, endpoint=ENDPOINT, measured_models=[V1, V2]))
        self.assertEqual((status['key_variable'], status['key_present']), ('GEMINI_API_KEY', True))
        self.assertEqual((status['calibration'], status['auto_context_applied']), ('measured', True))
        self.assertNotIn(GEMINI_KEY, json.dumps(status))

    def test_auto_context_applied_means_what_it_means_for_openrouter(self):
        """A measured model's scores may change the context; in shadow or without auto_context nothing does."""
        self.environ(GEMINI_API_KEY=GEMINI_KEY, OPENROUTER_API_KEY=OR_KEY)
        for provider in ('openrouter', 'google'):
            with self.subTest(provider=provider):
                status = client.set_mode(self.state, 'shadow', provider=provider)
                self.assertEqual((status['mode'], status['auto_context_applied'], status['automatic_model_calls']),
                                 ('shadow', True, False))

    def test_model_option_is_validated_and_only_model_applies(self):
        with self.assertRaisesRegex(ValueError, 'google_model_invalid'):
            client.set_mode(self.state, 'on', provider='google', laya=dict(model='gemini-2.5-pro'))
        with self.assertRaisesRegex(ValueError, 'laya_option_requires_laya_provider'):
            client.set_mode(self.state, 'on', provider='google', laya=dict(base_url='http://127.0.0.1:8765'))
        self.assertFalse((self.state / 'jev.json').exists())
        client.set_mode(self.state, 'on', provider='google', laya=dict(model=V1))
        self.assertEqual(self.saved(), dict(mode='on', provider='google', google=dict(model=V1)))
        client.set_mode(self.state, 'on', laya=dict(model=V2))
        self.assertEqual(self.saved()['google'], dict(model=V2))

    def test_other_providers_never_read_the_gemini_key(self):
        env_file = self.root / 'keys.env'
        env_file.write_text('GEMINI_API_KEY=%s\n' % GEMINI_KEY, encoding='utf-8')
        for provider in ('typesafe', 'vercel', 'openrouter', 'laya'):
            with self.subTest(provider=provider):
                self.write(dict(mode='shadow', provider=provider, env_file=str(env_file)))
                self.assertNotIn('GEMINI_API_KEY', client._environment(client.load_config(self.state)))
        client.set_mode(self.state, 'on', provider='typesafe')
        result = self.evaluate(transport=Fake())
        self.assertEqual(result['diagnostics'], ['credentials_missing'])
        self.assertFalse(client.status(self.state)['key_present'])


class TranslationTest(Case):
    def test_every_purpose_sends_the_jev_state_as_json_input(self):
        self.environ(GEMINI_API_KEY=GEMINI_KEY, TYPESAFE_API_KEY=TS_KEY, TYPESAFE_BASE_URL='https://marker.invalid')
        for purpose, query, candidates, facets in self.requests():
            with self.subTest(purpose=purpose):
                native, google = Fake(), Fake()
                native.reply = lambda body: dict(model='jev-1.13.0', answers={
                    n: dict(gemini_answer(q), probabilities={'0': 0.05, '1': 0.08, '2': 0.87}) if q['type'] == 'score'
                    else gemini_answer(q) for n, q in body['questions'].items()})
                client.set_mode(self.state, 'shadow', provider='typesafe', enable=['auto_context'])
                before = self.evaluate(purpose, query, candidates, facets, transport=native)
                client.set_mode(self.state, 'shadow', provider='google')
                after = self.evaluate(purpose, query, candidates, facets, transport=google)
                self.assertFalse(after['degraded'], after['diagnostics'])
                sent = google.calls[0]
                self.assertEqual((sent['endpoint'], sent['key']), (ENDPOINT, GEMINI_KEY))
                jev_body = native.calls[0]['body']
                self.assertEqual(set(sent['body']), {'model', 'input', 'questions'})
                self.assertEqual(sent['body']['model'], V2)
                self.assertEqual(json.loads(sent['body']['input']), jev_body['state'])
                self.assertEqual(sent['body']['questions'], jev_body['questions'])
                self.assertEqual(after['mode'], 'shadow')
                self.assertIsNone(after['reported_model'])
                self.assertEqual(after['usage'], dict(input_tokens=318, output_tokens=0))
                self.assertEqual(after['calibration'], 'measured')

    def test_answers_map_back_to_scores_nouls_and_choices(self):
        client.set_mode(self.state, 'shadow', provider='google', enable=['auto_context'])
        auto = self.evaluate('auto_context', candidates=self.notes(), transport=Fake())
        self.assertEqual(auto['scores'], dict(topical=0.9, k0=0.9, k1=0.9))
        retrieval = self.evaluate(facets=['A', 'B'], transport=Fake())
        self.assertEqual(retrieval['scores'], dict(c0=1.8, c1=1.8))
        answer = self.evaluate('answer_check', '', self.items(), transport=Fake())
        self.assertEqual(answer['relations']['k1']['choice'], 'supports')
        self.assertFalse(answer['confidence_provenance']['used_for_selection'])

    def test_bad_answers_fall_back_to_the_local_result(self):
        client.set_mode(self.state, 'shadow', provider='google')
        for reply, issue in ((lambda body: dict(answers={}), 'answer_keys_mismatch'),
                             (lambda body: dict(answers={n: dict(type='refusal') for n in body['questions']}), 'answer_type'),
                             (lambda body: [], 'answers_not_object')):
            with self.subTest(issue=issue):
                fake = Fake(); fake.reply = reply
                result = self.evaluate(facets=[issue], transport=fake)
                self.assertTrue(result['degraded'])
                self.assertEqual((result['scores'], result.get('answer_issue')), ({}, issue))

    def test_an_answer_naming_another_model_is_discarded_and_never_stored(self):
        """Gemini names no model; a `model` field must name the configured one, or the answer is dropped."""
        client.set_mode(self.state, 'on', provider='google')
        answers = lambda body: {n: gemini_answer(q) for n, q in body['questions'].items()}
        for index, (reported, kept) in enumerate(((GEMINI_KEY, False), (V1, False), (V2, True), ('models/' + V2, True))):
            with self.subTest(reported=reported):
                fake = Fake(); fake.reply = lambda body: dict(answers=answers(body), model=reported)
                result = self.evaluate(facets=['request %d' % index], transport=fake)
                self.assertEqual(len(fake.calls), 1)
                if kept:
                    self.assertEqual((result['degraded'], result['reported_model'], result['mode']), (False, reported, 'on'))
                else:
                    self.assertEqual((result['degraded'], result['answer_issue'], result['reported_model']),
                                     (True, 'model_mismatch', None))
                    self.assertNotIn(GEMINI_KEY, json.dumps(result))
        self.assertNotIn(GEMINI_KEY, self.log_text() + self.cache_text())
        stored = sorted(json.loads(p.read_text(encoding='utf-8'))['reported_model'] for p in (self.state / '.cache/jev').glob('*.json'))
        self.assertEqual(stored, sorted([V2, 'models/' + V2]))


class BudgetTest(Case):
    """max_input_chars bounds what goes on the wire: Google's body holds the state as JSON text, escaped twice."""

    def quoted_cards(self, count):
        return [dict(id='c%d' % i, title='Kart %d' % i, statement='"\\' * 400 + ' MARKERCARD%d' % i,
                     scope='project:demo', domains=['note']) for i in range(count)]

    def sizes(self, cards):
        body, _ = client._score_body(client.load_config(self.state), QUERY, cards, [QUERY], 'retrieval')
        return len(json.dumps(body, ensure_ascii=False)), len(json.dumps(client.google_wire(body), ensure_ascii=False))

    def limit(self, value):
        self.write(dict(self.saved(), max_input_chars=value))

    def test_a_request_whose_google_body_is_over_the_budget_is_never_sent(self):
        client.set_mode(self.state, 'shadow', provider='google')
        cards = self.quoted_cards(1)
        jev, wire = self.sizes(cards)
        self.assertGreater(wire, jev * 1.5)  # the fixture really grows on the second escape
        self.limit((jev + wire) // 2)
        fake = Fake()
        result = self.evaluate(candidates=cards, transport=fake)
        self.assertEqual(result['diagnostics'], ['budget_exceeded'])
        self.assertFalse(fake.calls)
        self.limit(wire)
        self.assertFalse(self.evaluate(candidates=cards, transport=fake)['degraded'])
        self.assertEqual(len(json.dumps(fake.calls[0]['body'], ensure_ascii=False)), wire)

    def test_other_providers_keep_counting_their_own_body(self):
        self.environ(TYPESAFE_API_KEY=TS_KEY)
        client.set_mode(self.state, 'shadow', provider='google')
        cards = self.quoted_cards(1)
        jev, wire = self.sizes(cards)
        client.set_mode(self.state, 'shadow', provider='typesafe')
        self.limit((jev + wire) // 2)
        fake = Fake(); fake.reply = lambda body: dict(answers={n: dict(gemini_answer(q), probabilities={'0': 0.05, '1': 0.08, '2': 0.87})
                                                               for n, q in body['questions'].items()})
        self.assertFalse(self.evaluate(candidates=cards, transport=fake)['degraded'])
        self.assertEqual(len(fake.calls), 1)

    def test_packages_are_planned_on_the_google_body(self):
        client.set_mode(self.state, 'shadow', provider='google')
        cards = self.quoted_cards(2)
        jev, wire = self.sizes(cards)
        single = max(self.sizes([card])[1] for card in cards)
        budget = max(jev, single)
        self.assertLess(budget, wire)  # one request by Jev's count, two by what is sent
        self.limit(budget)
        parts = client.packages(self.state, QUERY, cards)
        self.assertEqual([len(part) for part in parts], [1, 1])
        self.assertTrue(all(self.sizes(part)[1] <= budget for part in parts))


class CalibrationTest(Case):
    """Gemini names no model in its answer: the configured model picks the row, unmeasured ones run as shadow."""

    def test_the_two_measured_rows_are_pinned(self):
        self.assertEqual(client.thresholds('google', V1), dict(gate=0.2, keep=0.4, rescue=0.6, confidence=0.8, verified=True))
        self.assertEqual(client.thresholds('google', V2), dict(gate=0.3, keep=0.4, rescue=0.7, confidence=0.8, verified=True))
        for model in (UNMEASURED, 'gemini-decision-2-preview', None):
            with self.subTest(model=model):
                self.assertFalse(client.thresholds('google', model)['verified'])
        self.assertEqual(sorted(m for (p, m), row in client.THRESHOLDS.items() if p == 'google' and row['verified']), [V1, V2])

    def test_on_applies_for_each_measured_model(self):
        for model in (V1, V2):
            with self.subTest(model=model):
                status = client.set_mode(self.state, 'on', provider='google', laya=dict(model=model))
                self.assertEqual((status['mode'], status['calibration'], status['auto_context_applied']), ('on', 'measured', True))
                self.write(dict(self.saved(), mode='on'))  # a hand-written `on` is kept, too
                self.assertEqual(client.load_config(self.state)['mode'], 'on')
                retrieval = self.evaluate(facets=[model], transport=Fake())
                self.assertEqual((retrieval['mode'], retrieval['calibration']), ('on', 'measured'))
                self.assertNotIn('model_unverified', retrieval['diagnostics'])
                answer = self.evaluate('answer_check', '', self.items(), facets=None, transport=Fake())
                self.assertTrue(answer['confidence_provenance']['used_for_selection'])

    def test_an_unmeasured_model_reads_on_as_shadow_also_from_the_cache(self):
        status = client.set_mode(self.state, 'on', provider='google', laya=dict(model=UNMEASURED))
        self.assertEqual((status['mode'], status['calibration'], status['auto_context_applied']),
                         ('on', 'jev_thresholds_unverified_for_google', False))
        fake = Fake()
        for expected_hit in (False, True):
            with self.subTest(cache_hit=expected_hit):
                result = self.evaluate(transport=fake)
                self.assertEqual(result['cache_hit'], expected_hit)
                self.assertEqual((result['mode'], result['calibration']), ('shadow', 'unverified_for_model'))
                self.assertIn('model_unverified', result['diagnostics'])
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]['body']['model'], UNMEASURED)
        answer = self.evaluate('answer_check', '', self.items(), transport=Fake())
        self.assertFalse(answer['confidence_provenance']['used_for_selection'])

    def test_the_model_alone_separates_cached_answers(self):
        """Every jev.json write changes the policy revision; hold it still so only the model differs."""
        real = client.inspect_config

        def steady(vault, kill=None):
            info = real(vault, kill)
            if info.get('valid'):
                info['policy_revision'] = 'steady'
            return info
        fake = Fake()
        with patch.object(client, 'inspect_config', steady):
            client.set_mode(self.state, 'on', provider='google', laya=dict(model=V1))
            first = self.evaluate(transport=fake)
            client.set_mode(self.state, 'on', laya=dict(model=V2))
            second = self.evaluate(transport=fake)
            client.set_mode(self.state, 'on', laya=dict(model=V1))
            again = self.evaluate(transport=fake)
        self.assertNotEqual(first['request_hash'], second['request_hash'])
        self.assertFalse(second['cache_hit'])
        self.assertEqual([c['body']['model'] for c in fake.calls], [V1, V2])
        self.assertEqual((again['request_hash'], again['cache_hit']), (first['request_hash'], True))


class KeyAndCacheTest(Case):
    def test_missing_key_degrades_without_a_call_and_never_borrows_another_key(self):
        self.environ(TYPESAFE_API_KEY=TS_KEY, OPENROUTER_API_KEY=OR_KEY)
        client.set_mode(self.state, 'shadow', provider='google')
        fake = Fake()
        result = self.evaluate(transport=fake)
        self.assertEqual(result['diagnostics'], ['credentials_missing'])
        self.assertFalse(fake.calls)
        self.assertFalse(client.status(self.state)['key_present'])

    def test_a_cached_answer_is_still_read_after_the_key_is_removed_and_nothing_is_sent(self):
        """Like every provider: a valid cache entry needs no key (no network). A new request does."""
        client.set_mode(self.state, 'shadow', provider='google')
        fake = Fake()
        first = self.evaluate(transport=fake)
        self.environ()
        cached = self.evaluate(transport=fake)
        self.assertEqual((cached['cache_hit'], cached['degraded'], cached['scores']), (True, False, first['scores']))
        fresh = self.evaluate(facets=['another request'], transport=fake)
        self.assertEqual(fresh['diagnostics'], ['credentials_missing'])
        self.assertEqual(len(fake.calls), 1)

    def test_env_file_supplies_the_key_only_for_google(self):
        self.environ()
        env_file = self.root / 'keys.env'
        env_file.write_text('export GEMINI_API_KEY="%s"\n' % GEMINI_KEY, encoding='utf-8')
        self.write(dict(mode='shadow', provider='google', google=dict(model=V2), env_file=str(env_file)))
        fake = Fake()
        self.assertFalse(self.evaluate(transport=fake)['degraded'])
        self.assertEqual(fake.calls[0]['key'], GEMINI_KEY)
        self.write(dict(mode='shadow', provider='typesafe', env_file=str(env_file)))
        self.assertEqual(self.evaluate(transport=Fake())['diagnostics'], ['credentials_missing'])

    def test_the_key_and_note_text_never_reach_log_or_cache_and_the_cache_is_reused(self):
        client.set_mode(self.state, 'shadow', provider='google')
        fake = Fake()
        first = self.evaluate(transport=fake)
        second = self.evaluate(transport=fake)
        self.assertTrue(second['cache_hit'])
        self.assertEqual((len(fake.calls), second['scores']), (1, first['scores']))
        for text in (self.log_text(), self.cache_text()):
            self.assertNotIn(GEMINI_KEY, text)
            self.assertNotIn('MARKERCARD', text)
            self.assertNotIn('MARKERQUERY', text)
        self.assertIn('"provider": "google"', self.log_text())

    def test_log_rows_name_the_configured_model_only_for_google(self):
        self.environ(GEMINI_API_KEY=GEMINI_KEY, TYPESAFE_API_KEY=TS_KEY)
        for model in (V1, V2):
            client.set_mode(self.state, 'shadow', provider='google', laya=dict(model=model))
            self.evaluate(facets=[model], transport=Fake())
        client.set_mode(self.state, 'shadow', provider='typesafe')
        self.evaluate(transport=Fake())
        rows = self.log()
        self.assertEqual([(r['provider'], r.get('configured_model'), r.get('reported_model')) for r in rows],
                         [('google', V1, None), ('google', V2, None), ('typesafe', None, None)])
        self.assertNotIn('configured_model', rows[-1])

    def test_a_cached_answer_is_not_shared_with_another_provider(self):
        self.environ(GEMINI_API_KEY=GEMINI_KEY, OPENROUTER_API_KEY=OR_KEY)
        client.set_mode(self.state, 'shadow', provider='google')
        self.evaluate(transport=Fake())
        client.set_mode(self.state, 'shadow', provider='openrouter')
        routed = Fake()
        routed.reply = lambda body: dict(model='typesafe/jev-1.14-20261014', provider='TypeSafe',
                                         answers={n: dict(gemini_answer(q), probabilities={'0': 0.05, '1': 0.08, '2': 0.87})
                                                  for n, q in body['questions'].items()})
        self.assertFalse(self.evaluate(transport=routed)['cache_hit'])
        self.assertEqual(len(routed.calls), 1)


class _Server:
    """A loopback HTTP server on its own thread; `hits` records the method, path and key header."""

    def __init__(self, case, respond):
        self.hits = []
        hits = self.hits

        class Handler(http.server.BaseHTTPRequestHandler):
            def handle_one(self):
                length = int(self.headers.get('Content-Length') or 0)
                if length:
                    self.rfile.read(length)
                hits.append((self.command, self.path, self.headers.get('x-goog-api-key')))
                respond(self)
            do_GET = do_POST = handle_one

            def log_message(self, *args):
                pass
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)


class WireTest(Case):
    def test_the_real_transport_sends_the_key_in_the_google_header_and_refuses_redirects(self):
        seen = {}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return b'{"answers": {}}'

        class Opener:
            def __init__(self, handlers): self.handlers = handlers
            def open(self, request, timeout):
                seen.update(url=request.full_url, headers=dict(request.header_items()), body=request.data, timeout=timeout)
                return Response()

        def build_opener(*handlers):
            seen['handlers'] = handlers
            return Opener(handlers)

        with patch.object(urllib.request, 'build_opener', build_opener):
            client._google_transport(ENDPOINT, dict(model='gemini-decision-1', input='{}', questions={}), GEMINI_KEY, 2.0)
        self.assertEqual(seen['url'], ENDPOINT)
        headers = {k.lower(): v for k, v in seen['headers'].items()}
        self.assertEqual(headers['x-goog-api-key'], GEMINI_KEY)
        self.assertNotIn('authorization', headers)
        self.assertTrue(any(isinstance(h, client._NoRedirect) for h in seen['handlers']))

    def test_a_real_redirect_is_refused_and_the_key_never_reaches_its_target(self):
        def answer(handler):
            body = b'{"answers": {}}'
            handler.send_response(200); handler.send_header('Content-Length', str(len(body))); handler.end_headers()
            handler.wfile.write(body)
        target = _Server(self, answer)

        def redirect(handler):
            handler.send_response(302); handler.send_header('Location', target.url + '/stolen')
            handler.send_header('Content-Length', '0'); handler.end_headers()
        first = _Server(self, redirect)
        with self.assertRaisesRegex(ValueError, 'redirect_rejected'):
            client._google_transport(first.url + '/v1beta/decisions', dict(model=V2, input='{}', questions={}), GEMINI_KEY, 5.0)
        self.assertEqual(first.hits, [('POST', '/v1beta/decisions', GEMINI_KEY)])
        self.assertEqual(target.hits, [])

    def test_evaluate_without_a_transport_sends_through_the_google_transport(self):
        client.set_mode(self.state, 'shadow', provider='google')
        fake = Fake()

        def typesafe(*args):
            raise AssertionError('typesafe transport used')
        with patch.object(client, '_google_transport', fake), patch.object(client, '_transport', typesafe):
            result = self.evaluate()
        self.assertFalse(result['degraded'], result['diagnostics'])
        self.assertEqual([(c['endpoint'], c['key']) for c in fake.calls], [(ENDPOINT, GEMINI_KEY)])

    def test_base_url_and_typesafe_base_url_never_redirect_google(self):
        self.environ(GEMINI_API_KEY=GEMINI_KEY, TYPESAFE_BASE_URL='https://marker.invalid')
        self.write(dict(mode='shadow', provider='google', google=dict(model=V2), base_url='https://other.invalid'))
        fake = Fake()
        self.evaluate(transport=fake)
        self.assertEqual(fake.calls[0]['endpoint'], ENDPOINT)


class RollbackTest(Case):
    PREVIOUS = set(client.DEFAULTS) | {'env_file', 'laya', 'openrouter'}

    def test_a_google_config_always_carries_a_block_older_releases_reject(self):
        client.set_mode(self.state, 'shadow', provider='google')
        written = self.saved()
        self.assertIn('google', written)
        self.assertTrue(set(written) - self.PREVIOUS)
        self.assertNotIn('model', written)

    def test_bad_blocks_turn_the_advisor_off_before_any_call(self):
        fake = Fake()
        for block in (dict(model='gemini-2.5-pro'), dict(model='typesafe/jev-1.14'), dict(model='gemini-decision-1', url='x'),
                      dict(model=''), [], 'x'):
            with self.subTest(block=block):
                self.write(dict(mode='shadow', provider='google', google=block))
                self.assertFalse(client.inspect_config(self.state)['valid'])
                self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['config_invalid'])
        self.assertFalse(fake.calls)

    def test_a_google_provider_without_its_block_is_refused(self):
        """An older release reads a block-less `provider: google` as typesafe and would send notes to TypeSafe."""
        self.environ(GEMINI_API_KEY=GEMINI_KEY, TYPESAFE_API_KEY=TS_KEY)
        fake = Fake()
        self.write(dict(mode='on', provider='google'))
        self.assertFalse(client.inspect_config(self.state)['valid'])
        self.assertEqual(self.evaluate(transport=fake)['diagnostics'], ['config_invalid'])
        self.assertEqual((client.status(self.state)['mode'], client.status(self.state)['config_valid']), ('off', False))
        self.assertFalse(fake.calls)
        # Choosing google again with the command writes the block and repairs the file.
        client.set_mode(self.state, 'shadow', provider='google')
        self.assertEqual(self.saved()['google'], dict(model=V2))
        self.assertTrue(client.inspect_config(self.state)['valid'])

    def test_switching_back_keeps_the_block_and_restores_jev(self):
        client.set_mode(self.state, 'shadow', provider='google')
        client.set_mode(self.state, 'on', provider='typesafe')
        self.assertEqual(self.saved()['google'], dict(model=V2))
        self.assertEqual(client.load_config(self.state)['model'], 'jev-1.13.0')


class EngineTest(Case):
    """The four advisor paths (auto_context, context --jev, jev-answer, jev-memory) on a real store."""

    def setUp(self):
        super().setUp()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.state = self.store.state_dir
        self.record('pricing', 'Quartz pricing: deploy the yearly plan at ninety dollars.')
        self.deploy = self.record('deploy', 'Quartz deploy steps: push to main, the site server pulls.')
        self.record('rollback', 'Undo a release: revert the previous commit, then deploy again.')

    def record(self, ident, text, **extra):
        path = self.vault / extra.pop('source', ident + '.md')
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=path.relative_to(self.vault).as_posix(),
                                      project='quartz', **extra))

    def scored(self, values, retrieval=None):
        """A Gemini-shaped fake: noul by note title (`topical` by name), one score for every card."""
        def reply(body):
            notes = json.loads(body['input']).get('notes', {})
            answers = {}
            for name, question in body['questions'].items():
                if question['type'] == 'noul':
                    answers[name] = gemini_answer(question, noul=values.get(notes.get(name, {}).get('title', name), 0.9))
                elif question['type'] == 'score':
                    answers[name] = gemini_answer(question, score=1.8 if retrieval is None else retrieval)
                else:
                    answers[name] = gemini_answer(question)
            return dict(answers=answers, usage=dict(total_input_tokens=200, total_output_tokens=0))
        fake = Fake(); fake.reply = reply
        return fake

    @staticmethod
    def ids(context):
        return [r['id'] for r in context['records']]

    def local(self, query):
        return self.store.retrieve(query, project='quartz', audience='internal', statuses=None, limit=5, budget_chars=8000)

    def claim(self):
        note = self.deploy
        return dict(text='Quartz deploys by pushing to main.', citations=[dict(
            record_id=note['id'], source_sha256=note['source_sha256'], quote=note['text'][:20])])

    def proposal(self):
        note = self.deploy
        return dict(status='proposed', project='quartz', claim='Quartz deploys by pushing to main.', prior_record_ids=[],
                    evidence=[dict(record_id=note['id'], source_sha256=note['source_sha256'], quote=note['text'][:20])])

    def test_auto_context_in_shadow_keeps_the_local_context(self):
        client.set_mode(self.state, 'shadow', provider='google', enable=['auto_context'])
        query = 'how do we deploy the quartz site'
        local = self.store.context_for('claude', query, strict=True)
        fake = self.scored(dict(pricing=0.05, deploy=0.95, rollback=0.9))
        delivered = advisor.auto_context(self.store, 'claude', query, local, budget_chars=6000, transport=fake)
        self.assertEqual(delivered, local)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]['endpoint'], ENDPOINT)

    def test_auto_context_on_applies_only_a_measured_model(self):
        query = 'how do we deploy the quartz site'
        local = self.store.context_for('claude', query, strict=True)
        self.assertIn('pricing', self.ids(local))
        fake = self.scored(dict(pricing=0.05, deploy=0.95, rollback=0.9))
        client.set_mode(self.state, 'on', provider='google', enable=['auto_context'], laya=dict(model=UNMEASURED))
        self.assertEqual(advisor.auto_context(self.store, 'claude', query, local, budget_chars=6000, transport=fake), local)
        client.set_mode(self.state, 'on', laya=dict(model=V2))
        delivered = advisor.auto_context(self.store, 'claude', query, local, budget_chars=6000, transport=fake)
        self.assertNotIn('pricing', self.ids(delivered))
        self.assertIn('deploy', self.ids(delivered))
        self.assertEqual([c['body']['model'] for c in fake.calls], [UNMEASURED, V2])

    def test_v1_and_v2_thresholds_decide_differently_on_the_same_answers(self):
        """0.25 on the topic gate passes v1 (0.20), not v2 (0.30); 0.65 rescues under v1 (0.60), not v2 (0.70)."""
        gate_query, rescue_query = 'how do we deploy the quartz site', 'how should we deploy the quartz site today'
        outcome = {}
        for model in (V1, V2):
            client.set_mode(self.state, 'on', provider='google', enable=['auto_context'], laya=dict(model=model))
            gate = self.scored(dict(topical=0.25, pricing=0.95, deploy=0.95, rollback=0.95))
            rescue = self.scored(dict(topical=0.9, pricing=0.95, deploy=0.95, rollback=0.65))
            outcome[model] = [self.ids(advisor.auto_context(self.store, 'claude', query,
                                                            self.store.context_for('claude', query, strict=True),
                                                            budget_chars=6000, transport=fake))
                              for query, fake in ((gate_query, gate), (rescue_query, rescue))]
            self.assertEqual((len(gate.calls), len(rescue.calls)), (1, 1))
        local_rescue = self.ids(self.store.context_for('claude', rescue_query, strict=True))
        self.assertIn('deploy', outcome[V1][0])
        self.assertEqual(outcome[V2][0], [])  # v2's gate held: the vague-topic result empties the context
        self.assertIn('rollback', outcome[V1][1])
        self.assertEqual(outcome[V2][1], local_rescue)
        self.assertNotIn('rollback', outcome[V2][1])

    def test_context_answer_and_memory_apply_a_measured_model(self):
        client.set_mode(self.state, 'on', provider='google')
        query = 'quartz deploy steps'
        local = self.local(query)
        fake = self.scored({}, retrieval=0.0)  # scores that drop every remote card when applied
        advised = advisor.advise_context(self.store, query, project='quartz', transport=fake)
        self.assertEqual((advised['jev']['mode'], advised['jev']['calibration'], advised['jev']['degraded']), ('on', 'measured', False))
        self.assertTrue(self.ids(local))
        self.assertNotEqual(self.ids(advised), self.ids(local))
        verdict = advisor.verify_answer(self.store, [self.claim()], project='quartz', transport=fake)
        self.assertEqual(verdict['claims'][0]['verdict'], 'supported')
        self.assertNotIn('calibration', verdict)
        memory = assess_memory(self.store, self.proposal(), project='quartz', transport=fake)
        self.assertEqual((memory['jev']['mode'], memory['dimensions']['support']['choice']), ('on', 'supports'))
        self.assertNotIn('shadow_not_applied', memory['diagnostics'])
        self.assertEqual({(c['endpoint'], c['key'], c['body']['model']) for c in fake.calls}, {(ENDPOINT, GEMINI_KEY, V2)})

    def test_context_answer_and_memory_never_apply_an_unmeasured_model_also_from_the_cache(self):
        client.set_mode(self.state, 'on', provider='google', laya=dict(model=UNMEASURED))
        query = 'quartz deploy steps'
        local = self.local(query)
        fake = self.scored({}, retrieval=0.0)
        for cached in (False, True):
            with self.subTest(cached=cached):
                advised = advisor.advise_context(self.store, query, project='quartz', transport=fake)
                self.assertEqual((advised['jev']['mode'], advised['jev']['calibration'], advised['jev']['cache_hit']),
                                 ('shadow', 'unverified_for_model', cached))
                self.assertEqual(self.ids(advised), self.ids(local))
                verdict = advisor.verify_answer(self.store, [self.claim()], project='quartz', transport=fake)
                self.assertEqual((verdict['claims'][0]['verdict'], verdict['claims'][0]['diagnostics'], verdict['calibration']),
                                 ('uncertain', ['semantic_shadow'], 'unverified_for_model'))
                memory = assess_memory(self.store, self.proposal(), project='quartz', transport=fake)
                self.assertEqual((memory['route'], memory['diagnostics'], memory['calibration'], memory['jev']['cache_hit']),
                                 ('local_source_review', ['shadow_not_applied'], 'unverified_for_model', cached))
        self.assertEqual(len(fake.calls), 3)

    def test_a_split_pool_follows_the_configured_model(self):
        query = 'quartz deploy steps'
        local = self.local(query)
        split = lambda vault, query, cards, **kw: [cards[:1], cards[1:]]
        for model, applied in ((UNMEASURED, False), (V2, True)):
            with self.subTest(model=model):
                client.set_mode(self.state, 'on', provider='google', laya=dict(model=model))
                fake = self.scored({}, retrieval=0.0)
                with patch.object(client, 'packages', split):
                    advised = advisor.advise_context(self.store, query, project='quartz', transport=fake)
                self.assertEqual((len(fake.calls), advised['jev']['packages'], advised['jev']['degraded']), (2, 2, False))
                self.assertEqual(advised['jev']['mode'], 'on' if applied else 'shadow')
                self.assertEqual(self.ids(advised) == self.ids(local), not applied)

    def test_private_local_only_daily_policy_and_secrets_never_reach_google(self):
        self.record('localonly', 'Quartz deploy MARKERLOCALONLY host list.', remote_allowed=False)
        self.record('sensitive', 'Quartz deploy MARKERSENSITIVE token rotation.', sensitivity='sensitive')
        self.record('hidden', 'Quartz deploy MARKERPRIVATE credentials.', visibility='private')
        self.record('journal', 'Today we tried to deploy MARKERDAILY twice.', source='daily/2026-01-01.md')
        self.record('runbook', 'Quartz deploy MARKERPOLICY runbook for the site.', source='kasa/runbook.md')
        self.record('farsecret', 'MARKERFARSECRET Quartz deploy site notes. ' + 'dolgu ' * 300 + SECRET)
        policy = self.vault / '.beyin-remote.json'
        policy.write_text(json.dumps({'local_only_folders': ['kasa']}), encoding='utf-8')
        client.set_mode(self.state, 'shadow', provider='google', enable=['auto_context'])
        fake = self.scored({})
        query = 'how do we deploy the quartz site'
        advisor.auto_context(self.store, 'claude', query, self.store.context_for('claude', query, strict=True),
                             budget_chars=6000, transport=fake)
        automatic = len(fake.calls)
        self.assertGreaterEqual(automatic, 1)
        advisor.advise_context(self.store, query, project='quartz', transport=fake)
        self.assertGreater(len(fake.calls), automatic)
        text = lambda calls: ' '.join(c['body']['input'] + json.dumps(c['body']['questions'], ensure_ascii=False) for c in calls)
        sent = text(fake.calls)
        for marker in ('MARKERLOCALONLY', 'MARKERSENSITIVE', 'MARKERPRIVATE', 'MARKERPOLICY', 'MARKERFARSECRET', SECRET):
            self.assertNotIn(marker, sent)
        # daily/ session notes stay out of the per-turn auto_context pool (JEV.md, auto_context).
        self.assertNotIn('MARKERDAILY', text(fake.calls[:automatic]))
        self.assertIn('push to main', sent)  # the permitted note does go: the gates did not stop every call
        self.assertEqual({(c['endpoint'], c['key']) for c in fake.calls}, {(ENDPOINT, GEMINI_KEY)})
        calls = len(fake.calls)
        leaking = query + ' ' + SECRET
        advisor.auto_context(self.store, 'claude', leaking, self.store.context_for('claude', leaking, strict=True),
                             budget_chars=6000, transport=fake)
        advisor.advise_context(self.store, leaking, project='quartz', transport=fake)
        self.assertEqual(len(fake.calls), calls)
        policy.write_text('{', encoding='utf-8')  # an unusable policy: no remote request at all
        other = 'which steps deploy the quartz site'
        advisor.auto_context(self.store, 'claude', other, self.store.context_for('claude', other, strict=True),
                             budget_chars=6000, transport=fake)
        self.assertEqual(advisor.advise_context(self.store, other, project='quartz', transport=fake)['jev']['diagnostics'],
                         ['remote_policy_invalid'])
        self.assertEqual(advisor.verify_answer(self.store, [self.claim()], project='quartz', transport=fake)['claims'][0]['diagnostics'],
                         ['remote_policy_invalid'])
        self.assertEqual(len(fake.calls), calls)


def load_module(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


class CommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')

    def cli(self, *arguments, **keys):
        return run_python(CLI, ['--vault', self.vault, '--state', self.state, 'jev', *arguments], ROOT, dict(self.env, **keys))

    def ok(self, *arguments, **keys):
        result = self.cli(*arguments, **keys)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(GEMINI_KEY.encode(), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_the_argument_parser_mirrors_the_client(self):
        cli = load_module('v3_jev_google_cli', CLI)
        self.assertEqual(cli.JEV_PROVIDERS, client.PROVIDERS)
        self.assertIn('google', cli.JEV_PROVIDERS)
        self.assertEqual(cli.GOOGLE_MODEL.pattern, client.GOOGLE_MODEL.pattern)

    def test_on_with_the_default_and_a_pinned_measured_model(self):
        shadow = self.ok('shadow', '--provider', 'google', GEMINI_API_KEY=GEMINI_KEY)
        self.assertEqual((shadow['mode'], shadow['provider'], shadow['calibration']), ('shadow', 'google', 'measured'))
        self.assertIn('generativelanguage.googleapis.com', shadow['provider_notice'])
        on = self.ok('on', '--provider', 'google', GEMINI_API_KEY=GEMINI_KEY)
        self.assertEqual((on['mode'], on['google']['model'], on['calibration']), ('on', V2, 'measured'))
        self.assertIn('measured on ' + V2, on['calibration_notice'])
        pinned = self.ok('on', '--provider', 'google', '--model', V1, GEMINI_API_KEY=GEMINI_KEY)
        self.assertEqual((pinned['google']['model'], pinned['calibration']), (V1, 'measured'))
        entry = load_module('v3_jev_google_entry', ENTRY)
        human = entry.human_result(pinned, 'jev')
        self.assertIn('Saglayici: google (Gemini Decisions API, v1beta; model ' + V1 + ')', human)
        self.assertIn('esikler ' + V1 + ' uzerinde olculdu', human)
        self.assertTrue(human.isascii())

    def test_an_unmeasured_model_is_saved_but_named_and_a_foreign_model_is_refused(self):
        unmeasured = self.ok('on', '--provider', 'google', '--model', UNMEASURED, GEMINI_API_KEY=GEMINI_KEY)
        self.assertEqual((unmeasured['calibration'], unmeasured['auto_context_applied']),
                         ('jev_thresholds_unverified_for_google', False))
        self.assertIn(V1 + ', ' + V2, unmeasured['calibration_notice'])
        human = load_module('v3_jev_google_entry', ENTRY).human_result(unmeasured, 'jev')
        self.assertIn('Google modeli ' + UNMEASURED + ' olculmedi', human)
        foreign = self.cli('on', '--provider', 'google', '--model', 'gemini-2.5-pro', GEMINI_API_KEY=GEMINI_KEY)
        self.assertEqual(foreign.returncode, 2)
        laya_name = self.cli('on', '--provider', 'google', '--model', 'multilingual', GEMINI_API_KEY=GEMINI_KEY)
        self.assertEqual(laya_name.returncode, 1)
        self.assertEqual(json.loads(laya_name.stderr)['message'], 'google_model_invalid')
        self.assertEqual(json.loads((self.state / 'jev.json').read_text(encoding='utf-8'))['google'], dict(model=UNMEASURED))

    def test_missing_key_is_named(self):
        result = json.loads(self.cli('shadow', '--provider', 'google').stdout)
        self.assertEqual(result['warning'], 'GEMINI_API_KEY is not set; calls degrade to local results.')


if __name__ == '__main__':
    unittest.main()
