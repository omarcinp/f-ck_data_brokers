# Espejito's private addresses (`setup --mail mirrorhub`)

This fork can write each broker from an address of its own in [mirror-hub](https://github.com/omarcinp/mirror-hub)'s
private mailbox (Espejito), and read the replies and the leaks there. The code is `src/fuck_data_brokers/mirrorhub.py`;
the other side is `brain/mirror_brain/mailbox.py` and `mail_api.py` in mirror-hub (`docs/mail.md` there).

## What happens

- **Sign-in.** `setup --mail mirrorhub` exchanges a one-time link from Espejito (`/login?code=...`) for a device token of
  its own (`POST /app/api/login`, device name `f*ck data brokers`). The token goes to the system password manager; it
  is never printed or written to `mail.json` or the state file. The mailbox must belong to the first email in setup:
  Espejito's "real email" for you has to be the same address. Revoke the device in the app to cut it off.
- **One address per broker.** Before a letter or form sheet is written, each broker without one gets an address
  (`POST /app/api/mail/aliases` with `purpose: data_broker`, `ref`: the broker's key here, its domains as `allowed`
  and its privacy address as `recipients`). Asked again for the same key, Espejito gives the same address. It is
  saved on the broker as `alias`, and `person.for_broker` writes from it: the letter says it is written from an
  address used only for this request and gives the addresses brokers know to find you by.
- **Sending.** `send` posts each letter to `POST /app/api/mail/send`. Espejito sends only from a broker's address and
  only to that broker, at most 200 a day (its `MAIL_SEND_DAILY`), and records every one. The ID Cloudflare gives a
  letter is kept, so a bounce that quotes it is believed. When the day is full, `send` stops; run it again tomorrow
  and nothing goes twice.
- **Replies.** `inbox` asks for all mail to the broker addresses at once (`GET /app/api/mail/recent`) and reads each
  reply whole (`GET /app/api/mail/messages/{id}/raw`), exactly as it reads any other mailbox.
- **Leaks.** Mail to a broker's address from anyone but that broker or the privacy platform it answers through
  (OneTrust, Zendesk…) is a leak. `inbox` lists each once, naming the broker that had the address; Espejito keeps the
  whole email and its `Received`/`Authentication-Results` lines.

## Switching it off

`setup --mail clear` (or any other `--mail`) stops it: letters not sent yet are written again from your own address.
The addresses stay in Espejito, which you can turn off one by one in the app.
