"""What keeps Copilot's context small: boilerplate cleanup, thread labels, and raw files built by kbmail alone."""

import json
from datetime import datetime, timedelta

from kbmail import kb
from kbmail.importers import import_eml
from kbmail.labels import THREAD, load_labels, prepare_batches, save_labels, set_label
from kbmail.noise import strip_boilerplate, strip_join_blocks, strip_meeting_links
from kbmail.records import message_index, read_message
from kbmail.textutil import dump_frontmatter, parse_frontmatter
from tests.conftest import CORP_ZOOM_BLOCK, CORP_ZOOM_MARKDOWN, make_eml

quiet = lambda *a, **k: None
CLASSIFICATION = ["(?i)(internal|public|confidential|restricted|highly restricted)"]


# ---------------------------------------------------------------- cleanup


def test_signature_after_sign_off_is_dropped_but_name_kept():
    text = (
        "Hi Taro,\nThe cut-over is on 11-15.\n\nBest regards,\nHanako Sato\nSenior Engineer | Payments\n"
        "Contoso Ltd.\nTel: +81 3 1234 5678\nhttps://contoso.com"
    )
    assert strip_boilerplate(text) == "Hi Taro,\nThe cut-over is on 11-15.\n\nBest regards,\nHanako Sato"
    assert strip_boilerplate("Thanks,\nBob\n--\nBob Smith\nACME Corp") == "Thanks,\nBob"


def test_content_that_only_looks_like_a_sign_off_stays():
    for text in (
        "Thanks!\n\nRollback if error > 2%\nOwner: Ken",  # opening line, not a sign-off
        "Done.\nThanks,\nBob\n\nP.S. the meeting moved to 3pm",
        "Intro\nBest Practices\n- cache keys\n- retries",
        "Plan:\n- step 1\nBest,\nBob\n" + "a long sentence that is clearly content and not a signature " * 3,
    ):
        assert strip_boilerplate(text) == text.strip()


def test_disclaimers_banners_join_blocks_and_classification_lines():
    text = (
        "CAUTION: This email originated from outside of the organization. Do not click links or open "
        "attachments unless you recognize the sender.\n\n"
        "Agenda below.\nInternal\n\n"
        + "_"
        * 80
        + "\nMicrosoft Teams meeting\nJoin on your computer, mobile app or room device\n"
        "[Click here to join the meeting](https://teams.microsoft.com/l/meetup-join/x)\n"
        "Meeting ID: 123 456 789\nPasscode: abc\nDownload Teams | Join on the web\n"
        "Learn More | Meeting options\n" + "_" * 80 + "\n\nAfter the call we decide.\n\n"
        "This email and any attachments are confidential and intended solely for the addressee. If you "
        "have received this email in error please notify the sender."
    )
    assert strip_boilerplate(text, boilerplate_lines=CLASSIFICATION) == "Agenda below.\n\nAfter the call we decide."
    assert strip_boilerplate("Plan A.\n\nSent from my iPhone", ["(?i)^sent from my"]) == "Plan A."


def test_company_zoom_template_is_dropped_in_text_and_markdown_form():
    text = "Agenda: walk through the frame changes.\n\n" + CORP_ZOOM_BLOCK + "\nPlease bring the diagrams."
    out = "Agenda: walk through the frame changes.\n\nPlease bring the diagrams."
    assert strip_join_blocks(text) == out
    assert strip_join_blocks(text.replace("\n", "\r\n")) == out.replace("\n", "\r\n")  # Outlook's Item.Body
    assert strip_join_blocks(CORP_ZOOM_BLOCK).strip() == ""
    assert strip_join_blocks("Agenda.\n" + CORP_ZOOM_BLOCK, "[join info removed]") == "Agenda.\n[join info removed]\n"
    md = "Agenda.\n\n" + CORP_ZOOM_MARKDOWN + "\n\nPlease bring the diagrams."
    assert strip_boilerplate(md) == "Agenda.\n\nPlease bring the diagrams."


