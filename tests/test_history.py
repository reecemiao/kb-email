"""Quoted history: forwards keep what they forward, replies don't repeat exported mail."""

from datetime import UTC, datetime, timedelta

import pytest

from kbmail import assist, history, kb
from kbmail.cli import main
from kbmail.history import History, own_text, parse_loose_dt, split
from kbmail.importers import import_eml
from kbmail.labels import interactive_review, load_labels, prepare_batches, save_labels, set_label
from kbmail.noise import render_clean, strip_boilerplate
from kbmail.records import message_index, read_message, write_message
from tests.conftest import make_eml

quiet = lambda *a, **k: None

# The original was sent 2026-07-30 15:48 at UTC+8 = 07:48 UTC; the forwarder's Outlook
# shows it in its own time zone.
ORIG = datetime(2026, 7, 30, 7, 48, 20, tzinfo=UTC)
DAN = (
    "Hi Chris,\n\nThe design notes are on the wiki here https://docs.example/intro - they also cover "
    "the capacity plan and the roadmap.\n\nIn short, the platform runs the batch jobs "
    "for billing and reporting. Every new service should be deployed there unless it needs special hardware."
)


def _fw_body(sent: str) -> str:
    return (
        "FYI.\n\n\nINTERNAL\n\n\nFrom: Alex MORGAN <alex@corp.example>\n\nSent: " + sent + "\n\n"
        "To: Chris LEE <chris@corp.example>\n\nSubject: RE: APP.PLATFORM\n\n\n\n" + DAN.replace("\n", "\n\n")
    )


def _mailbox(d, with_original: bool):
    d.mkdir(parents=True, exist_ok=True)
    if with_original:
        make_eml(
            d / "0.eml",
            subject="RE: APP.PLATFORM",
            frm="Alex MORGAN <alex@corp.example>",
            to=["chris@corp.example"],
            date=ORIG,
            body=DAN,
        )
        # Same sender, same text a week earlier: must not be taken for the quoted mail.
        make_eml(
            d / "0b.eml",
            subject="RE: APP.PLATFORM",
            frm="Alex MORGAN <alex@corp.example>",
            to=["chris@corp.example"],
            date=ORIG - timedelta(days=7),
            body=DAN,
        )
    fw_id = make_eml(
        d / "1.eml",
        subject="FW: APP.PLATFORM",
        frm="Chris LEE <chris@corp.example>",
        to=["taro@contoso.com", "sam@corp.example"],
        date=ORIG + timedelta(days=46),
        body=_fw_body("30 July 2026 15:48"),
    )
    make_eml(
        d / "2.eml",
        subject="RE: FW: APP.PLATFORM",
        frm="Sam WU <sam@corp.example>",
        to=["chris@corp.example"],
        cc=["taro@contoso.com", "new.person@corp.example"],
        date=ORIG + timedelta(days=47),
        refs=fw_id,
        body="Thanks Chris, very useful.\n\nFrom: Chris LEE <chris@corp.example>\nSent: Monday, September 14, 2026 "
        "3:48 PM\nTo: Taro <taro@contoso.com>; Sam WU <sam@corp.example>\nSubject: FW: APP.PLATFORM\n\n"
        + _fw_body("Thursday, July 30, 2026 3:48 PM"),
    )
    return d


def _by_subject(ws):
    return {r["subject"]: r for r in message_index(ws).all()}


