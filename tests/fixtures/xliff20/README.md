# XLIFF 2.0 夹具

这些文件是 **Folith 自己写的合成样本**，不是任何 CAT 工具导出的真实语料，也不带
第三方版权。它们只用来钉住 `folith/interop/xliff_roundtrip.py` 的 2.0 边界：

| 文件 | 用途 |
| --- | --- |
| `mixed-inline-notes.xliff` | 未改往返与改译往返：两个 `<file>`、`group`、`unit` 多 `segment`、file/unit/segment 三级 `notes`、`translate="no"` 继承、`ph` / `pc` / `sc`+`ec` / `sm`+`em`、未知命名空间内联负载、`skeleton` 与 `originalData` |
| `reject-unknown-namespace.xliff` | `<file>` 下出现 `urn:example:ext` 容器，必须带行号拒绝 |
| `reject-corrupt-xml.xliff` | XML 本身损坏，必须带解析行号拒绝 |
| `reject-missing-source.xliff` | 结构可解析但 `<segment>` 缺 `<source>`，必须带行号拒绝 |
| `reject-unknown-state.xliff` | `segment@state="custom"` 不在有界映射内，必须拒绝 |
| `reject-missing-srclang.xliff` | 根 `<xliff>` 缺 `srcLang`，无法确定源语言，必须拒绝 |
| `reject-missing-trglang.xliff` | 根 `<xliff>` 缺 `trgLang`，且调用方未指定目标语言，公开导入必须拒绝 |

## OASIS XLIFF 2.0 XSD

**本仓库没有 OASIS XLIFF 2.0 的 XSD。** `tests/fixtures/xliff12/schema/` 只有
1.2 的 strict / transitional 原件。本切片**没有下载** 2.0 XSD，因此
`tests/xliff12_schema_validation_test.py` 那套「原样导出不新增 schema 错误」的
独立校验不适用于 2.0。

2.0 的独立校验只有：XML 解析（禁 DTD / 实体 / 网络）、确定性结构 diff、
Tag QA、以及本目录夹具上的显式拒绝断言。要补官方 XSD 校验，必须先把 OASIS
原件连同版权声明一起入库，不能在校验时联网抓取。