def test_standard_zoom_and_newer_teams_invites_are_dropped():
    zoom = (
        "Quick sync on the cut-over.\n\nTaro Yamada is inviting you to a scheduled Zoom meeting.\n\n"
        "Join Zoom Meeting\nhttps://contoso.zoom.us/j/12345678901?pwd=abc\n\nMeeting ID: 123 4567 8901\n"
        "Passcode: 123456\n\n---\n\nOne tap mobile\n+15555550100,,12345678901#,,,,*123456# US\n\n---\n\n"
        "Dial by your location\n• +1 555 555 0100 US\n\nFind your local number: https://contoso.zoom.us/u/abc\n\n"
        "---\n\nJoin by SIP\n• 12345678901@zoomcrc.com\n\nJoin by H.323\n• 192.0.2.11 (US West)\n"
        "Meeting ID: 123 4567 8901\nPasscode: 123456\n"
    )
    assert strip_join_blocks(zoom).strip() == "Quick sync on the cut-over."
    rule = "_" * 80
    teams = (
        f"Decide the rollout date.\n{rule}\nMicrosoft Teams meeting\n"
        "Join: https://teams.microsoft.com/l/meetup-join/19%3ameeting_x\nMeeting ID: 123 456 789 012\n"
        f"Passcode: abc123\n{'_' * 32}\nNeed help? | System reference\nDial in by phone\n"
        "+1 555-555-0100,,123456789# United States\nFind a local number\nPhone conference ID: 123 456 789#\n"
        "Join on a video conferencing device\nTenant key: teams@vc.contoso.com\nVideo ID: 123 456 789 0\n"
        f"More info\nFor organizers: Meeting options | Reset dial-in PIN\n{rule}\n\nAfter the call we decide."
    )
    assert strip_join_blocks(teams) == "Decide the rollout date.\n\nAfter the call we decide."


def test_meeting_links_in_a_location_become_the_platform_name():
    assert strip_meeting_links("https://contoso.zoom.us/j/12345678901?pwd=AbCd") == "Zoom"
    assert strip_meeting_links("Room 5; https://teams.microsoft.com/l/meetup-join/19%3a") == "Room 5; Microsoft Teams"
    assert (
        strip_meeting_links("Room 5 / https://contoso.example.com/agenda")
        == "Room 5 / https://contoso.example.com/agenda"
    )


def test_lines_that_only_look_like_join_fields_stay():
    for text in (
        "Host: Contoso Bank\nVenue: Hall 2\nPlease register by Friday.",
        "Password: sent separately by SMS.\nThe server is ready.",
        "Join us for the team lunch on Friday.",
        "Meeting notes:\nHost the demo in room 2.",
    ):
        assert strip_join_blocks(text) == text


def test_quoted_messages_are_cleaned_on_their_own_and_markers_kept():
    text = (
        "See below.\nThanks, Sarah\n\n[added to the conversation here: Ken <ken@x.com>]\n\n"
        "--- quoted: Ken | Mon | Plan ---\nThe plan is X.\n\nKind regards\nKen\nVendor Inc\n+1 555 1234\n\n"
        "[quoted: Bob | Sun | Plan = message m1, exported separately]"
    )
    assert strip_boilerplate(text) == (
        "See below.\nThanks, Sarah\n\n[added to the conversation here: Ken <ken@x.com>]\n\n"
        "--- quoted: Ken | Mon | Plan ---\nThe plan is X.\n\nKind regards\nKen\n\n"
        "[quoted: Bob | Sun | Plan = message m1, exported separately]"
    )


def _signed_mail(tmp_path):
    d = tmp_path / "eml"
    d.mkdir()
    make_eml(
        d / "a.eml",
        subject="Billing export format",
        frm="Hanako Sato <hanako@contoso.com>",
        to=["taro@contoso.com"],
        body="Hi Taro,\nThe billing export moves to CSV in December.\n\nBest regards,\nHanako\n"
        "Billing Team Lead\nContoso Ltd.\nMobile: +81 90 1234 5678\n\n"
        "This message is confidential and intended only for the named recipient.",
    )
    return d


def test_label_batches_carry_no_boilerplate(ws, tmp_path):
    import_eml(ws, [str(_signed_mail(tmp_path))], log=quiet)
    batch = ws.path(prepare_batches(ws, log=quiet)[0]).read_text(encoding="utf-8")
    assert "moves to CSV in December" in batch and "Hanako" in batch
    assert "Mobile:" not in batch and "confidential" not in batch


def test_cleanup_can_be_turned_off(ws, tmp_path, monkeypatch):
    monkeypatch.setenv("KBMAIL_CLEANUP__BOILERPLATE", "false")
    import_eml(ws, [str(_signed_mail(tmp_path))], log=quiet)
    batch = ws.path(prepare_batches(ws, log=quiet)[0]).read_text(encoding="utf-8")
    assert "Mobile:" in batch


# ---------------------------------------------------------------- thread labels


