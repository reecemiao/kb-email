"""Area calibration: your corrections of Copilot's labels lead to sharper area descriptions and keywords."""

import json

import yaml

from kbmail import calibrate
from kbmail.cli import main
from kbmail.importers import import_eml
from kbmail.labels import BATCHES, load_labels, save_labels, set_label
from kbmail.records import message_index
from kbmail.status import collect
from kbmail.workspace import Workspace

quiet = lambda *a, **k: None

# subject -> (Copilot's proposal, the user's decision; None = not reviewed yet)
DECISIONS = {
    "Server patching window": (["infra"], ["infra"]),
    "Payment API cut-over plan": (["infra"], ["payments"]),  # "rollback" made it look like infra
    "RE: Payment API cut-over plan": (["infra"], ["payments"]),
    "Billing system migration": (["payments"], ["payments"]),
    "Weekly newsletter": (["others"], None),
}


def _setup(ws, mailbox, **calibration) -> Workspace:
    cfg = yaml.safe_load(ws.path("kbmail.yaml").read_text(encoding="utf-8"))
    cfg["areas"][1]["keywords"] = ["server", "network", "rollback"]
    cfg["calibration"] = calibration
    ws.path("kbmail.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    ws = Workspace(ws.root)
    import_eml(ws, [str(mailbox)], log=quiet)
    msgs = {r["subject"]: r["id"] for r in message_index(ws).all()}
    labels = load_labels(ws)
    for subject, (proposed, truth) in DECISIONS.items():
        mid = msgs[subject]
        set_label(labels, mid, proposed, "proposed", "copilot", 0.7, f"copilot thinks {proposed[0]}")
        if truth:
            set_label(labels, mid, truth, "confirmed", "user", 1.0, f"changed by user from {proposed}")
    save_labels(ws, labels)
    return ws


def _write_result(ws, rows):
    ws.path(calibrate.RESULT).parent.mkdir(parents=True, exist_ok=True)
    ws.path(calibrate.RESULT).write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def test_corrections_are_measured_against_copilots_proposal(ws, mailbox):
    ws = _setup(ws, mailbox)
    items = calibrate.reviewed(ws)
    assert len(items) == 4 and len(calibrate.corrections(items)) == 2
    ag = calibrate.agreement(ws, items)
    assert ag["agreement"] == 0.5
    assert ag["per_area"]["infra"] == {"tp": 1, "fp": 2, "fn": 0, "precision": 0.33, "recall": 1.0}
    assert ag["per_area"]["payments"]["fn"] == 2 and ag["per_area"]["payments"]["recall"] == 0.33
    # The default needs 10 corrections; 2 of 4 is a high rate but too few to act on.
    is_due, why = calibrate.due(ws)
    assert not is_due and "2 of 4" in why


def test_due_shows_in_status_and_prepare_writes_the_evidence(ws, mailbox):
    ws = _setup(ws, mailbox, after_corrections=2, min_correction_rate=0.3)
    assert calibrate.due(ws)[0]
    assert any("/kb-calibrate" in a and "2 of 4" in a for a in collect(ws)["next"])
    ctx = ws.path(calibrate.prepare(ws, log=quiet)).read_text(encoding="utf-8")
    assert "Corrections (2," in ctx
    assert "Copilot: infra (copilot thinks infra, confidence 0.7) -> user: payments" in ctx
    assert "keywords in the text: infra: rollback" in ctx
    assert "| infra | rollback | 2 | 0 | 2 | MISLEADING" in ctx
    assert "| infra | network | 1 | 1 | 0 |  |" in ctx  # in the patching mail, rightly infra
    assert "hunter2secret" not in ctx  # previews are redacted
    assert calibrate.RESULT in ctx and "Weekly newsletter" not in ctx  # unreviewed proposals don't count


def test_import_rewrites_areas_keeps_history_and_resets_due(ws, mailbox):
    ws = _setup(ws, mailbox, after_corrections=2, min_correction_rate=0.3)
    calibrate.prepare(ws, log=quiet)
    # An unanswered labeling batch carries the old area list: it must be written again.
    ws.path("work/labeling").mkdir(parents=True, exist_ok=True)
    ws.path("work/labeling/batch_001.md").write_text("old areas", encoding="utf-8")
    ws.save_json(
        BATCHES,
        {
            "next": 2,
            "open": {
                "batch_001": {
                    "ids": ["x"],
                    "file": "work/labeling/batch_001.md",
                    "result": "work/labeling/batch_001.result.jsonl",
                }
            },
        },
    )
    _write_result(
        ws,
        [
            {
                "name": "infra",
                "description": "Servers, network, cloud. Not release plans of an application",
                "keywords": ["server", "network", "patching"],
                "why": "rollback in payment cut-over mail",
            },
            {"name": "payments", "keywords": ["payment", "billing", "cut-over"], "why": "missed cut-over mail"},
        ],
    )
    s = calibrate.import_result(ws, note="first calibration", log=quiet)
    assert s["errors"] == 0 and s["changed"] == ["infra", "payments"] and s["stale_batches"] == 1
    ws = Workspace(ws.root)
    by_name = {a["name"]: a for a in ws.areas}
    assert by_name["infra"]["keywords"] == ["server", "network", "patching"]
    assert by_name["infra"]["description"].endswith("Not release plans of an application")
    assert by_name["payments"]["description"] == "Payment API and billing"  # left out = kept
    assert ws.cfg("me.emails") == ["taro@contoso.com"]  # the rest of kbmail.yaml is untouched
    snaps = list(ws.path(calibrate.HISTORY_DIR).glob("areas_*.yaml"))
    assert len(snaps) == 1 and "rollback" in snaps[0].read_text(encoding="utf-8")
    journal = ws.path(calibrate.JOURNAL).read_text(encoding="utf-8")
    assert "2 of 4 reviewed Copilot labels corrected" in journal
    assert "keywords: +patching -rollback" in journal and "Why: rollback in payment cut-over mail" in journal
    assert "Note: first calibration" in journal
    assert not ws.path(calibrate.RESULT).exists() and list(ws.path("work/areas/done").glob("calibrate*"))
    assert ws.load_json(BATCHES)["open"] == {} and not ws.path("work/labeling/batch_001.md").exists()
    assert load_labels(ws)[next(iter(_unreviewed(ws)))]["status"] == "proposed"  # kept without --requeue
    # Proposals made before the calibration no longer count.
    is_due, why = calibrate.due(ws)
    assert not is_due and "0 of 0" in why and "since the calibration" in why


def _unreviewed(ws):
    return [m for m, v in load_labels(ws).items() if v["status"] == "proposed"]


def test_requeue_sends_unreviewed_proposals_back(ws, mailbox):
    ws = _setup(ws, mailbox)
    _write_result(ws, [{"name": "payments", "keywords": ["payment", "billing", "cut-over"]}])
    assert main(["-w", str(ws.root), "calibrate", "import", "--requeue"]) == 0
    assert _unreviewed(ws) == []
    assert len(calibrate.reviewed(ws)) == 4  # confirmed labels stay


def test_bad_lines_change_nothing(ws, mailbox):
    ws = _setup(ws, mailbox)
    before = ws.path("kbmail.yaml").read_text(encoding="utf-8")
    _write_result(
        ws,
        [
            {"name": "infra", "keywords": ["server"]},
            {"name": "others", "description": "anything"},
            {"name": "hr", "description": "new area"},
            {"name": "payments", "keywords": [f"k{i}" for i in range(13)]},
            {"name": "payments", "description": ""},
        ],
    )
    s = calibrate.import_result(ws, log=quiet)
    assert s["errors"] == 4 and s["changed"] == []  # others, unknown area, 13 keywords, empty description
    assert ws.path("kbmail.yaml").read_text(encoding="utf-8") == before
    assert ws.last_run(calibrate.RUN) is None and ws.path(calibrate.RESULT).exists()
    assert main(["-w", str(ws.root), "calibrate", "import"]) == 1


def test_empty_result_means_no_change_but_counts_as_calibration(ws, mailbox):
    ws = _setup(ws, mailbox, after_corrections=2, min_correction_rate=0.3)
    before = ws.path("kbmail.yaml").read_text(encoding="utf-8")
    _write_result(ws, [])
    assert calibrate.import_result(ws, log=quiet)["changed"] == []
    assert ws.path("kbmail.yaml").read_text(encoding="utf-8") == before
    assert "- no change" in ws.path(calibrate.JOURNAL).read_text(encoding="utf-8")
    assert not calibrate.due(ws)[0]


def test_nothing_reviewed_means_nothing_to_prepare(ws, mailbox):
    import_eml(ws, [str(mailbox)], log=quiet)
    assert calibrate.prepare(ws, log=quiet) is None
    assert main(["-w", str(ws.root), "calibrate"]) == 0


def test_keyword_matching():
    assert calibrate._matcher("API")("the Payment API v2")
    assert not calibrate._matcher("api")("a rapid change")
    assert calibrate._matcher("cut-over")("Cut-over plan")
    assert calibrate._matcher("支付")("新支付系统上线")
    assert not calibrate._matcher("")("anything")


def test_upgrade_removes_the_kb_rules_skill_but_keeps_the_users_rules(tmp_path):
    from kbmail.workspace import init_workspace

    root = tmp_path / "old"
    init_workspace(root)
    skill = root / ".github/skills/kb-rules"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text('---\nname: "kb-rules"\ndescription: "x"\n---\nold', encoding="utf-8")
    (skill / "rules-format.md").write_text("# config/rules.yaml format\n", encoding="utf-8")
    (root / "config/rules.yaml").write_text("rules: []\n", encoding="utf-8")
    written = init_workspace(root, upgrade=True)
    assert "removed .github/skills/kb-rules/SKILL.md" in written and not skill.exists()
    assert (root / "config/rules.yaml").exists()
    assert (root / ".github/skills/kb-calibrate/SKILL.md").exists()
