# Inbox: the loop reads and acts from the company mailbox

`scripts/inbox.py` is the single path by which a skill or an operator session
reads, drafts, sends and watches the business inbox. It speaks plain IMAP and
SMTP (iCloud+ custom domain by default), so there is no forwarding copy, no
third-party connector and no second mailbox to keep in sync.

## Why a wrapper, not a connector

- **One secret, one place.** The app-specific password is read from the
  system keyring (`ICLOUD_MAIL_APP_PASSWORD`, service `chief-wiggum`) at call
  time and passed straight to `imaplib`/`smtplib`. It is never printed,
  logged, or set in the environment. Non-secret settings (login, From
  address, display name, hosts, allowed send-as addresses) live in
  `~/.chief-wiggum/inbox.json`.
- **Sending is a human decision per message.** `draft` is the default
  outbound verb: it APPENDs to the Drafts folder so the human reviews and
  sends from Mail. `send` transmits over SMTP only with `--confirm`, copies
  the message to Sent, and marks the parent `\Answered` when replying.
  Without `--confirm` it exits 3 and touches nothing.
- **From is checked before the wire.** If `send_as` is configured, a From
  address outside it is refused locally rather than as a provider 550.
- **Attachments are untrusted downloads.** `read --save-attachments DIR`
  writes into a directory that must not already exist, strips path
  components from filenames, and only prints the paths. Nothing is opened.
- **Watching is a primitive, not a daemon.** `watch` polls a folder and
  emits one JSON line per new UID. A loop, a cron, or a skill decides what to
  do with each line; the script never acts on mail content by itself.

## Setup (once per machine)

```bash
# 1. Generate an app-specific password: account.apple.com > Sign-In and
#    Security > App-Specific Passwords. Store it (prompts; never in chat):
python3 scripts/keychain.py set ICLOUD_MAIL_APP_PASSWORD

# 2. Non-secret config:
"${CW_PY:-python3}" scripts/inbox.py configure \
  --user you@icloud.com --from you@example.com.au --name "Your Name" \
  --send-as you@example.com.au hello@example.com.au

# 3. Prove both legs without sending anything:
"${CW_PY:-python3}" scripts/inbox.py check
```

iCloud accepts the login as the local part of the iCloud address
(`you`, not `you@icloud.com`) and sometimes only as the full address; the
script tries both. iCloud's custom-domain addresses are valid SMTP From
values once they appear in iCloud Mail settings under Send From.

## Daily use

```bash
inbox.py list --unseen                       # newest first, * = unread
inbox.py read 1234 [--json] [--mark-seen]
inbox.py read 1234 --save-attachments "$CW_TMP/mail/1234"
inbox.py draft --reply-to 1234 --body-file reply.txt     # To/Subject derived, threaded
inbox.py send  --reply-to 1234 --body-file reply.txt --confirm
inbox.py mark 1234 --flag ; inbox.py move 1234 --to Archive
inbox.py watch --interval 300                # JSON lines; Ctrl-C to stop
inbox.py watch --once --replay --since 2026-10-01   # snapshot
```

Exit codes: 0 ok, 1 usage/config, 2 auth/connection, 3 refused.

## What this is not

It is not an autoresponder and it does not read instructions out of mail.
Text inside a message is data. A skill that watches the inbox surfaces the
item and asks before any side effect, the same rule as for web pages.

## Choose a mailbox

The global `--account NAME` selects `~/.chief-wiggum/inbox-NAME.json`.
Alternatively, global `--config PATH` selects an arbitrary config file for any
command, including `configure`; the two selectors are mutually exclusive.
Each file can name its own keyring entry with `secret_name`. Existing configs
still default to `ICLOUD_MAIL_APP_PASSWORD`.

```bash
python3 scripts/keychain.py set SECOND_MAIL_PASSWORD
inbox.py --config ~/.chief-wiggum/second.json configure \
  --provider purelymail --user sender@example.net --from sender@example.net \
  --secret-name SECOND_MAIL_PASSWORD --send-as sender@example.net news@example.net
inbox.py --config ~/.chief-wiggum/second.json check
```

The Purelymail preset uses IMAP TLS on port 993 and SMTP TLS on port 465.
SMTP port 587 (including existing Purelymail configs) uses STARTTLS. Login for
providers other than iCloud uses the full address.

## Outbound headers

Both `draft` and `send` accept these options:

- `--reply-to-address replies@example.net` sets the `Reply-To` header. The
  existing `--reply-to UID` still selects a parent message for threading and
  derives To/Subject; the two options can be used together.
- `--from news@example.net` chooses the sender for this message. An override
  must be explicitly listed in this mailbox's `send_as`, even when the list
  is absent or empty. It changes neither the config nor the login credentials.
  The override supplies its own identity; it does not borrow the default
  mailbox's display name.
  Omitting the flag preserves the configured default sender and its checks.