def _by_subject(ws):
    return {r["subject"]: r for r in message_index(ws).all()}


def _confirm(ws, mid, areas):
    labels = load_labels(ws)
    set_label(labels, mid, areas, "confirmed", "user", 1.0, "test")
    save_labels(ws, labels)


def test_replies_take_the_confirmed_labels_of_their_thread(ws, mailbox):
    import_eml(ws, [str(mailbox)], log=quiet)
    msgs = _by_subject(ws)
    root, reply = msgs["Payment API cut-over plan"]["id"], msgs["RE: Payment API cut-over plan"]["id"]
    _confirm(ws, root, ["payments"])
    prepare_batches(ws, log=quiet)
    lab = load_labels(ws)[reply]
    assert lab["labels"] == ["payments"] and lab["status"] == "auto" and lab["source"] == THREAD
    batched = {i for b in ws.load_json("state/label_batches.json")["open"].values() for i in b["ids"]}
    assert reply not in batched and len(batched) == 3  # only the other threads go to Copilot

    _confirm(ws, root, ["payments", "infra"])  # the user corrects the thread: the reply follows
    prepare_batches(ws, log=quiet)
    assert load_labels(ws)[reply]["labels"] == ["payments", "infra"]


def test_disagreeing_thread_or_setting_off_sends_replies_back_to_copilot(ws, tmp_path):
    d = tmp_path / "eml"
    d.mkdir()
    now = datetime.now().astimezone()
    root = make_eml(
        d / "1.eml",
        subject="Plan",
        frm="A <a@contoso.com>",
        to=["taro@contoso.com"],
        body="x",
        date=now - timedelta(days=3),
    )
    for n in (2, 3):
        make_eml(
            d / f"{n}.eml",
            subject="RE: Plan",
            frm="A <a@contoso.com>",
            to=["taro@contoso.com"],
            body=f"reply {n}",
            refs=root,
            date=now - timedelta(days=3 - n + 1),
        )
    import_eml(ws, [str(d)], log=quiet)
    ids = [r["id"] for r in sorted(message_index(ws).all(), key=lambda r: r["date"])]
    _confirm(ws, ids[0], ["payments"])
    prepare_batches(ws, log=quiet)
    assert load_labels(ws)[ids[2]]["source"] == THREAD
    _confirm(ws, ids[1], ["infra"])  # the thread no longer agrees
    prepare_batches(ws, log=quiet)
    assert ids[2] not in load_labels(ws)  # back in the Copilot queue

    _confirm(ws, ids[1], ["payments"])
    prepare_batches(ws, log=quiet)
    assert load_labels(ws)[ids[2]]["source"] == THREAD
    ws.path("kbmail.yaml").write_text(
        ws.path("kbmail.yaml").read_text(encoding="utf-8") + "\nlabeling:\n  inherit_thread: false\n", "utf-8"
    )
    from kbmail.workspace import Workspace

    ws2 = Workspace(ws.root)
    prepare_batches(ws2, log=quiet)
    assert ids[2] not in load_labels(ws2)


def test_old_rule_labels_are_relabeled_and_teams_and_subject_only_threads_left_alone(ws, mailbox):
    import_eml(ws, [str(mailbox)], log=quiet)
    msgs = _by_subject(ws)
    root, reply = msgs["Payment API cut-over plan"], msgs["RE: Payment API cut-over plan"]
    labels = load_labels(ws)
    set_label(labels, reply["id"], ["others"], "auto", "rule", None, "rules: r1")
    save_labels(ws, labels)
    _confirm(ws, root["id"], ["payments"])
    # A Teams chat-day and a mail without a conversation id in the same thread are never inherited.
    idx = message_index(ws)
    for rec, extra in ((msgs["Weekly newsletter"], {"source": "teams"}), (msgs["Billing system migration"], {})):
        idx.upsert({**rec, **extra, "thread_id": root["thread_id"], "conversation_id": "" if not extra else "c"})
    idx.save()
    prepare_batches(ws, log=quiet)
    labels = load_labels(ws)
    # A label from the keyword rules of earlier versions is dropped; here the thread then labels the reply.
    assert labels[reply["id"]]["source"] == "thread" and labels[reply["id"]]["labels"] == ["payments"]
    assert msgs["Weekly newsletter"]["id"] not in labels and msgs["Billing system migration"]["id"] not in labels


# ---------------------------------------------------------------- raw files assembled by kbmail


