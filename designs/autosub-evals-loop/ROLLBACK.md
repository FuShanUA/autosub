# 回退说明

本次改造前的完整状态保存在 `_rollback_20261222/`。

## 改造前状态

```text
git HEAD          c73387644b2b6a4bcb22db8a0d63ecd2242f362e
工作区未提交改动   uncommitted_before.patch（1356 行，含你自己的在制改动）
基线测试          baseline_tests.txt（107 个用例全绿）
```

`_rollback_20261222/` 里另有五个被改动文件的改造前副本：
`smart_translate.py`、`common_utils.py`、`HARD_CONSTRAINTS.md`、
`STYLE_GUIDE.md`、`apply_style.py`。

## 完全回退

把五个文件拷回原位即可，新增文件删掉不影响运行：

```bash
cd /Users/shanfu/cc/Library/Tools/autosub
BK=designs/autosub-evals-loop/_rollback_20261222
cp "$BK/smart_translate.py"   Library/Tools/autosub/smart_translate.py
cp "$BK/common_utils.py"      Library/Tools/common/common_utils.py
cp "$BK/HARD_CONSTRAINTS.md"  Library/Tools/common/HARD_CONSTRAINTS.md
cp "$BK/STYLE_GUIDE.md"       Library/Tools/common/STYLE_GUIDE.md
cp "$BK/apply_style.py"       Library/Tools/autosub/apply_style.py
```

注意不要用 `git checkout --` 或 `git reset --hard`，那会连同你自己未提交的
在制改动一起丢掉（`smart_translate.py` 里的从句漏译检测、
`common_utils.py`、`cover_utils.py`、`transcribe_engine.py` 等）。
如果确实要回到干净的 HEAD，先 `git apply` 反向补丁：

```bash
git apply -R designs/autosub-evals-loop/_rollback_20261222/uncommitted_before.patch
```

## 分层回退

每一层都可以单独关掉，不必整体回退。

| 层 | 关闭方式 | 关闭后的行为 |
| :--- | :--- | :--- |
| P0 规则修正 | 拷回 `HARD_CONSTRAINTS.md` | 恢复原规则集（含已知的破坏性规则） |
| P1 Trace | `export AUTOSUB_TRACE=0` | 不写 `.trace.jsonl`，翻译输出完全不变 |
| P2 规则库 | 不运行 `rules_lib.py` 即可 | 纯分析视图，流水线仍直接读 markdown |
| P3 Eval | 不运行 `autosub eval` 即可 | 纯离线命令，不在流水线里 |
| 域过滤 | `export AUTOSUB_GLOSSARY_SCOPE=0` | terms.yml 全量注入，与改动前逐字节一致 |
| 域过滤（细调） | `--glossary-domain '*'` | 同上，但只作用于单次运行 |
| 词记忆 | `export AUTOSUB_TERM_MEMORY=0` | 不记录也不注入，动态词表回到跑完即弃 |
| P4 审阅页 | 从类基座去掉 `ReviewPageMixin` | 页面消失，其余功能不受影响 |

P1、P2、P3 都是旁路的，不改变任何翻译输出。
P2 至今没有接管流水线的规则加载：`rules_lib` 编译出的是一份分析视图，
流水线仍然走 `smart_translate.load_regex_rules`，
两边由 lint 的 `id_drift` 检查强制保持一致。
唯一会改 prompt 的是域过滤和词记忆，两者的开关见上表。

域过滤和词记忆是默认开启的，因为它们确实改变 prompt。
两者的关闭开关都验证过：`AUTOSUB_GLOSSARY_SCOPE=0` 时
`render_terms_glossary(None)` 与 `common_utils.load_terms()` 逐字节相同，
有测试守着（`test_rules_lib.GlossaryScopeTests`）。

## 新增文件

这些都是新增的，删掉即可完全移除对应层，不影响原有流程：

```text
Library/Tools/autosub/trace_log.py            P1
Library/Tools/autosub/rules_lib.py            P2
Library/Tools/autosub/autosub_eval.py         P3
Library/Tools/autosub/evals/golden.jsonl      P3 数据
Library/Tools/autosub/rules/compiled_rules.json  P2 生成物，可随时重编译
Library/Tools/autosub/rules/dynamic_terms.jsonl  词记忆，运行时生成
Library/Tools/autosub/term_memory.py          词记忆
Library/Tools/autosub/review_store.py         P4 数据层
Library/Tools/autosub/review_page.py          P4 界面层
Library/Tools/common/glossary_scope.yml       域标注
Library/Tools/common/glossary_prebuilt.md     P1（从 smart_translate.py 提取）
Library/Tools/autosub/tests/test_rule_loading.py
Library/Tools/autosub/tests/test_trace_log.py
Library/Tools/autosub/tests/test_rules_lib.py
Library/Tools/autosub/tests/test_autosub_eval.py
Library/Tools/autosub/tests/test_term_memory.py
Library/Tools/autosub/tests/test_review_store.py
Library/Tools/autosub/tests/test_review_page.py
```

`glossary_prebuilt.md` 是唯一一个"删了会影响运行"的新增文件：
`smart_translate.py` 现在从它读取 `PREBUILT_GLOSSARY`。
如果要连这个一起回退，拷回 `_rollback_20261222/smart_translate.py` 即可，
那份副本里词表还是内联字面量。已验证提取前后 sha256 一致
（`bfb9e2ff1e538a15`），prompt 内容没有变化。

## 改动过的既有文件

```text
Library/Tools/autosub/smart_translate.py   规则加载器、humanize_text 的 trace 参数、
                                           trace 埋点、词表改为从文件加载
                                           --glossary-domain、settled terms、词记忆埋点
Library/Tools/autosub/autosub_gui_studio.py  类基座、页面 key、导航按钮、标签映射
Library/Tools/common/common_utils.py       strip_markdown_comments、rule_table_lines、
                                           load_style_guide 改用它们
Library/Tools/common/HARD_CONSTRAINTS.md   退休 5 条规则、修正第 3 节说明、补分隔行
Library/Tools/common/STYLE_GUIDE.md        仅加死文件警示头
Library/Tools/autosub/apply_style.py       仅加警示 docstring 和运行前确认
```

`autosub_gui_studio.py` 在你这边本来就有未提交改动，
`_rollback_p3done_20261222/` 里存的是 P0 到 P3 完成后、
P4 动工前的那份，含你的在制改动。

## 验证

```bash
cd /Users/shanfu/cc/Library/Tools/autosub/Library/Tools/autosub
PY=/Users/shanfu/cc/.venvs/autosub/bin/python
for t in test_rule_loading test_translation_quality test_term_notes \
         test_subtitle_audit test_local_subtitle_pipeline \
         test_defaults_merge test_style_cli_args; do
  printf "%-30s " "$t"
  $PY -m unittest tests.$t 2>&1 | rg "^(OK|FAILED|Ran )" | tr '\n' ' '; echo
done
```

完整一轮（含本次新增）：

```bash
for t in test_rule_loading test_trace_log test_rules_lib test_term_memory \
         test_review_store test_review_page test_autosub_eval \
         test_translation_quality test_term_notes test_subtitle_audit \
         test_local_subtitle_pipeline; do
  printf "%-28s " "$t"
  $PY -m unittest tests.$t 2>&1 | rg "^(OK|FAILED|Ran )" | tr '\n' ' '; echo
done
$PY rules_lib.py lint          # 期望 0 error
$PY autosub_eval.py run        # 期望 0 blocking，退出码 0
$PY autosub_eval.py leakage    # 期望无泄漏
```
