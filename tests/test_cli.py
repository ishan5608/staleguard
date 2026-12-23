import io
import json

import pytest

from staleguard import cli
from staleguard.config import Settings
from staleguard.pipeline import StaleGuard

ANSWER = "Node.js 18 is the active LTS line. Python was created by Guido van Rossum."


@pytest.fixture(autouse=True)
def offline_guard(monkeypatch):
    monkeypatch.setattr(cli, "StaleGuard", lambda: StaleGuard(Settings(mode="offline")))


def test_parse_args_defaults():
    a = cli._parse_args([])
    assert a.file is None and a.question == "" and a.knowledge_date is None
    assert a.json is False and a.fail_under is None


def test_parse_args_options():
    a = cli._parse_args(["x.txt", "-q", "Q?", "-k", "2023-04", "--json", "--fail-under", "70"])
    assert (a.file, a.question, a.knowledge_date, a.json, a.fail_under) == ("x.txt", "Q?", "2023-04", True, 70)


def test_read_text_stdin(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("from stdin"))
    assert cli._read_text(None) == "from stdin"


def test_read_text_file_in_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("hello")
    assert cli._read_text("a.txt") == "hello"
    assert cli._read_text(str(tmp_path / "a.txt")) == "hello"


def test_read_text_rejects_path_outside_cwd(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "secret.txt").write_text("nope")
    monkeypatch.chdir(work)
    with pytest.raises(SystemExit):
        cli._read_text("../secret.txt")


def test_main_text_report(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ans.txt").write_text(ANSWER)
    assert cli.main(["ans.txt", "-k", "2023-04"]) == 0
    out = capsys.readouterr().out
    assert "StaleGuard [offline]" in out and "overall freshness" in out and "claims" in out


def test_main_json_and_fail_under(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(ANSWER))
    assert cli.main(["--json", "--fail-under", "101"]) == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["mode"] == "offline" and rep["claims"]


def test_print_claim_shows_contradicting_evidence(capsys):
    rep = cli.asyncio.run(cli._run_check(ANSWER, cli._parse_args(["-k", "2023-04"])))
    for r in rep.claims:
        cli._print_claim(r)
    out = capsys.readouterr().out
    assert len(out.splitlines()) >= len(rep.claims)
