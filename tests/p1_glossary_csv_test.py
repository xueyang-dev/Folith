"""P1: CSV glossary import must accept BOM, lower-case headers and status."""
from __future__ import annotations

import io


def test_csv_glossary_accepts_bom_lowercase_headers_and_status():

    import io
    from folith.engine.glossary_checks import parse_termbase_csv

    payload = (
        "\ufeffsource,target,status\n"
        "folding marker,折行标记,Approved\n"
        "restored output,复原输出,Unapproved\n"
    ).encode("utf-8")
    entries = parse_termbase_csv(io.BytesIO(payload))
    assert [(e["source"], e["target"], e["status"]) for e in entries] == [
        ("folding marker", "折行标记", "locked"),
        ("restored output", "复原输出", "provisional"),
    ]


def test_tbx_roundtrip_preserves_provisional_and_locked():
    import io
    from folith.engine.glossary_checks import parse_termbase_tbx

    xml = """<?xml version="1.0" encoding="UTF-8"?>
<martif type="TBX" xml:lang="en"><text><body>
  <termEntry><langSet xml:lang="en"><tig><term>locked term</term></tig></langSet>
    <langSet xml:lang="zh"><tig><term>锁定</term><termNote type="termStatus">locked</termNote></tig></langSet></termEntry>
  <termEntry><langSet xml:lang="en"><tig><term>provisional term</term></tig></langSet>
    <langSet xml:lang="zh"><tig><term>待确认</term><termNote type="termStatus">provisional</termNote></tig></langSet></termEntry>
  <termEntry><langSet xml:lang="en"><tig><term>missing status</term></tig></langSet>
    <langSet xml:lang="zh"><tig><term>缺失</term></tig></langSet></termEntry>
</body></text></martif>""".encode("utf-8")
    entries = parse_termbase_tbx(io.BytesIO(xml))
    statuses = {e["source"]: e["status"] for e in entries}
    assert statuses == {
        "locked term": "locked",
        "provisional term": "provisional",
        "missing status": "provisional",
    }