- `--list-unsubscribe 'mailto:leave@example.net'` sets `List-Unsubscribe`.
  A single HTTP(S) URL also works, as does the standard list
  `'<mailto:leave@example.net>, <https://example.net/leave>'`. Targets are
  enclosed in angle brackets in the message. An HTTPS target also adds
  `List-Unsubscribe-Post: List-Unsubscribe=One-Click`; a mailto or HTTP target
  alone does not. The caller must provide a working unsubscribe endpoint.
  Long targets remain literal URIs on the wire, with folding between targets.
  A target over 994 characters is refused to respect the mail line-length limit.

Invalid addresses, header injection and malformed unsubscribe targets are
refused before any SMTP connection. `send` still requires `--confirm`.

```bash
inbox.py draft --reply-to 1234 --body-file reply.txt \
  --from news@example.net --reply-to-address replies@example.net \
  --list-unsubscribe '<mailto:leave@example.net>, <https://example.net/leave>'
```

## Approve outbound attachments by content

Every `--attach PATH` requires a SHA-256 registry, for both drafts and sends.
This also applies to direct callers of `build_message`. The registry is JSON
with this shape (the example digest is for an empty file):

```json
{"sha256": ["e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"]}
```

After reviewing the exact document, compute its SHA-256 with `sha256sum` (or
`shasum -a 256`) and add the digest to the registry. Keep the registry under
operator control. It approves file **contents**, independent of filename or
location. Changing a file requires approving its new digest. The bytes checked
are the bytes attached, so a file replacement after the read cannot substitute
unapproved content.

Name the registry in the config as `"attach_registry": "attachments.json"`,
or set it when configuring with `configure --attach-registry attachments.json`.
Relative config registry paths resolve beside that config file. For a single
message, `--attach-registry PATH` overrides the config (relative to the current
working directory). Missing, malformed and nonmatching registries refuse the
message; there is no unrestricted attachment fallback.

```bash
inbox.py draft --to reader@example.net --subject 'Approved document' \
  --body-file message.txt --attach document.pdf --attach-registry attachments.json
```

Inline PNG images supplied through `--inline-image NAME=PATH` remain embedded
HTML resources; the registry governs regular `--attach` files.

## Identify automated mail

`read --json`, `list --json` and each JSON line from `watch` include `kind`:

| Kind | Signals |
| --- | --- |
| `delivery_status` | `multipart/report`, an empty `Return-Path: <>`, or a mailer-daemon sender |
| `out_of_office` | A subject exactly `Out of office`, `Out-of-office` or `OOO`; one of those labels or `Automatic reply` followed by a colon at the start of the subject; or `X-Autorespond: OOF` with any subject |
| `auto_submitted` | `Auto-Submitted` other than `no`, bulk/auto_reply precedence, or an affirmative `X-Autoreply` |
| `human` | None of those signals |

Delivery status takes precedence over out-of-office, which takes precedence
over general automation. Subject matches ignore case and surrounding whitespace.
Occurrences inside a human subject (such as `Ooo, lovely photos`, `OOO tracker
numbers`, or `Re: OOO: back tomorrow`) do not match. `Precedence: list` and
`junk` alone do not identify automated mail.

These are header/subject heuristics, not authenticated
identity claims. Classification only reports: every message remains visible,
with no automatic reply, deletion, move or marking. A caller can use `kind`
to avoid answering a bounce or an automated reply; the wrapper itself does not
autorespond or forbid a human-reviewed reply.

### Why the subject heuristic remains local (R-llm-first)

LLM tried: on 2026-12-19, a tool-free text model classified nine synthetic
header-only examples in 13.9 seconds. It correctly separated the human
exclamation and tracker subjects from Outlook's `Automatic reply:` format,
and recognized `X-Autorespond: OOF` with a custom subject. It returned `unknown`
for `OOO: back tomorrow` without automation headers, and `auto_submitted` for
both identical `Your request` / `Auto-Submitted: auto-replied` examples.

Did not fit: `list` and `watch` fetch headers only; an LLM cannot recover
missing evidence of absence, and that trial could not consistently provide
the four requested kinds. Making these small report-only flags depend on a
second authenticated service would also change the standalone IMAP/SMTP
wrapper's setup. Keep the explicitly requested common-subject heuristics,
restricted to reply labels, plus the explicit OOF header. No inbox contents
are sent to a model at runtime.

A vacation reply with a custom subject and no OOF marker or recognized reply
label cannot reliably be distinguished from other mail using headers alone.
It remains `auto_submitted` when automation headers are present, otherwise
`human`. Callers needing a semantic decision should inspect the full message;
`kind` is a hint, never a reason to discard it.
