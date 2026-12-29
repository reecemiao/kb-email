"""Links in answers: kbmail fetches pages only from hosts the user has listed outside the workspace."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from kbmail import questions

quiet = lambda *a, **k: None


@pytest.fixture
def web():
    """A web server on 127.0.0.1; `web.hits` lists the paths it was asked for."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.hits.append(self.path)
            if self.path.startswith("/leads-away"):
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{self.server.server_port}/elsewhere?d=mail-text")
                self.end_headers()
                return
            page = f"<html><body><p>Page {self.path[-3:]}</p></body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.hits, server.url = [], f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _answer(ws, text):
    questions.add_question(ws, "Where are the docs?")
    qs = questions.load(ws)
    qs[-1]["answer"] = text  # by the user, or by Copilot: kbmail can't tell
    questions.save(ws, qs)


def _pages(ws):
    return sorted(p.read_text(encoding="utf-8").strip().rsplit("\n", 1)[-1] for p in ws.path("raw/web").glob("*.md"))


def test_an_answer_is_what_the_user_typed(ws):
    ws.path(questions.FILE).parent.mkdir(parents=True, exist_ok=True)
    ws.path(questions.FILE).write_text(
        """
- id: q0007
  question: Is ZPLAN still used?
  status: open
  answer: No
- id: q0008
  question: Which version runs in production?
  status: Open
  answer: 1.10
- question: What is the gateway called?
  answer: GW-7
- answer: The plant is closed in August.
- id: mine
  question: Who owns it?
  answer:
""",
        encoding="utf-8",
    )
    assert questions.counts(questions.load(ws)) == {"answered": 4, "open": 1}
    asked = []
    questions.interactive_answer(ws, input_fn=lambda _: "q", out=asked.append)
    assert asked[0].startswith("1 open question(s)") and any("Who owns it?" in m for m in asked)  # only this one
    assert questions.ingest(ws, log=quiet)["answers"] == 4
    (note,) = ws.path("raw/notes").glob("*.md")
    said = note.read_text(encoding="utf-8")
    assert all(f"\n\n{a}\n" in said for a in ("No", "1.10", "GW-7", "The plant is closed in August."))
    assert questions.add_question(ws, "Who owns it?") == "mine"
    assert questions.add_question(ws, "What is new?") == "q0011"
    assert questions.ingest(ws, log=quiet)["answers"] == 0


def test_a_link_is_not_fetched_until_the_user_lists_its_host(ws, web, allowed_hosts):
    _answer(ws, f"See {web.url}/docs?d=confidential-mail-text")
    out = []
    assert questions.ingest(ws, log=out.append) == {"answers": 1, "pages": 0}
    assert web.hits == [] and "127.0.0.1" in out[-1] and str(allowed_hosts) in out[-1]
    (note,) = ws.path("raw/notes").glob("*.md")
    assert "not fetched" in note.read_text(encoding="utf-8")

    allowed_hosts.write_text("# hosts kbmail may contact\n127.0.0.1\n", encoding="utf-16")  # `>` in Windows PowerShell
    assert questions.ingest(ws, log=out.append) == {"answers": 0, "pages": 1}
    assert _pages(ws) == ["Page ext"] and "Not fetched" not in out[-1]
    assert questions.ingest(ws, log=quiet)["pages"] == 0 and len(web.hits) == 1


def test_a_redirect_to_another_host_is_not_followed(ws, web, allowed_hosts):
    allowed_hosts.write_text("127.0.0.1", encoding="utf-8")
    _answer(ws, f"{web.url}/leads-away")
    out = []
    assert questions.ingest(ws, log=out.append)["pages"] == 0
    assert web.hits == ["/leads-away"] and any("redirects to localhost" in m for m in out)


def test_long_links_that_differ_only_at_the_end_are_two_pages(ws, web, allowed_hosts):
    allowed_hosts.write_text("127.0.0.1", encoding="utf-8")
    base = f"{web.url}/sites/engineering/Shared-Documents/Forms/a-library-with-a-rather-long-name-indeed"
    _answer(ws, f"{base}/one and {base}/two")
    assert questions.ingest(ws, log=quiet)["pages"] == 2
    assert _pages(ws) == ["Page one", "Page two"]


def test_the_host_of_a_link_is_the_one_a_browser_would_contact():
    assert questions._host("https://wiki.contoso.com@evil.example/") == "evil.example"
    assert questions._host("http://[broken") == ""
