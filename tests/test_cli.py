from typer.testing import CliRunner

from bookstore.cli import app

from .conftest import LEGACY

runner = CliRunner()


def run(tmp_path, *args, input=None):
    result = runner.invoke(app, ["--db", str(tmp_path / "shop.db"), "--offline", *args], input=input)
    return result


def test_version_and_help():
    assert "bookstore" in runner.invoke(app, ["--version"]).output
    assert "Commands" in runner.invoke(app, ["--help"]).output


def test_catalog_stock_and_report_offline(tmp_path):
    added = run(tmp_path, "add", "--title", "Jacob's Room", "-a", "Woolf, Virginia")
    assert added.exit_code == 0, added.output
    assert "[pending]" in added.output and "offline" in added.output   # matched when next online; a person may decide now
    accepted = run(tmp_path, "review", "accept", "1", "--receive", "2")
    assert "accepted -> book 1" in accepted.output, accepted.output
    assert "Jacob's Room" in run(tmp_path, "search", "woolf").output
    run(tmp_path, "price", "000001-01", "6.00")
    sold = run(tmp_path, "sell", "000001-01")
    assert "sold 000001-01" in sold.output and "$6.00" in sold.output
    assert "1 sold" in run(tmp_path, "report", "summary").output
    assert "copy.sold" in run(tmp_path, "history", "--book", "1").output
    assert run(tmp_path, "sell", "000001-01").exit_code == 1       # already sold: a clean error, not a traceback
    exported = run(tmp_path, "export", "copies")
    assert exported.output.splitlines()[0].startswith("sku,") and "000001-02" in exported.output


def test_scanner_reads_stdin(tmp_path):
    result = run(tmp_path, "scan", "--receive", "1", input="9780141439809\n9780141439808\n")
    assert "not an ISBN" in result.output
    assert "scan 1 [pending] 9780141439808" in result.output       # offline: waits to be matched online


def test_legacy_import(tmp_path):
    result = run(tmp_path, "import", "legacy", str(LEGACY / "verified_output.csv"))
    assert "recorded 3508 new scan(s)" in result.output
    again = run(tmp_path, "import", "legacy", str(LEGACY / "verified_output.csv"))
    assert "0 new" in again.output and "3508 already known" in again.output
