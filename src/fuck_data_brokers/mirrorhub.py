"""Espejito's private addresses (mirror-hub): each broker is written from an address of its own, made for it alone.

Espejito (a home assistant from mirror-hub) keeps a private mailbox for each member. Signed in to its app
with a device of its own, this tool asks it for one address per broker (`ref` is the broker's key here, so the same
broker always gets the same address), sends each broker's letters from that address through the app, and reads the
replies there. Espejito lets an address write only to its own broker. Mail to it from anyone but that broker, or
the privacy platform it answers through, is a leak: the broker shared or sold the address, and Espejito keeps that
email whole as evidence. "inbox" lists those leaks too.

The sign-in is a one-time link Espejito gives ("dame un código para una app nueva"); it is exchanged for the device's
token, which is kept in your system password manager like any other saved mail credential."""

import json
import re
from urllib.parse import quote, urlencode, urlsplit

from . import addresses, errors, mailapi, prompts, registry, storage

EXAMPLE_HOST = 'espejito.example.com'
# The app's public address: its proxy serves the brain's /app/ at the root (/api/... reaches /app/api/...).
API = '/api'
PURPOSE = 'data_broker'
DEVICE_NAME = 'f*ck data brokers'


def host_of(link):
    """The app's host from a sign-in link or a bare name. Only HTTPS, and only a plain host name."""
    text = str(link or '').strip()
    found = urlsplit(text if '://' in text else 'https://' + text)
    host = (found.hostname or '').lower()
    if found.scheme != 'https' or found.port or found.username or not re.fullmatch(r'([a-z0-9-]+\.)+[a-z]{2,}', host):
        raise errors.Oops('Paste the https sign-in link Espejito gave you, such as https://' + EXAMPLE_HOST + '/login?code=...')
    return host


def code_of(link):
    text = str(link or '').strip()
    found = re.search(r'[?&]code=([A-Za-z0-9_-]+)', text)
    code = found.group(1) if found else text if re.fullmatch(r'[A-Za-z0-9_-]{6,}', text) else ''
    if not code:
        raise errors.Oops('That sign-in link has no code. Ask Espejito for a new one.')
    return code


def call(host, path, token=None, body=None, expect=(200,), raw=False, limit=1024 * 1024):
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body).encode()
    try:
        return mailapi.request(host, API + path, headers, data, expect=expect, raw=raw, limit=limit)
    except mailapi.Rejected as problem:
        said = problem.code  # Espejito's {"error": "..."}, in its own words
        reason = ' Espejito said: ' + addresses.printable(said)[:200] if said else ''
        if problem.status == 401:
            raise errors.Oops('Espejito no longer accepts this device. Run setup --mail mirrorhub again with a new sign-in link.' + reason) from None
        raise Refused(problem.status, said, 'Espejito refused (HTTP ' + str(problem.status) + ').' + reason) from None


class Refused(errors.Oops):
    def __init__(self, status, said, text):
        self.status, self.said = status, said
        super().__init__(text)


def login(host, code):
    answer = call(host, '/login', body={'code': code, 'name': DEVICE_NAME})
    token = answer.get('token')
    if not isinstance(token, str) or not token:
        raise errors.Oops('Espejito did not give this device a token. Ask it for a new sign-in link.')
    return token


def logout(host, token):
    """Signs this device out again (setup found the wrong mailbox): the token works for nothing after it."""
    try:
        call(host, '/logout', token, body={})
    except errors.Oops:
        pass


def authorize(settings, refresh=None):
    """The device token. Saved, it is used as it is (it does not expire); otherwise a one-time link is exchanged."""
    if refresh:
        return {'access_token': refresh}
    link = prompts.ask('Sign-in link from Espejito (ask it for a code for a new app)')
    if host_of(link) != settings['host']:
        raise errors.Oops('That link is for ' + host_of(link) + ', not ' + settings['host'] + '.')
    token = login(settings['host'], code_of(link))
    return {'access_token': token, 'refresh_token': token}


def site_for(key, broker):
    """The site Espejito files the address under: the broker's own domain, or a name of its own when all the broker
    shows is an address on a shared mail service (that domain must never become its whitelist)."""
    own = sorted(registry.domains(broker))
    website = sorted(registry.domains({'website': broker.get('website')}))
    if website:
        return website[0]
    if own:
        return own[0]
    return re.sub(r'[^a-z0-9-]+', '-', key.lower()).strip('-')[:50] + '.invalid'


