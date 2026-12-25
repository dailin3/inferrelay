# I1 首轮路由离线验收（#10）

- 任务：[上游 Issue #10](https://github.com/jituo2006/inferrelay/issues/10)，复核 #1 / #8 的 `CodingTaskRouter` 与 `ThresholdRouter`（`Router(Task) → Route`）。
- 开始基线：`afb77687ea8a159ede9836e7fa881c321e2b0112`。当前 `main` 为 `38f1db0776e414223a4acdee9e0a554e045c0eaf`，两者的 `hybrid_inference/core.py`、`hybrid_inference/contracts.py`、`examples/pagination/demo.py` 与 `tests/test_routing.py` 内容完全一致。
- 验收代码提交：`ca8d5ff542d41d81737cc089af1c56d6bf5b0f49`（新增测试提交，不含文档提交自身）。
- 验收日期：2026-12-25。环境：macOS 27.0、Python 3.14.6、Git 2.55.0。

## 复现命令

在仓库根目录运行。需要 Python 和 Git，不需要 API Key，全部使用仓库预置分页任务与离线补丁。

```bash
python3 -m examples.pagination.demo
python3 -m examples.pagination.demo --threshold 0.25
python3 -m unittest discover -s tests -p test_routing.py -v
python3 -m unittest discover -s tests -v
```

CLI 越界阈值校验（预期退出码为 2）：

```bash
python3 -m examples.pagination.demo --threshold -0.1
python3 -m examples.pagination.demo --threshold 1.1
python3 -m examples.pagination.demo --threshold nan
```

## 预期与实际

| 验收项 | 预期 | 实际 |
| --- | --- | --- |
| 同一分页任务默认阈值（`0.7`） | `score=0.25 < 0.7`，由快模型首发，随后按反馈调度 `retry → escalate → accept`。 | `Run.route` 为 `Route(model='fast', score=0.25, threshold=0.7, reason='Base 25 + edit scope 0 (1 allowed paths) + source size 0 (3 source lines) = 25 points.')`；轨迹为 `fast/retry → fast/escalate → strong/accept`，`Run.status='passed'`，退出码 0。 |
| 同一分页任务 `--threshold 0.25` | `score=0.25 >= 0.25`，由强模型首发并一轮通过，不调用快模型。 | `Run.route` 为 `Route(model='strong', score=0.25, threshold=0.25, reason='Base 25 + edit scope 0 (1 allowed paths) + source size 0 (3 source lines) = 25 points.')`；轨迹为 `strong/accept`，`Run.status='passed'`，退出码 0。 |
| 信号加分、去重与封顶文案 | `allowed_paths` 去重计分（第 2 条起每条 +25，上限 +50）；源码总行数含只读上下文（≤200 加 0、201–500 加 25、>500 加 50）；总分刚好 100 不附封顶提示，超过 100 封顶 1.0 并附 `Capped at 100 points.`。 | 1/2/3/4 条唯一路径与 200/201/500/501 行边界均符合预期；3 路径 + 201 行得 `100 points` 无封顶后缀，3 路径 + 501 行得 `125 points. Capped at 100 points.` 且 `score=1.0`。 |
| 阈值临界比较（`>=`） | `score == threshold` 选 `strong`，`score < threshold` 选 `fast`。 | 分页任务（`score=0.25`）在阈值 `0.0` / `0.25` 选 `strong`，在 `0.26` / `1.0` 选 `fast`；`ThresholdRouter(0.7)` 在 `0.69` 选 `fast`、`0.7` 选 `strong` 且 `reason=None`。 |
| 元数据不足时的手填分数回退 | 缺少 `files`、缺少 `allowed_paths` 或两者均缺时，回退至 `Task.difficulty`，并写入回退理由；经 `run_task` 实际按回退角色启动首轮。 | 三类缺失 × 三档难度（`0.2 / 0.7 / 0.9`）全部记录 `reason='Missing allowed paths or source snapshots; using Task.difficulty.'`；回退到 `strong` 时未调用 `fast`、单轮由 `strong` 完成，回退到 `fast` 时首轮由 `fast` 完成。 |
| 非法阈值与分数校验 | 阈值或回退分数超出 `[0, 1]` 或为 `NaN` 时拒绝；CLI `--threshold` 越界或 `nan` 返回退出码 2。 | `CodingTaskRouter` 与 `ThresholdRouter` 对 `-0.1 / 1.1 / nan` 均抛出 `ValueError`；CLI 对 `--threshold -0.1 / 1.1 / nan` 均输出 `--threshold must be between 0 and 1` 并返回退出码 2。 |

## 结果汇总与边界观察

- 原基线 `afb7768`（从 `git archive` 干净目录复跑）：专项 7 项、全量 51 项全部通过；默认分页演示走 `fast` 首发（`retry → escalate → accept`），`--threshold 0.25` 走 `strong` 首发（单轮 `accept`）。当前 `main`（`38f1db0`）原样全量 57 项全部通过。
- 验收测试提交 `ca8d5ff`：专项 11 项、全量 61 项全部通过；上述默认演示、`--threshold 0.25` 演示及 3 条非法阈值 CLI 校验均符合预期。
- 边界观察（记录当前设计行为，本轮不改生产代码）：
  1. **元数据完整时忽略 `Task.difficulty`**：只要 `allowed_paths` 与 `files` 均非空，`CodingTaskRouter` 直接以启发式分数路由，不会对 `Task.difficulty` 做范围校验（即使其大于 `1.0` 也被忽略）；仅在元数据缺失触发回退时才会校验 `Task.difficulty`。
  2. **空内容源码文件不触发回退**：`files=(SourceFile("pagination.py", ""),)` 满足非空列表判断，计 `0 source lines`、得基础分 `0.25`，不回退到 `Task.difficulty`。
  3. **路径去重按原始字符串匹配**：`set(task.allowed_paths)` 不做路径规范化，`("pagination.py", "./pagination.py")` 会被计作 2 条路径（`edit scope 25`）。

**结论：#10 离线首轮路由验收通过。** 同一分页任务在默认阈值和 `--threshold 0.25` 下分别稳定实现快模型与强模型首发，`Run.route` 的角色、分数、阈值与理由可核对，元数据不足时的 `Task.difficulty` 回退在直接调用与 `run_task` 端到端链路中均符合契约。本轮仅补充离线测试与验收记录，不修改生产代码、共享接口或调度策略。
