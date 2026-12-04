"""The --doc-format / --markdown extension (hand-written, shipped as codapact_atlassian._docformat)."""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest
from codapact.runtime.errors import ValidationError
from codapact_atlassian import _docformat as docformat
from codapact_atlassian.cli import main

DOC = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": "hi", "marks": [{"type": "strong"}]}]}]}


def op(name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, params=(), namespace=("jira", "issues"))


def test_markdown_strings_become_adf_on_rich_text_keys() -> None:
    hook = docformat.MarkdownHook()
    sent = hook.before(op("create_issue"), {"body": {"fields": {"summary": "**not**", "description": "**hi**"}}})
    assert sent["body"]["fields"]["summary"] == "**not**"
    assert sent["body"]["fields"]["description"] == DOC


def test_adf_in_responses_becomes_markdown() -> None:
    result = docformat.MarkdownHook().after(op("get_issue"), {"fields": {"description": DOC, "comment": {"comments": [{"body": DOC}]}}})
    assert result["fields"]["description"] == "**hi**\n"
    assert result["fields"]["comment"]["comments"][0]["body"] == "**hi**\n"


@pytest.mark.parametrize(
    ("name", "path"),
    [("create_issue", ("fields", "description")), ("add_comment", ("body",)), ("add_worklog", ("comment",))],
)
def test_markdown_option_fills_the_right_field(name: str, path: tuple[str, ...]) -> None:
    sent = docformat.MarkdownHook("**hi**").before(op(name), {"body": {}})
    value = sent["body"]
    for key in path:
        value = value[key]
    assert value == DOC


def test_markdown_option_rejects_other_commands() -> None:
    with pytest.raises(ValidationError, match="--markdown"):
        docformat.MarkdownHook("x").before(op("get_issue"), {})


def test_doc_format_adf_turns_conversion_off(monkeypatch: pytest.MonkeyPatch) -> None:
    extension = docformat.extension(SimpleNamespace(env_prefix="ATLASSIAN"))
    assert extension.hooks(argparse.Namespace(doc_format="adf")) == []
    monkeypatch.setenv("ATLASSIAN_DOC_FORMAT", "adf")
    assert extension.hooks(argparse.Namespace()) == []
    with pytest.raises(ValidationError, match="needs --doc-format markdown"):
        extension.hooks(argparse.Namespace(markdown="x"))
    monkeypatch.delenv("ATLASSIAN_DOC_FORMAT")
    assert len(extension.hooks(argparse.Namespace())) == 1


def test_plain_string_descriptions_elsewhere_are_untouched() -> None:
    arguments = {"body": {"description": "**plain**", "name": "scheme"}}
    assert docformat.MarkdownHook().before(op("update_notification_scheme"), arguments) == arguments


def test_only_rich_text_paths_change() -> None:
    body = {
        "fields": {"description": "**hi**", "customfield_1": {"description": "**plain**"}},
        "history_metadata": {"description": "**plain**"},
        "properties": [{"key": "k", "value": {"description": "**plain**"}}],
        "update": {
            "description": [{"set": "**hi**"}],
            "environment": [{"set": DOC}],
            "comment": [{"add": {"body": "**hi**"}}],
        },
    }
    sent = docformat.MarkdownHook().before(op("edit_issue"), {"body": body})["body"]
    assert sent["fields"]["description"] == DOC
    assert sent["fields"]["customfield_1"] == {"description": "**plain**"}
    assert sent["history_metadata"] == {"description": "**plain**"}
    assert sent["properties"] == body["properties"]
    assert sent["update"]["description"] == [{"set": DOC}]
    assert sent["update"]["environment"] == [{"set": DOC}]  # already ADF: unchanged
    assert sent["update"]["comment"] == [{"add": {"body": DOC}}]


def test_bulk_create_and_issue_links_convert_their_rich_text() -> None:
    bulk = {"body": {"issue_updates": [{"fields": {"description": "**hi**", "summary": "**s**"}}]}}
    sent = docformat.MarkdownHook().before(op("create_issues"), bulk)["body"]
    assert sent["issue_updates"][0]["fields"] == {"description": DOC, "summary": "**s**"}
    link = {"body": {"comment": {"body": "**hi**"}, "type": {"name": "Blocks"}}}
    assert docformat.MarkdownHook().before(op("link_issues"), link)["body"]["comment"] == {"body": DOC}


def test_markdown_input_errors_are_usage_errors(capsys: pytest.CaptureFixture[str], tmp_path: object) -> None:
    base = ["--base-url", "https://x.atlassian.net", "--error-format", "json"]
    for argv in (
        [*base, "--markdown", "x", "jira", "issues", "get", "--issue-id-or-key", "A-1"],
        [*base, "--markdown", "@/no/such/file.md", "jira", "issues", "create", "--fields", "{}"],
        [*base, "--doc-format", "adf", "--markdown", "x", "jira", "issues", "create", "--fields", "{}"],
    ):
        try:
            code = main(argv)
        except SystemExit as stop:
            code = stop.code
        assert code == 2, argv
        assert '"usage"' in capsys.readouterr().err


def test_bulk_create_also_matches_the_wire_field_name() -> None:
    bulk = {"body": {"issueUpdates": [{"fields": {"description": "**hi**"}}]}}
    sent = docformat.MarkdownHook().before(op("create_issues"), bulk)["body"]
    assert sent["issueUpdates"][0]["fields"]["description"] == DOC