class MirrorHub:
    """One member's private mailbox in Espejito, through the app's API with this device's token."""

    def __init__(self, token, settings):
        self.host, self.token = settings['host'], token
        about = call(self.host, '/mail', self.token)
        if not isinstance(about.get('domain'), str) or not about['domain']:
            raise errors.Oops('Espejito has no private mailbox on this server.')
        self.domain, self.sending = about['domain'].lower(), bool(about.get('sending'))
        self.address = about.get('real_email') or ''
        if not self.address:
            raise errors.Oops('Espejito does not know your real email yet. Set it in the app (Correos), then run this again.')

    def alias(self, key, broker):
        """The broker's own address (the same one every time for the same key)."""
        recipients = [broker['email']] if addresses.clean_email(broker.get('email')) else []
        made = call(self.host, '/mail/aliases', self.token, body={
            'site': site_for(key, broker), 'purpose': PURPOSE, 'ref': key, 'label': str(broker.get('name', ''))[:60],
            'allowed': sorted(registry.domains(broker))[:20], 'recipients': recipients})
        address = made.get('address')
        if not isinstance(address, str) or not address.lower().endswith('@' + self.domain):
            raise errors.Oops('Espejito gave an address that is not on its own domain. Nothing was written.')
        broker['alias_to'] = broker.get('email', '')  # it may write there: asked again if the broker moves
        return address.lower()

    def send(self, message):
        """Sends one letter from its broker's address; returns the ID Cloudflare gave it."""
        if not self.sending:
            raise errors.Oops('Espejito cannot send yet: its sending is not set up (MAIL_SEND_URL, docs/mail.md in mirror-hub).')
        body = message.get_body(('plain',))
        fields = {'from': addresses.sender(message['From']), 'to': str(message['To']), 'subject': str(message['Subject']),
                  'text': body.get_content() if body is not None else ''}
        for name, key in (('In-Reply-To', 'in_reply_to'), ('References', 'references')):
            if message[name]:
                fields[key] = ' '.join(str(message[name]).split())
        try:
            answer = call(self.host, '/mail/send', self.token, body=fields)
        except Refused as problem:
            if problem.status == 403 and 'ya envió' in problem.said:  # this address's day: the others may still go
                raise errors.LetterRefused('its address has sent all it may today; it goes next time') from None
            if problem.status == 403 and 'hoy' in problem.said:
                raise errors.Oops('Espejito has sent all it may today. Run "send" again tomorrow; nothing will be sent twice.') from None
            if problem.status == 403 and 'apagada' in problem.said:
                raise errors.LetterRefused('its address is off in Espejito; turn it on in the app (Correos) to send it') from None
            if problem.status == 403:
                raise errors.LetterRefused('Espejito would not send it from that address (' + problem.said + ')') from None
            raise
        ident = answer.get('message_id')
        return ident if isinstance(ident, str) and ident else None

    def _recent(self, since):
        """Every message since then, a page at a time (Espejito gives at most a few hundred at once)."""
        out, after = [], 0
        for _ in range(1000):
            answer = call(self.host, '/mail/recent?' + urlencode({'since': int(max(0, since)), 'after': after, 'purpose': PURPOSE}),
                          self.token, limit=16 * 1024 * 1024)
            found = answer.get('messages')
            if not isinstance(found, list):
                raise errors.Oops('Espejito returned no message list.')
            page = [m for m in found if isinstance(m, dict) and isinstance(m.get('id'), int) and m['id'] > after]
            if not page:
                return out
            out.extend(page)
            after = max(m['id'] for m in page)
        return out

    @mailapi.message_list
    def messages(self, since):
        """Mail to every broker address since a moment, as the other providers give them. What Espejito calls a leak
        is read only when it names a request (a sister company answering it); otherwise it is only a leak."""
        for item in self._recent(since):
            if not item.get('has_raw') or item.get('leak') and not re.search(r'req-[0-9a-f]{8}', str(item.get('subject', '')).lower()):
                continue
            url = '/mail/messages/' + quote(str(int(item['id'])), safe='') + '/raw'
            yield (item.get('from') or None, item.get('subject'), item.get('message_id') or None, float(item['at']),
                   lambda url=url: call(self.host, url, self.token, raw=True, limit=16 * 1024 * 1024))

    def leaks(self, since):
        """Mail to a broker's address from someone else: (broker key, sender's domain, sender, subject, id, when)."""
        out = []
        for item in self._recent(since):
            if item.get('leak'):
                out.append((str(item.get('ref', '')), str(item.get('from_domain', '')), addresses.sender(str(item.get('from', ''))),
                            addresses.printable(str(item.get('subject', '')))[:120], str(item.get('message_id') or 'espejito:' + str(item['id'])),
                            float(item['at'])))
        return out


def ensure(state, client, keys):
    """Gives each broker an address of its own before anything is written to it. Saved one at a time, so a stop
    half way never asks again for what it already has."""
    made = 0
    for key in dict.fromkeys(keys):
        broker = state['brokers'].get(key)
        if not broker:
            continue
        if str(broker.get('alias', '')).endswith('@' + client.domain) and broker.get('alias_to', '') == broker.get('email', ''):
            continue  # it has one, and it may write to the broker's address as it is now
        broker['alias'] = client.alias(key, broker)
        made += 1
        storage.save(state)
    return made
