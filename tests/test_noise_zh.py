from kbmail.noise import is_empty_notice, is_meeting_notice, notice_kind


def test_simplified_chinese_meeting_responses(ws):
    for subject in ("已接受: Weekly", "已拒绝\uff1a Weekly", "暂定: Weekly"):
        assert is_meeting_notice({"subject": subject}), subject
    assert not is_meeting_notice({"subject": "Weekly notes"})
    invite = "\n\n-----原始约会-----\nFrom: Taro\nWhen: Monday\nAgenda"
    assert is_empty_notice(ws, {"subject": "已接受: Weekly"}, "Thanks" + invite)
    assert not is_empty_notice(ws, {"subject": "已拒绝: Weekly"}, "On leave, please send the notes." + invite)


def test_cancellations_are_meeting_notices(ws):
    for subject in ("Canceled: Weekly", "Cancelled: Weekly", "已取消: Weekly", "已取消\uff1a Weekly"):
        assert notice_kind({"subject": subject}) == "cancellation", subject
    assert notice_kind({"message_class": "IPM.Schedule.Meeting.Canceled", "subject": "Weekly"}) == "cancellation"
    assert notice_kind({"message_class": "IPM.Schedule.Meeting.Request", "subject": "Canceled: Weekly"}) is None
    assert notice_kind({"message_class": "IPM.Note", "subject": "Cancelled: the vendor contract"}) is None
    assert is_empty_notice(ws, {"subject": "已取消: Weekly"}, "\r\nINTERNAL\r\n")
    assert not is_empty_notice(ws, {"subject": "Canceled: Weekly"}, "Moving to next week, Sarah is out.")