def _assembled_thread(ws, tmp_path):
    """A selected and converted two-message thread (no images); returns (eml dir, root id, tid)."""
    d = tmp_path / "eml"
    d.mkdir()
    now = datetime.now().astimezone()
    root = make_eml(
        d / "1.eml",
        subject="Payment retries",
        frm="Sarah <sarah@contoso.com>",
        to=["taro@contoso.com"],
        body="Retries back off 2s, 4s, 8s.",
        date=now - timedelta(days=3),
    )
    make_eml(
        d / "2.eml",
        subject="RE: Payment retries",
        frm="Taro <taro@contoso.com>",
        to=["sarah@contoso.com"],
        body="Agreed, max 3 retries.",
        refs=root,
        date=now - timedelta(days=2),
    )
    import_eml(ws, [str(d)], log=quiet)
    for r in message_index(ws).all():
        _confirm(ws, r["id"], ["payments"])
    kb.prepare_select(ws, log=quiet)
    b = next(iter(ws.load_json(kb.SELECT_BATCHES)["open"].values()))
    tid = b["threads"][0]
    ws.path(b["result"]).write_text(
        json.dumps({"thread": tid, "decision": "select", "title": "Payment retry policy", "topics": ["retries"]}),
        "utf-8",
    )
    kb.import_select(ws, log=quiet)
    assert kb.convert(ws, log=quiet)["converted"] == 1  # assembles the raw file too
    return d, root, tid


def _raw(ws, tid):
    return parse_frontmatter(ws.path(ws.load_json(kb.CONVERTED)[tid]["raw_target"]).read_text(encoding="utf-8"))


def test_raw_file_is_built_without_copilot(ws, tmp_path):
    _, _, tid = _assembled_thread(ws, tmp_path)
    meta, body = _raw(ws, tid)
    assert meta["title"] == "Payment retry policy" and meta["topics"] == ["retries"]
    assert body.lstrip().startswith(f"# Payment retry policy\n\n{kb.GENERATED_MARK}\n\n## Conversation\n")
    assert "Retries back off 2s, 4s, 8s." in body and "Agreed, max 3 retries." in body
    assert kb.assemble(ws, log=quiet) == {"assembled": 0, "unchanged": 1, "waiting": 0}


def test_new_messages_rebuild_the_raw_file(ws, tmp_path):
    d, root, tid = _assembled_thread(ws, tmp_path)
    make_eml(
        d / "3.eml",
        subject="RE: Payment retries",
        frm="Sarah <sarah@contoso.com>",
        to=["taro@contoso.com"],
        body="Update: max 5 retries for card payments.",
        refs=root,
    )
    before = {r["id"] for r in message_index(ws).all()}
    import_eml(ws, [str(d)], log=quiet)
    (new_id,) = {r["id"] for r in message_index(ws).all()} - before
    _confirm(ws, new_id, ["payments"])
    kb.prepare_select(ws, log=quiet)
    b = next(iter(ws.load_json(kb.SELECT_BATCHES)["open"].values()))
    ws.path(b["result"]).write_text(json.dumps({"thread": tid, "decision": "select", "title": "x"}), "utf-8")
    kb.import_select(ws, log=quiet)
    kb.convert(ws, log=quiet)
    meta, body = _raw(ws, tid)
    assert new_id in meta["message_ids"] and "Update: max 5 retries for card payments." in body
    assert body.count(kb.GENERATED_MARK) == 1


def test_raw_file_from_an_earlier_version_keeps_its_summary_until_the_thread_changes(ws, tmp_path):
    _, _, tid = _assembled_thread(ws, tmp_path)
    conv = ws.load_json(kb.CONVERTED)
    e = conv[tid]
    raw = ws.path(e["raw_target"])
    meta, _ = _raw(ws, tid)
    old = "# Payment retry policy\n\n## Summary\nExponential backoff.\n\n<!-- kbmail: old mark -->\n\n## Conversation\n"
    raw.write_text(dump_frontmatter(meta, old), encoding="utf-8")
    del e["rendered"]  # as written by /kb-format + `kb assemble` of earlier versions
    e["formatted"] = True
    ws.save_json(kb.CONVERTED, conv)
    ws.path(kb.CONVERT_DIR, tid, "summary.md").write_text("## Summary\nleft over\n", encoding="utf-8")
    assert kb.assemble(ws, log=quiet)["unchanged"] == 1
    assert "## Summary\nExponential backoff." in raw.read_text(encoding="utf-8")
    assert kb.assemble(ws, force=True, log=quiet)["assembled"] == 1
    assert "## Summary" not in raw.read_text(encoding="utf-8")
    assert not ws.path(kb.CONVERT_DIR, tid, "summary.md").exists()
    assert "formatted" not in ws.load_json(kb.CONVERTED)[tid]


