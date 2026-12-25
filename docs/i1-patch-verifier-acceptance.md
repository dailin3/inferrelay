# I1 补丁验证离线验收（#12）

- 任务：[上游 Issue #12](https://github.com/jituo2006/inferrelay/issues/12)，复核 #3 / #9 的 `PatchVerifier(Task, patch) → Check`。
- 开始基线：`afb77687ea8a159ede9836e7fa881c321e2b0112`。当前 `main` 为 `f380831e8b1448da1604a9a7730dfef65287648e`，两者的 `hybrid_inference/verifier.py` 内容一致。
- 验收代码提交：`9980268cf0d5a2bc4c7fea0c914a66264912f446`（新增测试提交，不含文档提交自身）。
- 验收日期：2026-12-25。环境：Windows 11、Python 3.12.16、Git 2.54.0.windows.1。

## 复现命令

在仓库根目录运行。需要 Python 和 Git，不需要 API Key，全部使用仓库预置补丁和测试内手写候选。Linux/macOS 可将 `python` 换成 `python3`。

```powershell
python -m examples.pagination.demo
python -m examples.pagination.demo --threshold 0.25
python -m unittest discover -s tests -p test_patch_verifier.py -v
python -m unittest discover -s tests -v
```

强模型失败后停止的场景（预期退出码为 1）：

```powershell
python -m examples.pagination.demo --scenario strong-failure
```

## 预期与实际

| 验收项 | 预期 | 实际 |
| --- | --- | --- |
| 完整补丁 `complete.patch` | 应用到干净基线并执行检查，返回 `passed=True`、`kind=None`、`code=passed`。 | 返回 `Check(passed=True, code='passed', summary='All selected checks passed.', kind=None)`。 |
| 文本不同的有效补丁 | 手写 `alternative_patch` 与 `complete.patch` 文本不同，同样满足分页要求并返回 `passed=True`。 | 两份补丁文本不相等，`alternative_patch` 返回 `passed=True, code='passed'`。 |
| 部分补丁 `partial.patch` | 应用成功并执行检查，返回 `passed=False`、`kind=test_failed`，失败代码稳定。 | `code='test_failed:test_invalid_page,test_invalid_page_size'`，`summary='Failing checks: test_invalid_page, test_invalid_page_size'`。 |
| 干净基线与重复稳定性 | 按“部分 → 完整 → 手写有效 → 部分 → 部分”交错运行，三次部分补丁结果完全一致，且每轮重新运行检查、不沿用上一轮文件内容。 | 三次部分补丁的完整 `Check` 相等；runner 共实际调用 5 次，工作区中 `pagination.py` 分别为对应候选内容；`Task.files` 中的原始基线文本不变。 |
| 无效候选 | 纯文本、错误基线、超出 `allowed_paths`、空字符串、缺少末尾换行、权限位变更（100644→100755）、删除文件均返回 `candidate_error`，且检查未执行。 | 纯文本/错误基线/空字符串/缺末尾换行返回 `code=patch_apply_failed`；越界修改返回 `patch_out_of_scope`；权限位变更和删除文件返回 `unsupported_patch_change`；runner 调用次数均为 0。 |
| 不可用的检查环境 | 未配置检查返回 `environment_error / checks_not_configured`；runner 抛 `OSError` 或 `subprocess.TimeoutExpired` 返回 `environment_error / verifier_execution_error`。调度器记录 `verification_error` 并停止，不调用强模型。 | 直接与调度链路断言均一致；`run_task` 单轮结束，`decision='stop'`、`reason='verification_environment_error'`，`Run.status='verification_error'`、无输出补丁，`strong` 未被调用。 |
| 反馈交接与演示轨迹 | 默认示例走 `retry → escalate → accept`；`--threshold 0.25` 强模型一轮通过；`--scenario strong-failure` 走 `retry → escalate → stop` 且退出码 1。 | 默认示例 `Run.status=passed`（退出码 0），中间两次失败均为上述 `test_failed` 代码；阈值 0.25 单轮 `accept / passed`；`strong-failure` 最终 `strong_verification_failed`、`Run.status=failed`、退出码 1。 |

## 结果汇总与边界观察

- 原基线 `afb7768`：原有专项 6 项测试通过，默认分页演示走 `retry → escalate → accept`。当前 `main`（`f380831`）原样全量 54 项测试通过。
- 验收测试提交 `9980268`（从远端 tarball 干净解压复跑）：专项 9 项、全量 57 项全部通过；上述三条演示命令的实际轨迹与退出码均符合预期。
- 边界观察：当前验证器对补丁原文不做末尾换行补全归一化，`complete.patch.rstrip("\n")` 会被 `git apply` 拒绝并返回 `candidate_error / patch_apply_failed`。空字符串 `""` 同样由 `git apply` 拒绝为 `patch_apply_failed`，因此不会走到验证器内的 `empty_patch` 分支。本轮仅补充测试与记录，不修改生产代码、共享接口或调度策略；离线候选均为仓库预置或测试内手写可信补丁。

**结论：#12 离线补丁验证验收通过。** 部分补丁稳定返回 `test_failed`，两份不同的有效补丁返回 `passed=True`，无效候选与不可用检查环境分别返回 `candidate_error` 与 `environment_error`，重复运行从干净基线开始且失败代码稳定。
