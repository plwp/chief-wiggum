import email
import email.policy
import hashlib
import imaplib
import json
import sys
from email.message import EmailMessage
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import inbox  # noqa: E402


def _cfg(**over):
    base = dict(
        user="owner@icloud.com",
        from_addr="pat@example.com.au",
        name="Pat",
        send_as=["pat@example.com.au", "go@example.com.au"],
    )
    base.update(over)
    return inbox.Config(**base)


def _raw(msg: EmailMessage) -> bytes:
    return msg.as_bytes()


class FakeIMAP:
    """Just enough of imaplib.IMAP4 for the command paths under test."""

    def __init__(self, messages: dict[str, bytes], accepted_users=("owner",)):
        self.messages = messages
        self.accepted = set(accepted_users)
        self.logins: list[str] = []
        self.appended: list[tuple[str, str, bytes]] = []
        self.stored: list[tuple[str, str, str]] = []
        self.selected = None

    # connection
    def login(self, user, pw):
        self.logins.append(user)
        if user not in self.accepted:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Authentication failed")
        return "OK", [b"ok"]

    def logout(self):
        return "BYE", []

    # folders
    def list(self):
        return "OK", [
            b'(\\HasNoChildren) "/" INBOX',
            b'(\\HasNoChildren \\Drafts) "/" Drafts',
            b'(\\HasNoChildren \\Sent) "/" "Sent Messages"',
        ]

    def select(self, folder, readonly=False):
        self.selected = folder
        return "OK", [b"3"]

    # messages
    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            return "OK", [" ".join(sorted(self.messages, key=int)).encode()]
        if cmd == "FETCH":
            uid = args[0]
            if uid not in self.messages:
                return "NO", [None]
            flags = b"UID " + uid.encode() + b" FLAGS (\\Seen) BODY[]"
            return "OK", [(flags, self.messages[uid]), b")"]
        if cmd == "STORE":
            self.stored.append((args[0], args[1], args[2]))
            return "OK", [b""]
        raise AssertionError(cmd)

    def append(self, folder, flags, _date, raw):
        self.appended.append((folder, flags, raw))
        return "OK", [b"APPENDUID 1 9"]


def _plain(subject="Hello", body="hi there", msgid="<abc@ex>"):
    m = EmailMessage()
    m["From"] = "Alice <alice@example.org>"
    m["To"] = "pat@example.com.au"
    m["Subject"] = subject
    m["Date"] = "Tue, 07 Oct 2026 10:00:00 +1100"
    m["Message-ID"] = msgid
    m.set_content(body)
    return m


# ---------------------------------------------------------------- parsing


def test_message_body_prefers_plain_over_html():
    m = _plain()
    m.add_alternative("<html><body><p>hi <b>there</b></p></body></html>", subtype="html")
    body, attachments = inbox.message_body(m)
    assert body == "hi there"
    assert attachments == []


def test_message_body_falls_back_to_html_text_and_lists_attachments():
    m = EmailMessage()
    m["Subject"] = "x"
    m.set_content(
        "<html><style>p{}</style><body><p>Line one</p><p>Line &amp; two</p></body></html>",
        subtype="html",
    )
    m.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="cert.pdf")
    body, attachments = inbox.message_body(m)
    assert body == "Line one\nLine & two"
    assert attachments == [{"filename": "cert.pdf", "content_type": "application/pdf", "size": 8}]


def test_save_attachments_requires_fresh_dir_and_dedupes(tmp_path):
    m = EmailMessage()
    m["Subject"] = "x"
    m.set_content("body")
    m.add_attachment(b"a", maintype="text", subtype="csv", filename="../evil.csv")
    m.add_attachment(b"b", maintype="text", subtype="csv", filename="evil.csv")
    out = tmp_path / "mail"
    saved = inbox.save_attachments(m, out)
    assert [p.name for p in saved] == ["evil.csv", "evil-1.csv"]
    assert all(p.parent == out for p in saved)
    with pytest.raises(FileExistsError):
        inbox.save_attachments(m, out)


def test_summary_decodes_headers_and_flags():
    m = _plain(subject="=?utf-8?q?Caf=C3=A9_invoice?=")
    parsed = email.message_from_bytes(_raw(m), policy=email.policy.default)
    s = inbox.message_summary("7", parsed, ["\\Seen"])
    assert s["subject"] == "Café invoice"
    assert s["from"] == "Alice <alice@example.org>"
    assert s["date"].startswith("2026-10-07T10:00:00")


# ---------------------------------------------------------------- composing