def test_fixed_image_description_rebuilds_the_raw_file(ws, tmp_path):
    from kbmail import images

    _, _, tid = _assembled_thread(ws, tmp_path)
    conv = ws.load_json(kb.CONVERTED)
    src = ws.path(kb.CONVERT_DIR, tid, "thread.src.md")
    src.write_text(src.read_text(encoding="utf-8") + "\n[[IMAGE:img_0123456789]]\n", encoding="utf-8")
    conv[tid]["images"] = ["img_0123456789"]
    ws.save_json(kb.CONVERTED, conv)
    reg = images.load(ws)
    reg["img_0123456789"] = {"type": "image", "status": "described", "description": "Retry timeline v1"}
    images.save(ws, reg)
    assert kb.assemble(ws, log=quiet)["assembled"] == 1
    reg["img_0123456789"]["description"] = "Retry timeline v2"
    images.save(ws, reg)
    assert kb.assemble(ws, log=quiet)["assembled"] == 1
    assert "Retry timeline v2" in _raw(ws, tid)[1]
    assert kb.assemble(ws, log=quiet)["assembled"] == 0


def test_quote_points_to_the_quoted_mail_not_to_a_later_one_with_the_same_signature(ws, tmp_path):
    """Fingerprints probe content: two short mails from one sender share mostly signature and disclaimer."""
    d = tmp_path / "eml"
    d.mkdir()
    t0 = datetime(2026, 10, 16, 23, 40, tzinfo=datetime.now().astimezone().tzinfo)
    sig = (
        "\n\nBest regards,\nSarah Tanaka\nSenior Engineer, Payments\nContoso Ltd. | 1-2-3 Marunouchi, Tokyo\n"
        "Tel: +81 3 1234 5678 | Mobile: +81 90 1234 5678\n\nThis email and any attachments are confidential "
        "and intended solely for the use of the addressee. If you have received this email in error, please "
        "notify the sender immediately and delete it."
    )
    first = "Hi,\nWe go ahead on 2026-11-22 with the cut-over." + sig
    root = make_eml(
        d / "1.eml",
        subject="Cut-over",
        frm="Sarah Tanaka <sarah@contoso.com>",
        to=["taro@contoso.com"],
        body=first,
        date=t0,
    )
    make_eml(
        d / "2.eml",
        subject="RE: Cut-over",
        frm="Taro Yamada <taro@contoso.com>",
        to=["sarah@contoso.com"],
        refs=root,
        date=t0 + timedelta(hours=3),
        body="Agreed.\n\nFrom: Sarah Tanaka <sarah@contoso.com>\n"
        f"Sent: {t0.strftime('%A, %B %d, %Y %I:%M %p')}\nTo: Taro Yamada\nSubject: Cut-over\n\n" + first,
    )
    # Later mail by the same sender, exactly six hours after the first (a plausible time-zone shift).
    make_eml(
        d / "3.eml",
        subject="RE: Cut-over",
        frm="Sarah Tanaka <sarah@contoso.com>",
        to=["taro@contoso.com"],
        refs=root,
        date=t0 + timedelta(hours=6),
        body="Checklist is in the ticket." + sig,
    )
    import_eml(ws, [str(d)], log=quiet)
    from kbmail.history import History
    from kbmail.records import read_message

    by = {r["subject"] + r["from"]["email"]: r for r in message_index(ws).all()}
    reply = by["RE: Cut-overtaro@contoso.com"]
    _, body = read_message(ws, reply)
    assert f"= message {by['Cut-oversarah@contoso.com']['id']}, exported separately" in History(ws).render(reply, body)


def test_empty_meeting_response_in_a_labeled_thread_stays_noise(ws, tmp_path, monkeypatch):
    from kbmail.workspace import Workspace

    d = tmp_path / "eml"
    d.mkdir()
    root = make_eml(d / "1.eml", subject="Plan review", frm="A <a@contoso.com>", to=["taro@contoso.com"], body="x")
    make_eml(
        d / "2.eml",
        subject="Accepted: Plan review",
        frm="B <b@contoso.com>",
        to=["a@contoso.com"],
        body="",
        refs=root,
    )
    monkeypatch.setenv("KBMAIL_OUTLOOK__SKIP_MEETING_RESPONSES", "false")  # exported by an earlier version
    import_eml(Workspace(ws.root), [str(d)], log=quiet)
    monkeypatch.delenv("KBMAIL_OUTLOOK__SKIP_MEETING_RESPONSES")
    ws = Workspace(ws.root)
    by = _by_subject(ws)
    _confirm(ws, by["Plan review"]["id"], ["payments"])
    prepare_batches(ws, log=quiet)
    lab = load_labels(ws)[by["Accepted: Plan review"]["id"]]
    assert lab["labels"] == ["others"] and lab["source"] == "noise"