def test_bad_markdown_targets_and_input_are_usage_errors() -> None:
    with pytest.raises(ValidationError, match="--fields to be a JSON object"):
        docformat.MarkdownHook("x").before(op("create_issue"), {"body": {"fields": 1}})
    with pytest.raises(ValidationError, match="--fields to be a JSON object"):
        docformat.MarkdownHook("x").before(op("create_issue"), {"body": {"fields": []}})
    with pytest.raises(ValidationError, match="cannot convert the Markdown"):
        docformat.MarkdownHook("```adf\n{not json\n```\n").before(op("add_comment"), {"body": {}})


def test_doc_shaped_json_that_is_not_adf_is_left_alone() -> None:
    prop = {"value": {"type": "doc", "version": 1, "content": ["text"]}}
    assert docformat.MarkdownHook().after(op("get_issue_property"), prop) == prop


def test_worklogs_added_through_an_issue_update_get_adf_comments() -> None:
    body = {"update": {"worklog": [{"add": {"timeSpent": "1m", "comment": "**hi**"}}]}}
    sent = docformat.MarkdownHook().before(op("edit_issue"), {"body": body})["body"]
    assert sent["update"]["worklog"][0]["add"]["comment"] == DOC


def test_piped_markdown_is_read_as_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import sys

    stdin = io.TextIOWrapper(io.BytesIO("caf\u00e9 \u2713".encode()), encoding="cp1252")
    monkeypatch.setattr(sys, "stdin", stdin)
    assert docformat._read("@-") == "caf\u00e9 \u2713"
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"\xff\xfe"), encoding="cp1252"))
    with pytest.raises(ValidationError, match="not UTF-8"):
        docformat._read("@-")


# ---------------------------------------------------------------- Confluence

TOC = {"type": "extension", "attrs": {"extensionType": "com.atlassian.confluence.macro.core", "extensionKey": "toc", "parameters": {"macroParams": {}}}}


def page_op(*params: str) -> SimpleNamespace:
    return SimpleNamespace(name="op", namespace=("confluence", "page"), params=tuple(SimpleNamespace(name=p) for p in params))


def test_markdown_body_is_sent_as_adf() -> None:
    sent = docformat.MarkdownHook().before(page_op("body"), {"body": {"title": "T", "body": "::toc"}})
    body = sent["body"]["body"]
    assert body["representation"] == "atlas_doc_format"
    assert json.loads(body["value"])["content"] == [TOC]
    again = docformat.MarkdownHook().before(page_op("body"), {"body": {"body": {"representation": "markdown", "value": "::toc"}}})
    assert again["body"]["body"] == body


def test_reads_ask_for_adf_and_return_markdown() -> None:
    hook = docformat.MarkdownHook()
    assert hook.before(page_op("id", "body_format"), {"id": 1})["body_format"] == "atlas_doc_format"
    assert hook.before(page_op("id", "body_format"), {"id": 1, "body_format": "storage"})["body_format"] == "storage"
    page = {"id": "1", "body": {"atlas_doc_format": {"representation": "atlas_doc_format", "value": json.dumps({"type": "doc", "version": 1, "content": [TOC]})}}}
    out = hook.after(page_op(), page)
    assert out["body"] == {"markdown": {"representation": "markdown", "value": "::toc\n"}}


def test_markdown_option_sets_the_confluence_body() -> None:
    sent = docformat.MarkdownHook("# Hi").before(page_op("body"), {"body": {"title": "T"}})
    assert sent["body"]["title"] == "T"
    assert json.loads(sent["body"]["body"]["value"])["content"][0]["type"] == "heading"
    with pytest.raises(ValidationError, match="--markdown"):
        docformat.MarkdownHook("x").before(page_op("id"), {"id": 1})


def test_confluence_doc_format_adf_turns_conversion_off() -> None:
    extension = docformat.extension(SimpleNamespace(env_prefix="ATLASSIAN"))
    assert extension.hooks(argparse.Namespace(doc_format="adf")) == []
    assert len(extension.hooks(argparse.Namespace())) == 1


def test_agile_and_service_desk_responses_use_the_jira_profile() -> None:
    agile = SimpleNamespace(name="get_issue_for_board", params=(), namespace=("agile", "board"))
    assert docformat.MarkdownHook().after(agile, {"fields": {"description": DOC}}) == {"fields": {"description": "**hi**\n"}}
    with pytest.raises(ValidationError, match="Confluence pages"):
        docformat.MarkdownHook("x").before(agile, {"body": {}})
    assert docformat.MarkdownHook().before(agile, {"body": {"description": "**x**"}}) == {"body": {"description": "**x**"}}


def test_a_jira_name_shared_with_confluence_keeps_its_rich_text() -> None:
    sent = docformat.MarkdownHook("**hi**").before(op("jira_add_comment"), {"body": {}})
    assert sent["body"]["body"] == DOC


def test_cli_converts_confluence_and_jira_bodies(capsys: pytest.CaptureFixture[str]) -> None:
    import json as _json

    base = ["--base-url", "https://x.atlassian.net", "--dry-run", "--persona", "all"]
    assert main([*base, "--markdown", "::toc", "confluence", "page", "create", "--space-id", "1", "--title", "T"]) == 0
    sent = _json.loads(capsys.readouterr().out)["body"]
    assert sent["body"]["representation"] == "atlas_doc_format"
    assert main([*base, "--markdown", "**hi**", "jira", "issue-comments", "add-comment", "--issue-id-or-key", "A-1"]) == 0
    assert _json.loads(capsys.readouterr().out)["body"]["body"]["type"] == "doc"
