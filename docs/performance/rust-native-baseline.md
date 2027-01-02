# Rust 试点前的 Python 基准

2026-12-30 · [返回计划](rust-native-plan.md)

TM 查询数据用于[快照复用补测 #819](https://github.com/xueyang-dev/Folith/issues/819#issuecomment-8226416503) 和[初筛评估 #1211](https://github.com/xueyang-dev/Folith/issues/1211)。批量质检数据用于[术语 QA 优化 #822](https://github.com/xueyang-dev/Folith/issues/822#issuecomment-8226426975) 和[多词匹配评估 #1212](https://github.com/xueyang-dev/Folith/issues/1212)。

基线为 [Folith 0.9.2 · d02fdc90](https://github.com/xueyang-dev/Folith/tree/d02fdc9017cf834d1cb7501d90fca328dc0d063e) 的隔离源码副本。Apple M4，macOS 27.0.1 arm64，项目虚拟环境 Python 3.11.3。以下均为合成数据，未调用模型、未读取用户项目。没有测试 Rust、Windows、冻结包或真实工作台渲染。

## TM 查询

在该提交的源码根目录运行 `venv/bin/python -m pytest -q -s tests/tm_fuzzy_performance_test.py`。4 项通过，含长度分桶与全量结果对照。各语料的查询上限不同，不能直接用表内差值估算加速比。

| 5 万条 TM | 查询数 | 返回上限 | P50 | P95 |
| --- | ---: | ---: | ---: | ---: |
| 短句，每次加载、建索引和查询 | 20 | 5 | 255.2 ms | 281.7 ms |
| 同一短句库，缓存命中 | 20 | 5 | 10.3 ms | 12.9 ms |
| 合成散文，已建索引，原测试 | 200 | 无 | 125.2 ms | 176.8 ms |
| 合成样板句，已建索引 | 20 | 5 | 67.3 ms | 79.0 ms |
| 合成散文，已建索引，补测 | 60 | 5 | 123.6 ms | 172.6 ms |

短句冷查 258.7 ms，后续 20 次未重新加载或建索引。补测的散文样本由测试生成器拼接英文词，长度分布与真实项目可能不同。60 次结果都带部分检索标记。单独用 cProfile 观察前 8 次查询，`quick_ratio` 调用 47,976 次、累计 1.879 s，`ratio` 调用 3,200 次、累计 1.138 s。插桩有额外成本，表内延迟取未插桩计时。

### 只改变缓存上限的对照

用同一份散文库落盘到临时目录，默认估算器给出 92,731,795 字节（88.4 MiB）。依次查询前 6 个源句，各用一个新缓存。两组返回的候选列表和部分检索标记一致。

| 上限 | 首次 | 后续 5 次，单位 ms | 后续中位数 | 加载 / 建索引 / 命中 / 超限 |
| --- | ---: | --- | ---: | --- |
| 默认 64 MiB | 670.6 ms | 610.6、654.7、633.7、575.3、620.3 | 620.3 ms | 6 / 6 / 0 / 6 |
| 实验 96 MiB | 660.7 ms | 128.4、156.0、133.4、87.8、137.8 | 133.4 ms | 1 / 1 / 5 / 0 |

这组小样本验证了超限分支。估算值不代表进程实际占用，且 96 MiB 组后运行，未控制操作系统文件缓存。由此无法确定产品应采用的内存上限。

## 确定性批量质检

同一批 32 段，8 个英文模板循环，固定中文译文，低命中词表，四分之一为锁定项。每档连续运行 4 次，首次单列，后三次取中位数。两档均返回 32 条问题。首次包含初始化，未隔离每项冷启动开销。

| 词条数 | 首次调用 | 后三次中位数 |
| ---: | ---: | ---: |
| 1,000 | 861.3 ms | 93.1 ms |
| 5,000 | 4,292.6 ms | 469.3 ms |

5,000 词条另跑一次 cProfile，全批 1.350 s。术语合规累计 0.642 s，其中 `entry_source_hit` 调用 40,000 次，`preferred_owner_index` 调用 32 次。另有 `partial_leak.safe_findings` 累计 0.434 s。父子调用时间有重叠。整批时间包含其他规则，不能全部归入术语检索。

## 复现补测

在上述提交的源码根目录，用项目虚拟环境分别运行以下两段 Python。第一段复现散文热查询与批量 QA，第二段复现缓存上限对照。第二段仅在独立进程中临时指定输出目录。

```python
import cProfile, pstats, random, time, sys, statistics

sys.path[:0] = ["tests", "scripts"]
import tm_fuzzy_performance_test as b
from folith.engine import tm_store, tm_snapshot
import phase8_terminology_pattern_scaling as g
import core


def profile(f):
    pr = cProfile.Profile()
    pr.runcall(f)
    pstats.Stats(pr).strip_dirs().sort_stats("cumtime").print_stats(16)


tm = b._build_tm(50000, b._prose_sentence)
idx = tm_store.tm_candidate_index(tm, b.TARGET_LANG)
print("estimated MiB", tm_snapshot.estimate_index_bytes(idx) / 2**20)
qs = b._distinct_queries(idx, 60, random.Random(b.SEED + 1), b._mutate_one_word)


def query(q):
    return tm_store.tm_candidates(tm, q, b.TARGET_LANG, index=idx, limit=5)


times, trunc = [], 0
for q in qs:
    start = time.perf_counter()
    result = query(q)
    times.append(1000 * (time.perf_counter() - start))
    trunc += result.scan_truncated
print(
    "TM n, p50, p95, truncated",
    len(times),
    b._percentile(times, 0.5),
    b._percentile(times, 0.95),
    trunc,
)
profile(lambda: [query(q) for q in qs[:8]])
del idx, tm
src = g.build_segments(1, 32)[0]
tgt = ["本章将通过一系列实例介绍这一领域的研究进展。"] * len(src)
for size in (1000, 5000):
    terms = g.build_glossary(size)

    def qa():
        return core.check_translation_batch(src, tgt, terms, "简体中文")

    times = []
    for _ in range(4):
        start = time.perf_counter()
        findings = qa()
        times.append(1000 * (time.perf_counter() - start))
    print(
        "QA size, first, warm median, findings",
        size,
        times[0],
        statistics.median(times[1:]),
        len(findings),
    )
profile(qa)
```

```python
from pathlib import Path
from tempfile import TemporaryDirectory
import random, sys, time, statistics

sys.path.insert(0, "tests")
import tm_fuzzy_performance_test as b
from folith.engine import tm_store, tm_snapshot
import core

with TemporaryDirectory() as td:
    core.OUTPUT_DIR = Path(td)
    tm = b._build_tm(50000, b._prose_sentence)
    core.save_tm(tm, "probe")
    idx = tm_store.tm_candidate_index(tm, b.TARGET_LANG)
    qs = b._distinct_queries(idx, 60, random.Random(b.SEED + 1), b._mutate_one_word)[:6]
    del idx, tm
    results = []
    for mib in [64, 96]:
        c = tm_snapshot.TmSnapshotCache(max_bytes=mib * 2**20)
        ts, rs = [], []
        for q in qs:
            t = time.perf_counter()
            r = c.candidates("probe", b.TARGET_LANG, q, limit=5)
            ts.append(round((time.perf_counter() - t) * 1000, 1))
            rs.append((list(r), r.scan_truncated))
        print(mib, ts, "last 5 median", statistics.median(ts[1:]), c.stats())
        results.append(rs)
    assert results[0] == results[1]
```
