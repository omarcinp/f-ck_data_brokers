"""Espejito's private addresses (mirrorhub.py), against a stand-in for its app API: nothing leaves the computer."""

import contextlib
import io
import json
import os
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from fuck_data_brokers import cli, cloudmail, errors, inbound, mailapi, mailsettings, mirrorhub, person, prompts, records, storage, tracker, vault

from .support import FdbCase

HOST = 'espejito.example.com'
LINK = 'https://' + HOST + '/login?code=Abc123_one-time'


class Espejito:
    """The app's mail API as mirror-hub's brain answers it (brain/mirror_brain/mail_api.py), kept in memory."""

    def __init__(self, real_email='avery@example.com', sending=True):
        self.real_email, self.sending = real_email, sending
        self.aliases, self.sent, self.mail, self.calls, self.daily_limit, self.off, self.logged_out = {}, [], [], [], None, set(), False

    def request(self, host, path, headers, body=None, expect=(200,), raw=False, limit=0):
        assert host == HOST and path.startswith('/app/api/'), (host, path)
        data = json.loads(body) if body else None
        self.calls.append((path, headers.get('Authorization'), data))
        path = path[len('/app/api'):]
        if path == '/login':
            if data['code'] != 'Abc123_one-time':
                raise mailapi.Rejected(host, 410, b'{"error": "ese c\\u00f3digo ya no sirve"}')
            return {'token': 'device-token', 'person': 'avery', 'name': 'Avery'}
        if headers.get('Authorization') != 'Bearer device-token':
            raise mailapi.Rejected(host, 401, b'{"error": "inicia sesi\\u00f3n otra vez"}')
        if path == '/logout':
            self.logged_out = True
            return {'ok': True}
        if path == '/mail':
            return {'domain': HOST, 'ready': True, 'sending': self.sending, 'real_email': self.real_email, 'aliases': []}
        if path == '/mail/aliases':
            address = self.aliases.get(data['ref'], {}).get('address') or 'rio-jade-%d@%s' % (100 + len(self.aliases), HOST)
            known = self.aliases.get(data['ref'], {}).get('recipients', [])
            self.aliases[data['ref']] = dict(data, address=address, recipients=known + [r for r in data['recipients'] if r not in known])
            return {'address': address, 'purpose': data['purpose'], 'ref': data['ref']}
        if path == '/mail/send':
            alias = next((a for a in self.aliases.values() if a['address'] == data['from']), None)
            if alias is not None and alias['address'] in self.off:
                raise mailapi.Rejected(host, 403, b'{"error": "esa direcci\\u00f3n est\\u00e1 apagada"}')
            if alias is None or data['to'] not in alias['recipients']:
                raise mailapi.Rejected(host, 403, b'{"error": "esa direcci\\u00f3n solo le escribe a su broker"}')
            if self.daily_limit is not None and len(self.sent) >= self.daily_limit:
                raise mailapi.Rejected(host, 403, b'{"error": "ya se enviaron 200 correos hoy; sigue ma\\u00f1ana"}')
            self.sent.append(data)
            return {'message_id': '<cf-%d@%s>' % (len(self.sent), HOST), 'from': data['from']}
        if path.startswith('/mail/recent?'):
            after = int(parse_qs(urlsplit(path).query)['after'][0])
            return {'messages': [{k: v for k, v in m.items() if k != 'raw'} for m in self.mail if m['id'] > after][:3]}  # pages of 3
        if path.startswith('/mail/messages/') and path.endswith('/raw'):
            return next(m['raw'] for m in self.mail if '/%d/' % m['id'] in path)
        raise AssertionError(path)

    def arrive(self, ref, sender, subject, text, leak=False, at=1_900_000_000):
        alias = self.aliases[ref]
        raw = ('From: %s\r\nTo: %s\r\nSubject: %s\r\nMessage-ID: <m%d@x>\r\n\r\n%s' % (sender, alias['address'], subject, len(self.mail), text)).encode()
        self.mail.append({'id': len(self.mail) + 1, 'alias': alias['address'], 'ref': ref, 'at': at, 'from': sender,
                          'from_domain': sender.rpartition('@')[2].strip('>'), 'subject': subject, 'message_id': '<m%d@x>' % len(self.mail),
                          'kind': 'otro', 'has_raw': True, 'leak': leak, 'raw': raw})