def test_forward_keeps_what_it_forwards(ws, tmp_path):
    import_eml(ws, [str(_mailbox(tmp_path / "eml", with_original=False))], log=quiet)
    prepare_batches(ws, log=quiet)
    batch = ws.path("work/labeling/batch_001.md").read_text(encoding="utf-8")
    assert "FYI." in batch and "runs the batch jobs for billing" in batch
    assert "--- quoted: Alex MORGAN <alex@corp.example> | 30 July 2026 15:48 | RE: APP.PLATFORM ---" in batch
    # The reply quotes the forward (exported) -> pointer; Dan's mail is not exported -> kept once per message.
    msgs = _by_subject(ws)
    fw, re_ = msgs["FW: APP.PLATFORM"], msgs["RE: FW: APP.PLATFORM"]
    assert f"= message {fw['id']}, exported separately" in batch
    assert "[added to the conversation here: new.person@corp.example]" in batch

    # interactive review shows the forwarded text too
    labels = load_labels(ws)
    for mid in (fw["id"], re_["id"]):
        set_label(labels, mid, ["infra"], "proposed", "copilot", 0.5, "test")
    save_labels(ws, labels)
    shown = []
    interactive_review(ws, input_fn=lambda _: "q", out=shown.append)
    assert any("batch jobs" in s for s in shown)

    # KB selection for the thread: Dan's text appears once, not in both messages.
    assert fw["thread_id"] == re_["thread_id"]
    labels = load_labels(ws)
    for mid in (fw["id"], re_["id"]):
        set_label(labels, mid, ["infra"], "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)
    kb.prepare_select(ws, log=quiet)
    sel = ws.path("work/kb_select/batch_001.md").read_text(encoding="utf-8")
    assert sel.count("batch jobs") == 1
    assert f"= message {fw['id']}, exported separately" in sel


def test_reply_points_to_exported_original(ws, tmp_path):
    import_eml(ws, [str(_mailbox(tmp_path / "eml", with_original=True))], log=quiet)
    msgs = _by_subject(ws)
    fw = msgs["FW: APP.PLATFORM"]
    originals = sorted(
        (r for r in message_index(ws).all() if r["subject"] == "RE: APP.PLATFORM"), key=lambda r: r["date"]
    )
    week_before, orig = originals
    h = History(ws)
    _, segs = split(ws.path(fw["path"]).read_text(encoding="utf-8"))
    assert h.match(segs[0], exclude=fw["id"]) == orig["id"]  # 15:48 local = 07:48 UTC; the older copy is ruled out
    text = h.render(fw, ws.path(fw["path"]).read_text(encoding="utf-8").split("---", 2)[2])
    assert "batch jobs" not in text and f"= message {orig['id']}" in text
    assert week_before["id"] not in text
    assert ws.path(history.STATE).exists()

    st = history.status(ws)
    assert st["already_exported"] == 3 and st["kept"] == 0 and st["messages_quoted_elsewhere"] == 2
    assert main(["-w", str(ws.root), "history", "show", fw["id"]]) == 0


def test_split_formats_and_dates():
    own, segs = split(
        "Reply.\n\n**From:** Bob <b@x.com> **Sent:** Monday, July 27, 2026 1:00 PM **To:** me **Subject:** hi\n\nold"
    )
    assert own == "Reply." and segs[0].sender["email"] == "b@x.com" and segs[0].subject == "hi"
    own, segs = split("ok\n\nOn Thu, Jul 30, 2026 at 3:48 PM Dan <dan@x.com> wrote:\n> line1\n>> deeper\n")
    assert own == "ok" and segs[0].text == "line1\n> deeper" and segs[0].dates == [datetime(2026, 7, 30, 15, 48)]
    own, segs = split(
        "Got it.\n\nFrom: Sato <sato@x.example>\nSent: Thursday, October 1, 2026 1:05 PM\nTo: Taro\n"
        "Subject: plan\n\nbody"
    )
    assert own == "Got it." and segs[0].dates == [datetime(2026, 10, 1, 13, 5)] and segs[0].text == "body"
    own, segs = split("Hello\nFrom: the team, thanks for all\nbye")
    assert segs == [] and "From: the team" in own
    assert parse_loose_dt("07/08/2026 10:00") == [datetime(2026, 8, 7, 10, 0), datetime(2026, 7, 8, 10, 0)]
    assert parse_loose_dt("30 July 2026 15:48") == [datetime(2026, 7, 30, 15, 48)]
    assert parse_loose_dt("Monday") == []


# ---------------------------------------------------------------- Simplified Chinese clients


def _fw_body_zh(colon: str) -> str:
    """A forward from Simplified Chinese Outlook: 发件人 / 发送时间 / 收件人 / 主题 headers."""
    return (
        "FYI.\n\n"
        f"发件人{colon} Alex MORGAN <alex@corp.example>\n"
        f"发送时间{colon} 2026年7月30日 星期四 下午 3:48\n"
        f"收件人{colon} Chris LEE <chris@corp.example>\n"
        f"主题{colon} RE: APP.PLATFORM\n\n" + DAN
    )


def test_chinese_outlook_forward_points_to_exported_original(ws, tmp_path):
    d = _mailbox(tmp_path / "eml", with_original=True)
    make_eml(
        d / "3.eml",
        subject="转发: APP.PLATFORM",
        frm="Chris LEE <chris@corp.example>",
        to=["taro@contoso.com"],
        date=ORIG + timedelta(days=50),
        body=_fw_body_zh("\uff1a"),  # full-width colon, as Chinese Outlook writes it
    )
    import_eml(ws, [str(d)], log=quiet)
    msgs = _by_subject(ws)
    zh = msgs["转发: APP.PLATFORM"]
    orig = max((r for r in message_index(ws).all() if r["subject"] == "RE: APP.PLATFORM"), key=lambda r: r["date"])
    own, segs = split(ws.path(zh["path"]).read_text(encoding="utf-8").split("---", 2)[2])
    assert own.strip() == "FYI." and segs[0].sender["email"] == "alex@corp.example"
    assert segs[0].dates == [datetime(2026, 7, 30, 15, 48)]
    assert History(ws).match(segs[0], exclude=zh["id"]) == orig["id"]  # 15:48 at UTC+8 = the exported 07:48 UTC


def test_split_simplified_chinese_formats():
    own, segs = split(_fw_body_zh(":"))
    assert own == "FYI." and segs[0].subject == "RE: APP.PLATFORM" and segs[0].text.startswith("Hi Chris")
    own, segs = split("Thanks\n\n2026年7月30日周四 15:48\uff0cDan <dan@x.com> 写道\uff1a\n> line1\n")
    assert own == "Thanks" and segs[0].sender["email"] == "dan@x.com" and segs[0].text == "line1"
    assert segs[0].dates == [datetime(2026, 7, 30, 15, 48)]
    own, segs = split("See below.\n\n-----原始邮件-----\n发件人: Bob <b@x.com>\n发送时间: 2026年7月27日 13:00\n\nold")
    assert own == "See below." and segs[0].sender["email"] == "b@x.com"
    assert parse_loose_dt("2026年7月30日 星期四 下午3:48") == [datetime(2026, 7, 30, 15, 48)]
    assert parse_loose_dt("2026年7月30日(周四) 上午9:05") == [datetime(2026, 7, 30, 9, 5)]
    assert parse_loose_dt("2026年7月30日 15:48") == [datetime(2026, 7, 30, 15, 48)]


# ---------------------------------------------------------------- text quoted with ">"

ASKED = (
    "Hi Ken,\n\nCould you send the price for 500 units of the new terminal? We need it for the budget round.\n\n"
    "Who signs the contract on your side?\n\nBest regards,\nDan"
)
ADDRESS = "dan.smith@subsidiary.contoso-group.com"
HEADERS = {
    "one line": f"On Thu, Jul 30, 2026 at 3:48 PM Dan Smith <{ADDRESS}> wrote:",
    "wrapped": f"On Thu, Jul 30, 2026 at 3:48 PM Dan Smith <{ADDRESS}>\nwrote:",
    "wrapped address": f"On Thu, 30 Jul 2026 at 15:48, Dan Smith <\n{ADDRESS}> wrote:",
    "wrapped twice": f"On Thu, Jul 30, 2026 at 3:48 PM 'Dan Smith (Payments)' via\nTerminals <{ADDRESS}>\nwrote:",
    "Chinese Gmail": f"Dan Smith <{ADDRESS}> 于2026年7月30日周四 15:48写道\uff1a",
    "Chinese Gmail, wrapped": f"Dan Smith <{ADDRESS}>\n于2026年7月30日周四 15:48写道\uff1a",
    "Chinese Apple Mail": f"在 2026年7月30日\uff0c15:48\uff0cDan Smith <{ADDRESS}> 写道\uff1a",
}


def _quoted(text, marks="> "):
    return "\n".join((marks + ln).rstrip() for ln in text.split("\n"))


@pytest.mark.parametrize("header", HEADERS.values(), ids=HEADERS)
def test_a_quote_is_read_whether_the_answer_is_above_or_below(header):
    quote = f"{header}\n\n{_quoted(ASKED)}"
    for body in (f"40 EUR.\n\n{quote}", f"{quote}\n\n40 EUR."):
        own, (seg,) = split(body)
        assert own == "40 EUR." and seg.text == ASKED
        assert seg.sender["email"] == ADDRESS and seg.dates == [datetime(2026, 7, 30, 15, 48)]


def test_answers_between_quoted_lines_stay_where_they_are():
    body = f"{HEADERS['wrapped']}\n\n> What does it cost?\n\n40 EUR.\n\n> Who signs?\n>\n> Best regards,\n> Dan\n\nMia."
    own, segs = split(body)
    assert own == body and segs == []
    assert own_text(body).endswith("40 EUR.\n\nMia.") and ">" not in own_text(body).split("wrote:")[1]
    assert strip_boilerplate(own).endswith("> Dan\n\nMia.")  # an answer below a sign-off is no signature


def test_quoted_lines_without_a_known_header():
    german = f"Am Do., 30. Juli 2026 um 15:48 Uhr schrieb Dan Smith <{ADDRESS}>:"
    own, (seg,) = split(f"40 EUR.\n\n{german}\n\n{_quoted(ASKED)}\n")
    assert own == f"40 EUR.\n\n{german}" and seg.text == ASKED and seg.sender == {"name": "", "email": ""}
    assert split("> 5% of the calls fail\nis the limit.") == ("> 5% of the calls fail\nis the limit.", [])


def test_no_line_of_a_mail_gets_lost():
    """Every way to put answers around and between quotes of quotes, with every header."""
    heads = [*HEADERS.values(), "-----Original Message-----", "Dan schrieb:", ""]
    layouts = ["{own}\n{head}\n{quote}", "{head}\n{quote}\n{own}", "{head}\n{quote}\n{own}\n{quote2}\n{own2}"]
    for outer in heads:
        for inner in heads:
            for a in layouts:
                for b in layouts:
                    deep = b.format(own="own1x", own2="own2x", head=inner, quote="> q1x\n>\n> q2x", quote2="> q3x")
                    body = a.format(
                        own="own3x", own2="own4x", head=outer, quote=_quoted(deep), quote2=_quoted("q4x\nq5x")
                    )
                    own, segs = split(body)
                    text = "\n".join([own, *(s.text for s in segs)])
                    words = [w for w in body.split() if w.endswith("x")]
                    assert [text.count(w) for w in words] == [1] * len(words), body


@pytest.mark.parametrize("exported", [True, False])
def test_an_answer_below_the_quote_reaches_copilot(ws, tmp_path, exported):
    sent = datetime(2026, 7, 30, 15, 48).astimezone()
    if exported:
        make_eml(tmp_path / "0.eml", subject="Price", frm=f"Dan <{ADDRESS}>", to=["ken@x.com"], date=sent, body=ASKED)
    for n, body in enumerate(
        [f"{HEADERS['wrapped']}\n\n{_quoted(ASKED)}\n\n40 EUR, Mia signs.", f"40 EUR, Mia signs.\n\n{_quoted(ASKED)}"],
        1,
    ):
        frm, date = "Ken <ken@x.com>", sent + timedelta(hours=n)
        make_eml(tmp_path / f"{n}.eml", subject="Re: Price", frm=frm, to=["taro@contoso.com"], date=date, body=body)
    import_eml(ws, [str(tmp_path)], log=quiet)
    hist = History.of(ws)
    for rec in message_index(ws).all()[-2:]:
        text = render_clean(ws, hist, rec, read_message(ws, rec)[1])
        assert text.startswith("40 EUR, Mia signs.")
        assert ("exported separately" in text, "Could you send the price" in text) == (exported, not exported)


def test_triage_and_writing_samples_use_only_my_own_text(ws, tmp_path):
    now = datetime.now().astimezone()
    below = f"{HEADERS['wrapped']}\n\n{_quoted(ASKED)}\n\nWe can do 40 EUR per unit. Could you confirm by Friday?"
    make_eml(
        tmp_path / "1.eml", subject="Re: Price", frm="Ken <ken@x.com>", to=["taro@contoso.com"], date=now, body=below
    )
    make_eml(
        tmp_path / "2.eml", subject="Re: Offer", frm="Taro <taro@contoso.com>", to=["ken@x.com"], date=now, body=below
    )
    forward = "---------- Forwarded message ---------\nFrom: Dan <dan@x.com>\nDate: x\nTo: Ken\n\nPlease approve it."
    make_eml(
        tmp_path / "3.eml", subject="Fwd: Visa", frm="Ken <ken@x.com>", to=["taro@contoso.com"], date=now, body=forward
    )
    import_eml(ws, [str(tmp_path)], log=quiet)
    items = {d["subject"]: d for d in assist.triage(ws, log=quiet)["need_reply"]}
    assert "We can do 40 EUR" in items["Re: Price"]["excerpt"] and "Could you send" not in items["Re: Price"]["excerpt"]
    assert items["Fwd: Visa"]["excerpt"] == "Please approve it."  # forwarded without a comment
    samples = ws.path(assist.style_samples(ws, log=quiet)).read_text(encoding="utf-8")
    assert "We can do 40 EUR" in samples and "Could you send" not in samples


def test_searching_mail_does_not_parse_the_header_of_every_message(ws, tmp_path, monkeypatch):
    """That took three quarters of the time."""
    import_eml(ws, [str(_mailbox(tmp_path / "eml", with_original=True))], log=quiet)
    monkeypatch.setattr("kbmail.textutil.yaml.load", None)
    assert {r["subject"] for r in assist.mail_search(ws, "capacity plan")} == {"RE: APP.PLATFORM"}


def test_a_quote_is_found_among_much_mail_of_the_same_sender(ws):
    texts = [
        "The nightly job failed again, please restart it by hand and tell me when it is through.",
        "Two of the four servers are back, the others need a new disk that arrives on Thursday.",
        "Finance wants the figures by country this time, so we have to split the export by market.",
    ]
    index = message_index(ws)
    for n in range(120):
        date = (ORIG + timedelta(hours=10 * n)).isoformat()
        sender = {"name": "Alex", "email": "alex@corp.example"}
        meta = {"id": f"m{n:03}", "source": "outlook", "date": date, "from": sender, "subject": "Job"}
        write_message(ws, meta, texts[n % 3])
        index.upsert(meta)
    index.save()
    hist = History(ws)

    def found(sent, text):
        return hist.match(history.Segment(sender={"name": "", "email": "alex@corp.example"}, sent=sent, text=text))

    for n in (0, 61, 119):
        for zone in (-8, 0, 5.5, 9):
            local = ORIG + timedelta(hours=10 * n + zone)
            assert found(f"{local:%A, %B %d, %Y %I:%M %p}", texts[n % 3]) == f"m{n:03}"
    for impossible in ("Monday, July 30, 2029 3:48 PM", "0001-01-01 10:00", "9999-12-31 23:59"):
        assert found(impossible, texts[0]) is None
    assert found("Monday", texts[1]) == "m118"  # no date to go by: the last mail with this text