def test_build_message_threads_a_reply():
    parent = _plain(msgid="<parent@ex>")
    parent["References"] = "<root@ex>"
    msg = inbox.build_message(_cfg(), ["alice@example.org"], "Re: Hello", "thanks", reply_to=parent)
    assert msg["From"] == "Pat <pat@example.com.au>"
    assert msg["In-Reply-To"] == "<parent@ex>"
    assert msg["References"] == "<root@ex> <parent@ex>"
    assert msg["Message-ID"].endswith("@example.com.au>")
    assert msg.get_content().strip() == "thanks"


def test_build_message_html_is_an_alternative_with_plain_fallback():
    msg = inbox.build_message(
        _cfg(), ["alice@example.org"], "Digest", "plain words", html="<p><b>rich</b> words</p>"
    )
    assert msg.get_content_type() == "multipart/alternative"
    parts = list(msg.iter_parts())
    assert [p.get_content_type() for p in parts] == ["text/plain", "text/html"]
    assert parts[0].get_content().strip() == "plain words"
    assert "<b>rich</b>" in parts[1].get_content()
    assert msg.get_body(preferencelist=("html",)).get_content_type() == "text/html"


def test_build_message_inline_images_are_related_to_the_html_part():
    png = b"\x89PNG\r\n\x1a\nfake"
    msg = inbox.build_message(
        _cfg(),
        ["alice@example.org"],
        "Digest",
        "plain",
        html='<img src="cid:chart">',
        inline_images={"chart": png},
    )
    assert msg.get_content_type() == "multipart/alternative"
    plain, rich = list(msg.iter_parts())
    assert plain.get_content_type() == "text/plain"
    assert rich.get_content_type() == "multipart/related"
    html_part, img = list(rich.iter_parts())
    assert html_part.get_content_type() == "text/html"
    assert img.get_content_type() == "image/png"
    assert img["Content-ID"] == "<chart>"
    assert img.get_content() == png


def test_build_message_rejects_odd_inline_image_names():
    import pytest

    with pytest.raises(SystemExit):
        inbox.build_message(
            _cfg(),
            ["alice@example.org"],
            "Digest",
            "plain",
            html="<p>x</p>",
            inline_images={"bad name": b"x"},
        )


def test_build_message_without_html_stays_plain():
    msg = inbox.build_message(_cfg(), ["alice@example.org"], "Digest", "plain words")
    assert msg.get_content_type() == "text/plain"
    assert msg.get_content().strip() == "plain words"


def test_check_send_as_refuses_unlisted_from():
    with pytest.raises(SystemExit, match="refusing"):
        inbox.check_send_as(_cfg(from_addr="ceo@example.com.au"))
    inbox.check_send_as(_cfg(send_as=None))  # unrestricted when unset


# ---------------------------------------------------------------- login


def test_imap_login_tries_local_part_then_full_address(monkeypatch):
    fake = FakeIMAP({}, accepted_users=("owner@icloud.com",))
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    assert inbox.imap_connect(_cfg(), "pw") is fake
    assert fake.logins == ["owner", "owner@icloud.com"]


def test_imap_login_failure_exits_without_echoing_password(monkeypatch):
    fake = FakeIMAP({}, accepted_users=())
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    with pytest.raises(SystemExit) as exc:
        inbox.imap_connect(_cfg(), "s3cret-value")
    assert "s3cret-value" not in str(exc.value)


# ---------------------------------------------------------------- commands


@pytest.fixture
def wired(monkeypatch, tmp_path):
    msgs = {
        "1": _raw(_plain(subject="First", msgid="<one@ex>")),
        "2": _raw(_plain(subject="Second", body="read me", msgid="<two@ex>")),
    }
    fake = FakeIMAP(msgs)
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    monkeypatch.setattr(inbox, "load_config", lambda path=None: _cfg())
    monkeypatch.setattr(inbox, "get_secret", lambda name: "app-pw")
    return fake