class MirrorhubTests(FdbCase):
    def setUp(self):
        super().setUp()
        self.person()
        storage.save(self.state)
        self.espejito = Espejito()
        api = mock.patch.object(mailapi, 'request', side_effect=self.espejito.request)
        api.start()
        self.addCleanup(api.stop)
        self.keychain = {}

        def access(settings, action='read', value=''):
            key = json.dumps(settings, sort_keys=True)
            if action == 'save':
                self.keychain[key] = value
            elif action == 'clear':
                self.keychain.pop(key, None)
            return self.keychain.get(key, '')

        keychain = mock.patch.object(vault, 'access', side_effect=access)
        keychain.start()
        self.addCleanup(keychain.stop)
        sleep = mock.patch('time.sleep')
        sleep.start()
        self.addCleanup(sleep.stop)

    def setup_mail(self, link=LINK):
        with mock.patch.object(prompts, 'ask', return_value=link), contextlib.redirect_stdout(io.StringIO()) as shown:
            code = cli.main(['setup', '--mail', 'mirrorhub'])
        self.state = storage.load()
        return code, shown.getvalue()

    def test_signing_in_saves_only_the_device_token_in_the_password_manager(self):
        code, shown = self.setup_mail()
        self.assertEqual(code, 0)
        self.assertIn('Signed in to Espejito', shown)
        settings = mailsettings.load()
        self.assertEqual(settings, {'transport': 'mirrorhub', 'email': 'avery@example.com', 'host': HOST, 'remember': True})
        self.assertEqual(list(self.keychain.values()), ['device-token'])
        self.assertEqual(self.state['profile']['alias_service'], 'mirrorhub')
        self.assertEqual(self.espejito.calls[0], ('/app/api/login', None, {'code': 'Abc123_one-time', 'name': mirrorhub.DEVICE_NAME}))
        for place in (shown, json.dumps(self.state), Path(self.folder.name, 'mail.json').read_text()):
            self.assertNotIn('device-token', place)
        # Its details again (issue #52 path): the choice of addresses stays with the mail settings.
        person.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'california')
        self.assertEqual(self.state['profile']['alias_service'], 'mirrorhub')
        with mock.patch.object(prompts, 'ask', return_value='x'), contextlib.redirect_stdout(io.StringIO()):
            cli.main(['setup', '--mail', 'clear'])
        self.assertNotIn('alias_service', storage.load()['profile'])

    def test_links_and_mailboxes_that_do_not_fit_are_refused(self):
        for link in ('http://' + HOST + '/login?code=Abc123_one-time', 'https://' + HOST + ':8443/login?code=Abc123_one-time', 'https://' + HOST + '/login'):
            code, shown = self.setup_mail(link)
            self.assertNotIn('Signed in', shown)
        self.assertEqual(self.espejito.calls, [])
        self.espejito.real_email = 'someone.else@example.com'
        code, shown = self.setup_mail()
        self.assertIn('does not match', shown)
        self.assertEqual(mailsettings.load(), {})
        self.assertTrue(self.espejito.logged_out)  # the link is used up: the device it made is signed out again

    def test_each_broker_gets_its_own_address_once_and_letters_go_from_it(self):
        self.setup_mail()
        letters = tracker.prepare(self.state, 2)
        made = self.espejito.aliases
        self.assertEqual(sorted(made), sorted(l['broker'] for l in letters))
        first = self.state['brokers'][letters[0]['broker']]
        ask = made[letters[0]['broker']]
        self.assertEqual((ask['purpose'], ask['site'], ask['recipients']), ('data_broker', 'example.com', [first['email']]))  # its registrable domain
        self.assertIn('example.com', ask['allowed'])
        self.assertTrue(first['alias'].endswith('@' + HOST))
        self.assertIn(first['alias'], letters[0]['body'])  # the letter says it is written from that address
        self.assertIn('avery@example.com', letters[0]['body'])  # and finds them by the one brokers know
        self.assertEqual(tracker.send_all(self.state), [l['ref'] for l in letters])
        sent = self.espejito.sent
        self.assertEqual([(s['from'], s['to']) for s in sent], [(self.state['brokers'][l['broker']]['alias'], self.state['brokers'][l['broker']]['email']) for l in letters])
        self.assertIn(letters[0]['ref'], sent[0]['subject'])
        self.assertEqual(self.state['requests'][letters[0]['ref']]['sent_ids'], ['<cf-1@' + HOST + '>'])  # Cloudflare's ID, for bounces
        asked = len([c for c in self.espejito.calls if c[0] == '/app/api/mail/aliases'])
        tracker.aliases(self.state, self.state['profile'], [l['broker'] for l in letters])  # they have theirs: nothing asked
        self.assertEqual(len([c for c in self.espejito.calls if c[0] == '/app/api/mail/aliases']), asked)

    def test_letters_written_before_get_their_address_when_sent(self):
        letter = tracker.prepare(self.state, 1)[0]
        self.assertNotIn('rio-jade', letter['body'])
        storage.save(self.state)
        self.setup_mail()
        self.assertEqual(tracker.send_all(self.state), [letter['ref']])
        alias = self.state['brokers'][letter['broker']]['alias']
        self.assertEqual(self.espejito.sent[0]['from'], alias)
        self.assertIn(alias, self.espejito.sent[0]['text'])

    def test_a_refused_or_full_day_stops_without_losing_a_letter(self):
        self.setup_mail()
        letters = tracker.prepare(self.state, 3)
        self.espejito.daily_limit = 1
        with self.assertRaises(errors.Oops) as caught:
            tracker.send_all(self.state)
        self.assertIn('1 recorded before stopping', str(caught.exception))
        self.assertIn('tomorrow', str(caught.exception))
        self.assertEqual(len(records.unsent(self.state)), 2)
        self.assertEqual(self.state['requests'][letters[0]['ref']]['state'], 'sent')
        self.espejito.sending = False
        with self.assertRaises(errors.Oops) as caught:
            tracker.send_all(self.state)
        self.assertIn('cannot send yet', str(caught.exception))

    def test_replies_are_read_and_leaks_are_listed_once(self):
        self.setup_mail()
        letter = tracker.prepare(self.state, 1)[0]
        tracker.send_all(self.state)
        key, broker = letter['broker'], self.state['brokers'][letter['broker']]
        self.espejito.arrive(key, broker['email'], 'Re: ' + letter['subject'], 'We have deleted your record.')
        self.espejito.arrive(key, 'Deals <hello@people-finder.example>', 'Is this you?', 'We found your profile.', leak=True)
        found = inbound.inbox(self.state)
        self.assertEqual([f['kind'] for f in found], ['done', 'leak'])
        self.assertIn('people-finder.example', found[1]['meaning'])
        self.assertIn(broker['name'], found[1]['meaning'])
        self.assertEqual(found[1]['ref'], letter['ref'])
        self.assertEqual(inbound.inbox(self.state), [])  # each once

    def test_a_sister_company_answering_the_request_is_a_reply_not_a_leak(self):
        self.setup_mail()
        letter = tracker.prepare(self.state, 1)[0]
        tracker.send_all(self.state)
        key = letter['broker']
        for n in range(4):  # more than a page of auto-replies first
            self.espejito.arrive(key, 'Bot <noreply@' + self.state['brokers'][key]['email'].rpartition('@')[2] + '>', 'Ticket %d' % n, 'Received.')
        self.espejito.arrive(key, 'Privacy <privacy@parent-group.example>', 'Re: ' + letter['subject'], 'We have deleted your record.', leak=True)
        found = inbound.inbox(self.state)
        self.assertEqual(len(found), 5)  # past Espejito's page
        self.assertNotIn('leak', [f['kind'] for f in found])  # it names the request: shown as a reply to read, not a leak
        self.assertEqual(found[-1]['kind'], 'stranger')
        self.assertIn('parent-group.example', found[-1]['meaning'])

    def test_one_refused_letter_never_holds_up_the_rest(self):
        self.setup_mail()
        letters = tracker.prepare(self.state, 3)
        first = self.state['brokers'][letters[0]['broker']]
        self.espejito.off.add(first['alias'])  # turned off in the app
        done = tracker.send_all(self.state)
        self.assertEqual(done[1:], [l['ref'] for l in letters[1:]])
        self.assertIn('not sent', done[0])
        self.assertIn('off in Espejito', done[0])
        self.assertEqual([r['ref'] for r in records.unsent(self.state)], [letters[0]['ref']])  # still queued

    def test_a_broker_that_moves_its_address_is_asked_for_again(self):
        self.setup_mail()
        letter = tracker.prepare(self.state, 1)[0]
        broker = self.state['brokers'][letter['broker']]
        alias = broker['alias']
        broker['email'] = 'privacy@new-home.example'
        for request in self.state['requests'].values():
            request['to'] = broker['email']
        tracker.aliases(self.state, self.state['profile'], [letter['broker']])
        self.assertEqual(broker['alias'], alias)  # the same address
        self.assertIn('privacy@new-home.example', self.espejito.aliases[letter['broker']]['recipients'])

    def test_a_follow_up_to_a_letter_sent_before_says_where_it_came_from(self):
        request = {'ref': 'req-1', 'sent_at': 1, 'sent_from': 'avery@example.com'}
        item = {'label': 'reminder', 'sender': 'rio-jade-100@' + HOST, 'body': 'Reminder.'}
        moved = tracker.moved(self.state['profile'], request, item)
        self.assertTrue(moved['body'].startswith('My request req-1 was sent from avery@example.com.'))
        self.assertTrue(moved['body'].endswith('Reminder.'))
        self.assertEqual(tracker.moved(self.state['profile'], {**request, 'sent_from': item['sender']}, item), item)
        self.assertEqual(tracker.moved(self.state['profile'], request, {**item, 'label': 'request'})['body'], 'Reminder.')
        legacy = {'ref': 'req-1', 'sent_at': 1}  # sent before it was recorded (from an alias domain, maybe): no guess
        self.assertEqual(tracker.moved(self.state['profile'], legacy, item), item)

    def test_a_broker_writing_to_another_brokers_address_is_a_leak_even_with_a_request_of_its_own(self):
        self.setup_mail()
        letters = tracker.prepare(self.state, 2)
        tracker.send_all(self.state)
        seller, buyer = (self.state['brokers'][l['broker']] for l in letters)
        self.espejito.arrive(letters[0]['broker'], buyer['email'], 'Special offer', 'We now have your file.', leak=True)
        found = inbound.inbox(self.state)
        self.assertEqual([f['kind'] for f in found], ['leak'])
        self.assertIn(seller['name'], found[0]['meaning'])

    def test_a_broker_on_a_shared_mail_service_is_filed_under_a_name_of_its_own(self):
        broker = {'name': 'Titan Locators', 'email': 'someone@gmail.com', 'website': '', 'rights_url': ''}
        self.assertEqual(mirrorhub.site_for('tx-titan-locators', broker), 'tx-titan-locators.invalid')
        self.assertEqual(mirrorhub.site_for('x', {'email': 'privacy@acme-privacy.example', 'website': 'https://www.acme.com/about'}), 'acme.com')

    def test_without_espejito_nothing_changes(self):
        letter = tracker.prepare(self.state, 1)[0]
        self.assertEqual(self.espejito.calls, [])
        self.assertEqual(person.for_broker(self.state['profile'], {**self.state['brokers'][letter['broker']], 'alias': 'x@' + HOST})['email'], 'avery@example.com')
        with mock.patch.dict(os.environ, {'FDB_MIRRORHUB_ACCESS_TOKEN': 'device-token'}):
            client = cloudmail.connect({'transport': 'mirrorhub', 'email': 'avery@example.com', 'host': HOST})
        self.assertEqual(client.domain, HOST)
