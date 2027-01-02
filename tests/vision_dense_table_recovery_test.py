"""Dense-table vision replies: keep the readable page and report the unread table."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import fitz
import pytest

import core
from folith.document_ir import PageEnvelope
from folith.document_understanding import (DocumentUnderstandingError, VLMDocumentProvider,
                                           decode_semantics)
from folith.ocr_online import OnlineOCRConfig
from folith.spatial_index import SpatialTextIndex


def _usage():
    return SimpleNamespace(model_dump=lambda: {
        "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120})


def reply(text, finish="stop"):
    return SimpleNamespace(
        id="req", model="vision", usage=_usage(), choices=[
            SimpleNamespace(finish_reason=finish,
                            message=SimpleNamespace(content=text))])


class Client:
    """Repeats the last scripted reply so a request-count assertion shows retries."""

    def __init__(self, script):
        self.script = [reply(item[0], item[1]) if isinstance(item, tuple) else item
                       for item in script]
        self.requests = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **body):
        self.requests.append(body)
        if not self.script:
            raise AssertionError("unexpected extra request")
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return item


def config(**overrides):
    values = dict(provider="fixture", model="vision",
                  base_url="https://fixture.invalid/v1",
                  api_key="fixture-secret", max_retries=0)
    values.update(overrides)
    return OnlineOCRConfig(**values)


def page():
    return PageEnvelope("doc", "p2", 1, 400, 600, image=b"png")


def scanned_pdf(pages=1):
    native = fitz.open()
    native.new_page(width=400, height=600).insert_text((40, 80), "Synthetic page.")
    image = native[0].get_pixmap().tobytes("png")
    scan = fitz.open()
    for _ in range(pages):
        item = scan.new_page(width=400, height=600)
        item.insert_image(item.rect, stream=image)
    data = scan.tobytes()
    native.close()
    scan.close()
    return data


def extract(tmp_path, raw, finish="stop", **cfg):
    data = scanned_pdf(1)
    client = Client([reply(raw, finish)])
    provider = VLMDocumentProvider(config(**cfg), client=client)
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "dense.pdf", data, understanding_provider=provider,
        spatial_engine=lambda envelope: SpatialTextIndex(envelope.page_id),
        checkpoint_dir=tmp_path)
    return paragraphs, report, client.requests


def test_broken_json_after_table_cells_keeps_body_and_reports_unread_table(tmp_path):
    raw = ('{"b":[{"t":"paragraph","s":"Opening body text."},'
           '{"t":"table","c":[{"r":0,"c":0,"s":"A"},{"r":0,"c":1,"s":"B"},'
           '{"r":1,"c":0,"s":"1"')
    paragraphs, report, requests = extract(tmp_path, raw)
    assert len(requests) == 2     # one plain-text retry, then the partial page
    assert paragraphs == ["Opening body text."]
    assert report["status"] == "partial"
    diag = report["page_diagnostics"][0]
    assert diag["semantic_result"] == "partial"
    unread = diag["unread_tables"]
    assert len(unread) == 1 and unread[0]["page"] == 1 and unread[0]["position"] == 2
    table_entry = next(item for item in report["unsupported"] if item["kind"] == "table")
    assert table_entry["count"] == 1
    assert "第 1 页第 2 个块" in table_entry["detail"]
    assert any("表格" in item and "第 1 页" in item for item in report["warnings"])
    document = report["document_ir"]
    assert document["pages"][0]["recognition"] == "partial"
    placeholder = next(b for b in document["blocks"] if b["type"] == "table")
    assert placeholder["unread_reason"]
    assert placeholder["cells"] == []


def test_truncated_mid_string_keeps_complete_blocks_without_retrying(tmp_path):
    raw = ('{"b":[{"t":"paragraph","s":"Complete opening."},'
           '{"t":"paragraph","s":"Cut in the middle of a sent')
    client = Client([reply(raw, "length")])
    provider = VLMDocumentProvider(config(), client=client)
    result = provider.understand_page(page())
    assert len(client.requests) == 1
    assert [b.text for b in result.blocks] == ["Complete opening."]
    assert result.diagnostics.get("partial") is True


def test_stray_token_between_blocks_keeps_the_valid_blocks(tmp_path):
    raw = ('{"b":[{"t":"paragraph","s":"First valid block."}, stray, '
           '{"t":"paragraph","s":"Second valid block."}]}')
    paragraphs, report, requests = extract(tmp_path, raw)
    assert len(requests) == 1
    assert paragraphs == ["First valid block.", "Second valid block."]
    assert report["status"] == "complete"     # nothing on the page is missing


def test_truncated_table_cell_keeps_body_and_marks_table_unread(tmp_path):
    raw = ('{"b":[{"t":"paragraph","s":"Body above the table."},'
           '{"t":"table","c":[{"r":0,"c":0,"s":"Head')
    paragraphs, report, requests = extract(tmp_path, raw, finish="length")
    assert len(requests) <= 8      # bounded, although every band fails
    assert paragraphs == ["Body above the table."]
    assert report["status"] == "partial"
    diag = report["page_diagnostics"][0]
    assert diag["semantic_result"] == "partial"
    assert diag["unread_tables"][0]["position"] == 2


def test_runaway_repetition_uses_smaller_bands_not_a_full_page_repeat(tmp_path):
    runaway = '{"b":[{"t":"paragraph","s":"' + ("Repeated line. " * 200)
    top = '{"b":[{"t":"paragraph","s":"Upper half body."}]}'
    bottom = '{"b":[{"t":"paragraph","s":"Lower half body."}]}'
    data = scanned_pdf(1)
    client = Client([reply(runaway, "length"), reply(top), reply(bottom)])
    provider = VLMDocumentProvider(config(provider="DeepSeek", model="deepseek-flash",
                                         reasoning_mode="thinking_disabled"), client=client)
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "dense.pdf", data, understanding_provider=provider,
        spatial_engine=lambda envelope: SpatialTextIndex(envelope.page_id),
        checkpoint_dir=tmp_path)
    assert len(client.requests) == 3
    assert paragraphs == ["Upper half body.", "Lower half body."]
    assert report["page_diagnostics"][0].get("tiled_fallback")


def test_text_after_a_cut_off_is_read_from_smaller_bands(tmp_path):
    cut = '{"b":[{"t":"paragraph","s":"Upper text."},{"t":"table","c":[{"r":0,"c":0,"s":"A"'
    client = Client([reply(cut, "length"),
                     reply('{"b":[{"t":"paragraph","s":"Upper text."}]}'),
                     reply('{"b":[{"t":"paragraph","s":"Text below the table."}]}')])
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "dense.pdf", scanned_pdf(1),
        understanding_provider=VLMDocumentProvider(config(), client=client),
        spatial_engine=lambda envelope: SpatialTextIndex(envelope.page_id),
        checkpoint_dir=tmp_path)
    assert paragraphs == ["Upper text.", "Text below the table."]
    assert report["status"] == "complete"


def test_a_complete_reply_with_repeated_or_empty_blocks_is_not_a_runaway():
    figures = json.dumps({"b": [{"t": "figure"}] * 8 + [{"t": "paragraph", "s": "." * 300}]})
    assert len(decode_semantics(figures)) == 9


def test_valid_page_with_table_stays_complete(tmp_path):
    raw = ('{"b":[{"t":"paragraph","s":"Body text."},'
           '{"t":"table","c":[{"r":0,"c":0,"s":"Name"},{"r":0,"c":1,"s":"Value"},'
           '{"r":1,"c":0,"s":"A"},{"r":1,"c":1,"s":"1"}]}]}')
    paragraphs, report, requests = extract(tmp_path, raw)
    assert len(requests) == 1
    assert paragraphs == ["Body text.", "Name", "Value", "A", "1"]
    assert report["status"] == "complete"
    assert not report["unsupported"]
    assert report["page_diagnostics"][0]["semantic_result"] == "complete"


def test_page_with_only_a_valid_table_keeps_its_cells(tmp_path):
    raw = ('{"b":[{"t":"table","c":[{"r":0,"c":0,"s":"Only"},'
           '{"r":0,"c":1,"s":"Table"}]}]}')
    paragraphs, report, requests = extract(tmp_path, raw)
    assert len(requests) == 1
    assert paragraphs == ["Only", "Table"]
    assert report["status"] == "complete"
    assert report["page_diagnostics"][0]["semantic_result"] == "complete"


def test_page_with_only_a_damaged_table_is_not_reported_as_read(tmp_path):
    raw = '{"b":[{"t":"table","c":[{"r":0,"c":0,"s":"Only"'
    client = Client([reply(raw, "length")])
    provider = VLMDocumentProvider(config(), client=client)
    with pytest.raises(DocumentUnderstandingError):
        provider.understand_page(page())
    # No usable text was recovered; the page is never reported as read.
    assert len(client.requests) <= 5


def test_invented_page_number_line_is_removed_without_touching_real_text(tmp_path):
    raw = ('{"b":[{"t":"paragraph","s":"Real body sentence."},'
           '{"t":"paragraph","s":"Page number: 12"}]}')
    paragraphs, report, requests = extract(tmp_path, raw)
    assert len(requests) == 1
    assert paragraphs == ["Real body sentence."]
    assert report["status"] == "complete"
    assert report["page_diagnostics"][0]["recovery"]["page_number_lines_removed"] == 1


def test_real_text_containing_page_number_words_is_never_deleted(tmp_path):
    text = "The form asks for the Page number: 12 on every sheet."
    raw = json.dumps({"b": [{"t": "paragraph", "s": text}]})
    paragraphs, report, requests = extract(tmp_path, raw)
    assert len(requests) == 1
    assert paragraphs == [text]
    assert report["status"] == "complete"
    blocks = decode_semantics(raw)
    assert blocks[0].text == text


def test_old_cache_result_still_loads_and_new_partial_cache_stays_partial(tmp_path):
    data = scanned_pdf(1)
    cfg = config()
    provider = VLMDocumentProvider(cfg, client=Client([reply('{"b":[]}')]))
    identity = {
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "provider": provider.cache_identity,
        "dpi": 150,
    }
    cache_dir = tmp_path / "document_understanding"
    cache_dir.mkdir(parents=True)
    # Earlier versions wrote blocks without the new unread_reason field.
    (cache_dir / "0.json").write_text(json.dumps({
        "identity": identity,
        "provider": "vlm",
        "blocks": [{
            "type": "paragraph", "text": "Cached old paragraph.",
            "region_ids": [], "language": None, "direction": None,
            "parent_id": None, "relations": [], "cells": [],
            "continues_previous": None, "continues_next": None,
        }],
        "diagnostics": {"model": "vision", "provider": "fixture",
                        "prompt_version": "document-ir-v3"},
    }), encoding="utf-8")

    class NoCalls:
        chat = SimpleNamespace(completions=SimpleNamespace(
            create=lambda **body: (_ for _ in ()).throw(AssertionError("cache missed"))))

    old_loaded = VLMDocumentProvider(cfg, client=NoCalls())
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "dense.pdf", data, understanding_provider=old_loaded,
        spatial_engine=lambda envelope: SpatialTextIndex(envelope.page_id),
        checkpoint_dir=tmp_path)
    assert paragraphs == ["Cached old paragraph."]
    assert report["status"] == "complete"

    # A partial recovered page cached by this version must stay partial on reload.
    partial = tmp_path / "partial"
    raw = ('{"b":[{"t":"paragraph","s":"Kept body."},'
           '{"t":"table","c":[{"r":0,"c":0,"s":"A"')
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "dense.pdf", data,
        understanding_provider=VLMDocumentProvider(cfg, client=Client([reply(raw)])),
        spatial_engine=lambda envelope: SpatialTextIndex(envelope.page_id),
        checkpoint_dir=partial)
    assert report["status"] == "partial"
    reloaded_provider = VLMDocumentProvider(cfg, client=NoCalls())
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "dense.pdf", data, understanding_provider=reloaded_provider,
        spatial_engine=lambda envelope: SpatialTextIndex(envelope.page_id),
        checkpoint_dir=partial)
    assert paragraphs == ["Kept body."]
    assert report["status"] == "partial"
    assert report["page_diagnostics"][0]["semantic_result"] == "partial"
    assert report["page_diagnostics"][0]["cache_hit"] is True
    assert report["unsupported"][0]["kind"] == "table"