def test_list_json_is_newest_first(wired, capsys):
    assert inbox.main(["list", "--json", "--limit", "5"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["uid"] for r in rows] == ["2", "1"]
    assert rows[0]["subject"] == "Second"


def test_read_prints_body(wired, capsys):
    assert inbox.main(["read", "2"]) == 0
    out = capsys.readouterr().out
    assert "Subject: Second" in out and "read me" in out


def test_draft_reply_derives_recipient_and_lands_in_drafts(wired, tmp_path, capsys):
    body = tmp_path / "b.txt"
    body.write_text("on it")
    assert inbox.main(["draft", "--reply-to", "2", "--body-file", str(body)]) == 0
    folder, flags, raw = wired.appended[0]
    assert folder == '"Drafts"' and "\\Draft" in flags
    drafted = email.message_from_bytes(raw, policy=email.policy.default)
    assert drafted["To"] == "alice@example.org"
    assert drafted["Subject"] == "Re: Second"
    assert drafted["In-Reply-To"] == "<two@ex>"
    assert "Review and send from Mail" in capsys.readouterr().out


def test_send_without_confirm_is_refused_and_touches_nothing(wired, capsys):
    rc = inbox.main(["send", "--to", "a@b.c", "--subject", "x", "--body-file", "/dev/null"])
    assert rc == inbox.EXIT_REFUSED
    assert wired.logins == [] and wired.appended == []
    assert "Refusing" in capsys.readouterr().err


def test_send_with_confirm_transmits_and_copies_to_sent(wired, monkeypatch, tmp_path, capsys):
    sent = []

    class FakeSMTP:
        def send_message(self, msg):
            sent.append(msg)

        def quit(self):
            pass

    monkeypatch.setattr(inbox, "smtp_connect", lambda cfg, pw: FakeSMTP())
    body = tmp_path / "b.txt"
    body.write_text("done")
    rc = inbox.main(["send", "--reply-to", "1", "--body-file", str(body), "--confirm"])
    assert rc == 0
    assert sent[0]["To"] == "alice@example.org"
    assert wired.appended[0][0] == '"Sent Messages"'
    assert ("1", "+FLAGS", "(\\Answered)") in wired.stored
    assert "Sent to alice@example.org as pat@example.com.au" in capsys.readouterr().out


def test_watch_once_replay_emits_json_lines(wired, capsys):
    assert inbox.main(["watch", "--once", "--replay", "--since", "2026-10-01"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["uid"] for r in rows] == ["1", "2"]


def test_watch_default_window_reaches_back_a_day(wired, monkeypatch):
    """IMAP SINCE compares the server's (UTC) date. From local midnight until the
    UTC date catches up, a SINCE of the local date hides every new message, so the
    default window starts the day before (mail at 02:44 AEDT on 4 Nov carries a
    3 Nov UTC date and was missed)."""
    searches = []
    real_uid = wired.uid

    def recording_uid(cmd, *args):
        if cmd == "SEARCH":
            searches.append(args)
        return real_uid(cmd, *args)

    monkeypatch.setattr(wired, "uid", recording_uid)

    class FixedDate(inbox.date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 4)

    monkeypatch.setattr(inbox, "date", FixedDate)
    assert inbox.main(["watch", "--once"]) == 0
    flat = " ".join(str(a) for call in searches for a in call)
    assert "03-Nov-2026" in flat
    assert "04-Nov-2026" not in flat


def test_missing_secret_names_the_keychain_command(wired, monkeypatch, capsys):
    monkeypatch.setattr(inbox, "get_secret", lambda name: None)
    assert inbox.main(["list"]) == inbox.EXIT_USAGE
    err = capsys.readouterr().err
    assert "keychain.py set ICLOUD_MAIL_APP_PASSWORD" in err


# ---------------------------------------------------------------- review follow-ups


def test_quote_escapes_imap_specials():
    assert inbox._quote("Sent Messages") == '"Sent Messages"'
    assert inbox._quote('a"b\\c') == '"a\\"b\\\\c"'


def test_criteria_sends_non_ascii_term_as_utf8_literal():
    class A:
        unseen = True
        since = None
        from_ = None
        subject = "Café"

    assert inbox._criteria(A()) == ["CHARSET", "UTF-8", "UNSEEN", "SUBJECT", "Café".encode()]
    A.subject = "plain"
    assert inbox._criteria(A()) == ["UNSEEN", "SUBJECT", '"plain"']
    A.from_, A.subject = "Zoë", "Café"
    with pytest.raises(SystemExit, match="Only one"):
        inbox._criteria(A())


def test_search_uids_passes_bytes_as_imap_literal(wired):
    seen = {}
    orig = wired.uid

    def uid(cmd, *args):
        seen["literal"] = getattr(wired, "literal", None)
        seen["args"] = args
        return orig(cmd, *args)

    wired.uid = uid
    inbox.search_uids(wired, "INBOX", ["CHARSET", "UTF-8", "SUBJECT", "Café".encode()])
    assert seen == {"literal": "Café".encode(), "args": ("CHARSET", "UTF-8", "SUBJECT")}


@pytest.mark.parametrize("bad", ["a@b.c\r\nBcc: v@e.c", "not-an-address", "", "x@y.z\x00"])
def test_build_message_rejects_bad_addresses(bad):
    with pytest.raises(SystemExit, match="Not a usable address"):
        inbox.build_message(_cfg(), [bad], "s", "b")


def test_build_message_rejects_multiline_subject():
    with pytest.raises(SystemExit, match="line breaks"):
        inbox.build_message(_cfg(), ["a@b.c"], "s\r\nBcc: v@e.c", "b")


def test_auth_error_redacts_echoed_secret(monkeypatch):
    class Echoing(FakeIMAP):
        def login(self, user, pw):
            raise imaplib.IMAP4.error(f"NO bad credentials {pw}")

    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", lambda *a, **k: Echoing({}))
    with pytest.raises(SystemExit) as exc:
        inbox.imap_connect(_cfg(), "hunter2")
    assert "hunter2" not in str(exc.value) and "[redacted]" in str(exc.value)


def test_mark_stores_the_right_flag(wired, capsys):
    assert inbox.main(["mark", "2", "--flag"]) == 0
    assert wired.stored == [("2", "+FLAGS", "(\\Flagged)")]
    assert inbox.main(["mark", "2", "--unseen"]) == 0
    assert wired.stored[-1] == ("2", "-FLAGS", "(\\Seen)")


def test_move_falls_back_to_copy_delete_expunge(wired, capsys):
    calls = []
    orig_uid = wired.uid

    def uid(cmd, *args):
        calls.append((cmd, *args))
        if cmd == "MOVE":
            return "NO", [b"unsupported"]
        if cmd == "COPY":
            return "OK", [b""]
        return orig_uid(cmd, *args)

    wired.uid = uid
    wired.expunge = lambda: calls.append(("EXPUNGE",))
    assert inbox.main(["move", "1", "--to", "Archive"]) == 0
    assert calls == [
        ("MOVE", "1", '"Archive"'),
        ("COPY", "1", '"Archive"'),
        ("STORE", "1", "+FLAGS", "(\\Deleted)"),
        ("EXPUNGE",),
    ]


def test_configure_roundtrip_keeps_secret_out(tmp_path, monkeypatch, capsys):
    path = tmp_path / "inbox.json"
    monkeypatch.setattr(inbox, "CONFIG_PATH", path)
    rc = inbox.main(
        [
            "configure",
            "--user",
            "o@icloud.com",
            "--from",
            "p@ex.au",
            "--name",
            "P",
            "--send-as",
            "p@ex.au",
            "g@ex.au",
        ]
    )
    assert rc == 0
    data = json.loads(path.read_text())
    assert data["user"] == "o@icloud.com" and data["from_addr"] == "p@ex.au"
    assert data["send_as"] == ["p@ex.au", "g@ex.au"]
    assert data["imap_host"] == "imap.mail.me.com" and data["smtp_port"] == 587
    assert "password" not in path.read_text().lower()
    cfg = inbox.load_config(path)
    assert cfg.sender == "P <p@ex.au>"


def test_watch_logs_out_when_fetch_fails(wired, monkeypatch):
    outs = []
    wired.logout = lambda: outs.append("bye") or ("BYE", [])
    monkeypatch.setattr(
        inbox, "fetch_message", lambda *a, **k: (_ for _ in ()).throw(OSError("boom"))
    )
    assert inbox.main(["watch", "--once", "--replay", "--since", "2026-10-01"]) == inbox.EXIT_AUTH
    assert outs == ["bye"]


def test_purelymail_logs_in_with_full_address_only(monkeypatch):
    fake = FakeIMAP({}, accepted_users=("eve@ex.net",))
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    cfg = inbox.Config(
        user="eve@ex.net",
        from_addr="eve@ex.net",
        **{k: v for k, v in inbox.PROVIDERS["purelymail"].items()},
    )
    assert inbox.imap_connect(cfg, "pw") is fake
    assert fake.logins == ["eve@ex.net"]


def test_account_uses_its_own_config_and_secret(tmp_path, monkeypatch, capsys):
    default = tmp_path / "inbox.json"
    monkeypatch.setattr(inbox, "CONFIG_PATH", default)
    rc = inbox.main(
        [
            "--account",
            "eve",
            "configure",
            "--provider",
            "purelymail",
            "--user",
            "eve@ex.net",
            "--from",
            "eve@ex.net",
            "--secret-name",
            "EVE_MAIL_PASSWORD",
        ]
    )
    assert rc == 0
    data = json.loads((tmp_path / "inbox-eve.json").read_text())
    assert data["secret_name"] == "EVE_MAIL_PASSWORD" and data["imap_host"] == "imap.purelymail.com"
    assert not default.exists() and inbox.CONFIG_PATH == default
    capsys.readouterr()

    asked = []
    fake = FakeIMAP({"1": _raw(_plain(subject="Your code"))}, accepted_users=("eve@ex.net",))
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    monkeypatch.setattr(inbox, "get_secret", lambda name: asked.append(name) or "pw")
    assert inbox.main(["--account", "eve", "list", "--json"]) == 0
    assert asked == ["EVE_MAIL_PASSWORD"]
    assert json.loads(capsys.readouterr().out)[0]["subject"] == "Your code"


def test_bad_account_name_is_refused(capsys):
    assert inbox.main(["--account", "../x", "check"]) == inbox.EXIT_USAGE


def test_old_config_without_secret_name_uses_icloud_secret(tmp_path):
    path = tmp_path / "inbox.json"
    path.write_text(json.dumps({"user": "o@icloud.com", "from_addr": "p@ex.au"}))
    assert inbox.load_config(path).secret_name == "ICLOUD_MAIL_APP_PASSWORD"


def test_build_message_attaches_files(tmp_path):
    import inbox

    f = tmp_path / "scores.xlsx"
    f.write_bytes(b"PK\x03\x04fake")
    cfg = inbox.Config(user="u", from_addr="pat@example.com.au", name="Pat")
    registry = _registry(tmp_path, f.read_bytes())
    msg = inbox.build_message(
        cfg, ["a@example.com"], "Subj", "Body", attachments=[f], attach_registry=registry
    )
    parts = [p for p in msg.iter_attachments()]
    assert [p.get_filename() for p in parts] == ["scores.xlsx"]
    assert (
        parts[0].get_content_type()
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert parts[0].get_payload(decode=True) == b"PK\x03\x04fake"
    assert msg.get_body(preferencelist=("plain",)).get_content().strip() == "Body"


# ---------------------------------------------------------------- mail reliability (synthetic mail only)


def _registry(tmp_path, *contents):
    path = tmp_path / "attachments.json"
    path.write_text(json.dumps({"sha256": [hashlib.sha256(b).hexdigest() for b in contents]}))
    return path


def test_reply_to_address_is_independent_of_thread_parent():
    msg = inbox.build_message(
        _cfg(),
        ["alice@example.org"],
        "Re: Hello",
        "thanks",
        reply_to=_plain(),
        reply_to_address="replies@example.net",
    )
    parsed = email.message_from_bytes(msg.as_bytes(), policy=email.policy.default)
    assert parsed["Reply-To"] == "replies@example.net"
    assert parsed["In-Reply-To"] == "<abc@ex>"


@pytest.mark.parametrize(
    "address", ["bad", "a@example.net\r\nBcc: b@example.net", "a@example.net, b@example.net"]
)
def test_reply_to_header_rejects_invalid_single_address(address):
    with pytest.raises(SystemExit, match="address"):
        inbox.build_message(_cfg(), ["a@example.net"], "s", "b", reply_to_address=address)


def test_per_message_sender_uses_allowlist_without_changing_config():
    cfg = _cfg()
    msg = inbox.build_message(cfg, ["a@example.net"], "s", "b", from_addr="go@example.com.au")
    assert email.utils.parseaddr(msg["From"])[1] == "go@example.com.au"
    assert cfg.from_addr == "pat@example.com.au"


@pytest.mark.parametrize("allowed", [None, [], ["pat@example.com.au"]])
def test_per_message_sender_requires_explicit_allowlist(allowed):
    with pytest.raises(SystemExit, match="send_as"):
        inbox.build_message(
            _cfg(send_as=allowed), ["a@example.net"], "s", "b", from_addr="other@example.net"
        )


@pytest.mark.parametrize(
    "value, expected, one_click",
    [
        ("mailto:leave@example.net", "<mailto:leave@example.net>", False),
        ("https://example.net/leave?id=1", "<https://example.net/leave?id=1>", True),
        ("http://example.net/leave", "<http://example.net/leave>", False),
        (
            "<mailto:leave@example.net>, <https://example.net/leave>",
            "<mailto:leave@example.net>, <https://example.net/leave>",
            True,
        ),
    ],
)
def test_list_unsubscribe_headers(value, expected, one_click):
    msg = inbox.build_message(_cfg(), ["a@example.net"], "s", "b", list_unsubscribe=value)
    parsed = email.message_from_bytes(msg.as_bytes(), policy=email.policy.default)
    assert parsed["List-Unsubscribe"] == expected
    assert parsed["List-Unsubscribe-Post"] == ("List-Unsubscribe=One-Click" if one_click else None)


@pytest.mark.parametrize(
    "value",
    [
        "mailto:leave@example.net\r\nBcc: b@example.net",
        "javascript:alert(1)",
        "https:///leave",
        "<https://example.net/leave",
        "mailto:",
        "",
    ],
)
def test_list_unsubscribe_rejects_invalid_targets(value):
    with pytest.raises(SystemExit, match="unsubscribe"):
        inbox.build_message(_cfg(), ["a@example.net"], "s", "b", list_unsubscribe=value)


def test_long_unsubscribe_url_stays_a_literal_uri_on_the_wire():
    url = "https://example.net/unsubscribe?token=" + "a" * 64
    msg = inbox.build_message(_cfg(), ["a@example.net"], "s", "b", list_unsubscribe=url)
    # Read the raw header, without RFC 2047 decoding that could hide a broken URI.
    raw = email.message_from_bytes(msg.as_bytes(), policy=email.policy.compat32)
    assert "".join(str(raw["List-Unsubscribe"]).split()) == f"<{url}>"
    assert raw["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_unsubscribe_list_folds_between_literal_targets():
    targets = ["https://example.net/" + "a" * 974, "mailto:leave@example.net"]
    msg = inbox.build_message(
        _cfg(),
        ["a@example.net"],
        "s",
        "b",
        list_unsubscribe=", ".join(f"<{target}>" for target in targets),
    )
    wire = msg.as_bytes()
    raw = email.message_from_bytes(wire, policy=email.policy.compat32)
    assert "".join(str(raw["List-Unsubscribe"]).split()) == ",".join(
        f"<{target}>" for target in targets
    )
    assert max(map(len, wire.splitlines())) <= 998


def test_unsubscribe_refuses_a_target_exceeding_the_wire_line_limit():
    with pytest.raises(SystemExit, match="unsubscribe"):
        inbox.build_message(
            _cfg(),
            ["a@example.net"],
            "s",
            "b",
            list_unsubscribe="https://example.net/" + "a" * 1000,
        )


def test_sender_override_does_not_borrow_the_default_display_name():
    msg = inbox.build_message(_cfg(), ["a@example.net"], "s", "b", from_addr="go@example.com.au")
    assert email.utils.parseaddr(msg["From"]) == ("", "go@example.com.au")


@pytest.mark.parametrize("precedence", ["list", "junk"])
def test_human_list_mail_is_not_classified_as_automated(precedence):
    msg = _plain(subject="A question for the group")
    msg["Precedence"] = precedence
    assert inbox.message_kind(msg) == "human"


@pytest.mark.parametrize(
    "subject, headers, expected",
    [
        ("Ooo, lovely photos", {}, "human"),
        ("OOO tracker numbers", {}, "human"),
        ("Out of office planning", {}, "human"),
        ("Re: OOO: back tomorrow", {}, "human"),
        ("Automatic reply: Project update", {}, "out_of_office"),
        (
            "Automatic reply: Project update",
            {"Auto-Submitted": "auto-replied"},
            "out_of_office",
        ),
        ("Summer break", {"X-Autorespond": "OOF"}, "out_of_office"),
    ],
    ids=[
        "exclamation",
        "tracker",
        "planning",
        "human-reply",
        "outlook",
        "outlook-header",
        "custom-subject",
    ],
)
def test_out_of_office_uses_reply_formats_or_an_explicit_marker(subject, headers, expected):
    msg = _plain(subject=subject)
    for name, value in headers.items():
        msg[name] = value
    assert inbox.message_kind(msg) == expected


@pytest.mark.parametrize(
    "headers, subject, expected",
    [
        ({"Auto-Submitted": "auto-generated"}, "Report", "auto_submitted"),
        ({"Auto-Submitted": "AuTo-RePlIeD; owner-email=a@example.net"}, "Reply", "auto_submitted"),
        ({"Precedence": "bulk"}, "Newsletter", "auto_submitted"),
        ({"Precedence": "auto_reply"}, "Reply", "auto_submitted"),
        ({"X-Autoreply": "yes"}, "Reply", "auto_submitted"),
        (
            {"Content-Type": 'multipart/report; report-type="delivery-status"; boundary="dsn"'},
            "Failure",
            "delivery_status",
        ),
        ({"Return-Path": "<>"}, "Failure", "delivery_status"),
        ({"From": "Mail System <MAILER-DAEMON@example.net>"}, "Failure", "delivery_status"),
        ({"Auto-Submitted": "auto-generated", "Return-Path": "<>"}, "Failure", "delivery_status"),
        ({}, "Automatic reply: Out of office", "out_of_office"),
        ({"Auto-Submitted": "auto-replied"}, "Out-of-office: annual leave", "out_of_office"),
        ({}, "OOO: back tomorrow", "out_of_office"),
        ({"Auto-Submitted": "no"}, "Hello", "human"),
        ({"Precedence": "normal", "X-Autoreply": "no"}, "Hello", "human"),
        ({}, "Can we discuss the office move?", "human"),
    ],
)
def test_read_json_classifies_synthetic_mail(wired, capsys, headers, subject, expected):
    raw_headers = {
        "From": "alice@example.net",
        "To": "reader@example.net",
        "Subject": subject,
        **headers,
    }
    wired.messages["3"] = (
        "\r\n".join(f"{k}: {v}" for k, v in raw_headers.items()) + "\r\n\r\nSynthetic mail\r\n"
    ).encode()
    assert inbox.main(["read", "3", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)
    assert row["kind"] == expected
    assert row["subject"] == subject
    assert wired.stored == []  # Classification is report-only, never mark or drop mail.


@pytest.mark.parametrize("command", ["list", "watch"])
def test_list_and_watch_include_classification_without_dropping_mail(wired, capsys, command):
    msg = _plain()
    msg["Return-Path"] = "<>"
    wired.messages["2"] = _raw(msg)
    args = ["list", "--json"] if command == "list" else ["watch", "--once", "--replay"]
    assert inbox.main(args) == 0
    output = capsys.readouterr().out
    rows = (
        json.loads(output)
        if command == "list"
        else [json.loads(line) for line in output.splitlines()]
    )
    assert {r["uid"]: r["kind"] for r in rows} == {"1": "human", "2": "delivery_status"}
    assert wired.stored == []


@pytest.mark.parametrize("mode", ["missing", "unlisted", "changed", "malformed", "wrong-shape"])
def test_attachment_registry_refuses_unapproved_bytes(tmp_path, mode):
    path = tmp_path / "document.pdf"
    path.write_bytes(b"approved")
    registry = _registry(tmp_path, b"approved" if mode == "changed" else b"other")
    if mode == "changed":
        path.write_bytes(b"changed since approval")
    elif mode == "malformed":
        registry.write_text("{")
    elif mode == "wrong-shape":
        registry.write_text('{"sha256": "not-a-list"}')
    kwargs = {} if mode == "missing" else {"attach_registry": registry}
    with pytest.raises(SystemExit, match="registry"):
        inbox.build_message(_cfg(), ["a@example.net"], "s", "b", attachments=[path], **kwargs)


def test_attachment_checks_and_sends_the_same_bytes(tmp_path, monkeypatch):
    path = tmp_path / "document.pdf"
    path.write_bytes(b"approved")
    registry = _registry(tmp_path, b"approved")
    original = inbox.hashlib.sha256

    def change_after_hash(data):
        digest = original(data)
        path.write_bytes(b"unapproved replacement")
        return digest

    monkeypatch.setattr(inbox.hashlib, "sha256", change_after_hash)
    msg = inbox.build_message(
        _cfg(), ["a@example.net"], "s", "b", attachments=[path], attach_registry=registry
    )
    assert next(msg.iter_attachments()).get_payload(decode=True) == b"approved"


@pytest.mark.parametrize("command", ["send", "draft"])
def test_outbound_flags_reach_the_wire(wired, tmp_path, monkeypatch, capsys, command):
    sent = []

    class SMTP:
        def send_message(self, msg):
            sent.append(msg.as_bytes())

        def quit(self):
            pass

    monkeypatch.setattr(inbox, "smtp_connect", lambda cfg, pw: SMTP())
    body = tmp_path / "body.txt"
    body.write_text("Hello")
    document = tmp_path / "document.txt"
    document.write_bytes(b"approved document")
    registry = _registry(tmp_path, document.read_bytes())
    args = [
        command,
        "--reply-to",
        "1",
        "--body-file",
        str(body),
        "--from",
        "go@example.com.au",
        "--reply-to-address",
        "replies@example.net",
        "--list-unsubscribe",
        "https://example.net/leave",
        "--attach",
        str(document),
        "--attach-registry",
        str(registry),
    ]
    if command == "send":
        args.append("--confirm")
    assert inbox.main(args) == 0
    raw = sent[0] if command == "send" else wired.appended[0][2]
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert email.utils.parseaddr(msg["From"])[1] == "go@example.com.au"
    assert msg["Reply-To"] == "replies@example.net"
    assert msg["In-Reply-To"] == "<one@ex>"
    assert msg["List-Unsubscribe"] == "<https://example.net/leave>"
    assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert next(msg.iter_attachments()).get_payload(decode=True) == b"approved document"
    if command == "send":
        assert wired.appended[0][2] == raw
    else:
        assert sent == []


@pytest.mark.parametrize(
    "option, value, error",
    [
        ("--from", "other@example.net", "send_as"),
        ("--reply-to-address", "not-an-address", "address"),
        ("--list-unsubscribe", "https:///leave", "unsubscribe"),
    ],
)
def test_invalid_outbound_flags_never_reach_smtp(
    wired, tmp_path, monkeypatch, capsys, option, value, error
):
    connected = []
    monkeypatch.setattr(inbox, "smtp_connect", lambda *args: connected.append(True))
    body = tmp_path / "body.txt"
    body.write_text("Hello")
    assert (
        inbox.main(
            [
                "send",
                "--to",
                "a@example.net",
                "--subject",
                "s",
                "--body-file",
                str(body),
                option,
                value,
                "--confirm",
            ]
        )
        == inbox.EXIT_USAGE
    )
    assert connected == [] and wired.appended == []
    assert error in capsys.readouterr().err


def test_unregistered_attachment_never_reaches_smtp(wired, tmp_path, monkeypatch, capsys):
    connected = []
    monkeypatch.setattr(inbox, "smtp_connect", lambda *args: connected.append(True))
    body = tmp_path / "body.txt"
    body.write_text("Hello")
    assert (
        inbox.main(
            [
                "send",
                "--to",
                "a@example.net",
                "--subject",
                "s",
                "--body-file",
                str(body),
                "--attach",
                str(body),
                "--confirm",
            ]
        )
        == inbox.EXIT_USAGE
    )
    assert connected == [] and wired.appended == []
    assert "registry" in capsys.readouterr().err


def test_config_path_configures_and_reads_a_second_mailbox(tmp_path, monkeypatch, capsys):
    default = tmp_path / "inbox.json"
    path = tmp_path / "second.json"
    monkeypatch.setattr(inbox, "CONFIG_PATH", default)
    registry = _registry(tmp_path, b"approved")
    assert (
        inbox.main(
            [
                "--config",
                str(path),
                "configure",
                "--provider",
                "purelymail",
                "--user",
                "reader@example.net",
                "--from",
                "reader@example.net",
                "--secret-name",
                "SECOND_MAIL_PASSWORD",
                "--attach-registry",
                registry.name,
            ]
        )
        == 0
    )
    data = json.loads(path.read_text())
    assert data["smtp_host"] == "smtp.purelymail.com" and data["smtp_port"] == 465
    assert data["attach_registry"] == registry.name
    assert inbox.load_config(path).attach_registry == str(registry)
    fake = FakeIMAP({"1": _raw(_plain())}, accepted_users=("reader@example.net",))
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", lambda *a, **k: fake)
    asked = []
    monkeypatch.setattr(inbox, "get_secret", lambda name: asked.append(name) or "pw")
    assert inbox.main(["--config", str(path), "read", "1", "--json"]) == 0
    assert asked == ["SECOND_MAIL_PASSWORD"]
    assert inbox.CONFIG_PATH == default and not default.exists()


def test_configured_registry_is_used_by_send(wired, tmp_path, monkeypatch):
    path = tmp_path / "document.txt"
    path.write_bytes(b"approved")
    registry = _registry(tmp_path, path.read_bytes())
    monkeypatch.setattr(inbox, "load_config", lambda: _cfg(attach_registry=str(registry)))
    assert (
        inbox.main(
            [
                "draft",
                "--to",
                "a@example.net",
                "--subject",
                "s",
                "--body-file",
                str(path),
                "--attach",
                str(path),
            ]
        )
        == 0
    )
    msg = email.message_from_bytes(wired.appended[0][2], policy=email.policy.default)
    assert next(msg.iter_attachments()).get_payload(decode=True) == b"approved"


def test_smtp_port_465_uses_implicit_tls(monkeypatch):
    calls = []

    class SMTP:
        def ehlo(self):
            calls.append("ehlo")

        def login(self, user, password):
            calls.append((user, password))

    def connect(host, port, **kwargs):
        assert host == "smtp.purelymail.com" and port == 465
        assert isinstance(kwargs["context"], inbox.ssl.SSLContext)
        assert kwargs["context"].verify_mode == inbox.ssl.CERT_REQUIRED
        assert kwargs["context"].check_hostname
        calls.append("ssl")
        return SMTP()

    monkeypatch.setattr(inbox.smtplib, "SMTP_SSL", connect)
    monkeypatch.setattr(
        inbox.smtplib, "SMTP", lambda *a, **k: pytest.fail("plaintext SMTP on port 465")
    )
    inbox.smtp_connect(
        _cfg(smtp_host="smtp.purelymail.com", smtp_port=465, imap_host="imap.purelymail.com"),
        "synthetic-password",
    )
    assert calls == ["ssl", "ehlo", ("owner@icloud.com", "synthetic-password")]


@pytest.mark.parametrize("command", ["send", "draft"])
def test_outbound_validation_failure_logs_out(wired, tmp_path, monkeypatch, command):
    body = tmp_path / "body.txt"
    body.write_text("Hello")
    logged_out = []
    monkeypatch.setattr(wired, "logout", lambda: logged_out.append(True))
    args = [
        command,
        "--to",
        "a@example.net",
        "--subject",
        "s",
        "--body-file",
        str(body),
        "--reply-to-address",
        "invalid",
    ]
    if command == "send":
        args.append("--confirm")
    assert inbox.main(args) == inbox.EXIT_USAGE
    assert logged_out == [True]