def test_eml_cancellation_without_a_note_is_not_imported(ws, tmp_path):
    d = tmp_path / "eml"
    d.mkdir()
    ics = b"BEGIN:VCALENDAR\r\nMETHOD:CANCEL\r\nBEGIN:VEVENT\r\nSUMMARY:Catchup\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    for name, body in (("1.eml", CORP_ZOOM_BLOCK), ("2.eml", "Moving to next week.\n\n" + CORP_ZOOM_BLOCK)):
        make_eml(
            d / name,
            subject="Catchup on status",  # no "Canceled:" prefix: the calendar part says so
            frm="Taro <taro@contoso.com>",
            to=["sarah@contoso.com"],
            body=body,
            attachments=[("invite.ics", ics, "text", "calendar")],
        )
    assert import_eml(ws, [str(d)], log=quiet)["imported"] == 1
    (rec,) = message_index(ws).all()
    meta, body = read_message(ws, rec)
    assert meta["message_class"] == "IPM.Schedule.Meeting.Canceled"
    assert "Moving to next week." in body and "zoom" not in body.lower() and "424242" not in body


# ---------------------------------------------------------------- what the cleanup must not take

LEGAL = (
    "This e-mail is confidential and intended solely for the addressee. If you have received it in error please "
    "notify the sender and delete it."
)
BANNER = (
    "CAUTION: This email originated from outside of the organization. Do not click links or open attachments unless "
    "you recognize the sender."
)


def test_text_after_a_thank_you_in_the_middle_of_a_mail_stays():
    for text in (
        "Hi Dan\nThanks for the update\nCan we move the cut-over to 14 March?\nThe vendor needs two weeks notice",
        "Hi Sarah,\nThank you for confirming\nGo-live is 5 March",
        "Approved.\nThanks Dan\nGo-live is 5 March, budget 10k EUR.",
        "Done.\n\nThanks\n\nNext steps:\n- Ken: rollback\n- Dan: tests",
    ):
        assert strip_boilerplate(text) == text


def test_sentences_about_confidential_mail_outside_companies_and_meetings_stay():
    for text in (
        "Hi,\n\nPlease treat this email as confidential: the merger closes on 5 March and Dan signs.\n\nKen",
        "This message from the vendor says the price is confidential until March: 40 EUR per unit.",
        "This email is confidential and intended only for John and Sarah: we sign on 5 March.",
        "The request came from outside the company: Acme wants 500 units.",
        "Join the meeting on Friday: we decide the 10k budget.",
        "Microsoft Teams meeting recordings are deleted after 90 days from March 1.",
    ):
        assert strip_boilerplate(text) == text and strip_join_blocks(text) == text


def test_footer_and_banner_go_without_the_mail_around_them():
    """Plain-text mail often has no blank lines, so the footer is in the same paragraph as everything else."""
    mail = "Hi Dan,\nThe price is 40 EUR per unit.\nRegards,\nKen"
    assert strip_boilerplate(f"{mail}\n{LEGAL}") == mail
    assert strip_boilerplate(f"{BANNER}\n{mail}\nCONFIDENTIALITY NOTICE:\n{LEGAL}") == mail
    wrapped = (
        "This email and any attachments are\nconfidential and may be legally privileged. If you are not the\n"
        "intended recipient, any disclosure, copying or distribution\nis prohibited."
    )
    assert strip_boilerplate(f"{mail}\n{wrapped}") == mail


def test_text_below_a_join_block_stays_even_with_words_like_teams_or_help():
    block = (
        "Microsoft Teams meeting\nJoin on your computer, mobile app or room device\n"
        "Click here to join the meeting <https://teams.microsoft.com/l/meetup-join/x>\nMeeting ID: 123 456 789\n"
    )
    after = "Our teams need help with the export before that date.\nThe audio archive moves to room 4."
    assert strip_join_blocks("Agenda below.\n" + block + after) == "Agenda below.\n" + after
