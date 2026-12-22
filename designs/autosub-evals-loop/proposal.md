# AutoSub 自增强闭环设计

参照 Shreya Shankar《Evals for AI Engineers》(O'Reilly, 2026) 的 Analyze-Measure-Improve 框架，
结合对当前代码库的实测。文中所有数字都在本机跑过，命令附在末尾。

## 一、现状诊断：一条开环流水线

AutoSub 已经用了很多 LLM：术语扫描、风格探测、对话画像、广告识别、敏感段识别、
第二人称审计、断句修复、错位检测、字幕审计、拼写检查。缺的不是模型调用，
而是这些调用的产物没有任何一处被系统自己读回来。规则只进不出，检测器触发一次就丢弃，
人的判断没有回写通道。用书的语言说，Analyze 阶段靠人肉读日志，Measure 阶段完全空缺，
Improve 阶段直接改源码。

具体到三个鸿沟：

理解鸿沟体现在没人知道规则集实际做了什么。我在 2702 行真实中文字幕上跑了全部 116 条
cleanup 规则，只有 3 条命中过，113 条从未命中。命中的 3 条里有 2 条造成了内容损坏。

规约鸿沟体现在规则分散在六处，彼此不知道对方存在：
`common/HARD_CONSTRAINTS.md` 的四个小节、`common/STYLE_GUIDE.md`（一份更激进的旧副本，
只被已成死代码的 `apply_style.py` 引用，留在仓库里当诱饵）、
仓库外的 `~/cc/config/terms.yml`、`smart_translate.py:2784` 硬编码的 `PREBUILT_GLOSSARY` 字符串、
启动时用正则从 humanizer-zh / verbalizer / subtranslator 三个 README 刮下来的规则、
以及每次运行由 `scan_source_terminology` 生成、跑完就扔的 `dynamic_glossary`。
最后这一项是字面意义上的丢弃学习成果：模型为每个视频分析出的术语表，
下一个视频遇到同样的术语要从头再分析一遍。

泛化鸿沟体现在检测器没有误报率。`subtitle_audit.py` 会写 `.audit.json`，
但没有任何东西跨视频聚合它，所以没人知道它准不准。

## 二、实测到的四个规则缺陷

这四个都是当前 main 分支上可复现的，不是推测。

**加载器不认 HTML 注释。** `HARD_CONSTRAINTS.md` 第 3 节写着"All entries are currently
commented out pending validation"，下面确实有一个 `<!-- COMMENTED OUT ... -->` 块。
但 `smart_translate.py:1069` 的 `load_regex_rules()` 只判断行首是不是 `|`，
对 HTML 注释毫无感知，于是正式表格和注释里那份重复表格都被加载了。
结果是同一条 `不是.*而是` 出现两次，替换值一次是空串，一次是字面量 `(禁止排比对比)`。
`common_utils.py:199` 的 `load_style_guide()` 有同样的问题，影响 PostOS 那条链。

**贪婪删除破坏语义。** `不是.*而是` 替换为空串，`.*` 贪婪匹配会吃掉一行里
第一个"不是"到最后一个"而是"之间的全部内容。Karp 那条视频里有这么一行：

```text
原文  最重要的不是绝对天资，而是对天资的管理，
实际  最重要的对天资的管理，
```

需要说清楚的是，当前成品文件（`.cn.srt`、`.bi.srt`、`.bi.ass` 和压好的
`_hardsub.mp4`）里这句是完整的。损坏发生在更早一轮，后来靠重跑修好了：
工作区里 `smart_translate.py` 有一处未提交改动，把"CN 静默丢掉自己 EN 的整个
从句"写进了 `_llm_alignment_check` 的失败模式清单，举的例子正是这两句，
同时在重译 prompt 里加了 never drop a clause, a negation or a contrast。

那是在模型层加的防线，管的是模型漏译。而删掉这句话的正则一直在
`HARD_CONSTRAINTS.md` 里活着，上面那个"实际"输出今天仍可复现。
同一个症状有两条成因，当时只堵了一条。`不要.*而` 的风险更大，
"而"在中文里极常见（而且、然而、从而），任何含"不要"的行都可能被整段删掉。

**预处理规则污染英文源文本。** 规则按替换值是否含 CJK 自动分成 asr / term 两类，
asr 类在 LLM 看到原文之前执行。`Standalone Claw | (?i)\b(claws?|clause)\b | Claw`
这条为某一个 Karpathy 视频写的规则，替换值不含 CJK，于是被归为 asr：

```text
The WHERE clause is missing a filter  ->  The WHERE Claw is missing a filter
We added a new clause to the contract ->  We added a new Claw to the contract
```

**词表和清理规则互相抵消。** `terms.yml` 里 `"Skills": "技能 (Skills)"`，
注释写着"不翻译或注明英文"。cleanup 的 `Remove Parentheses (En)` 模式是
`\([^)\u4e00-\u9fff]*\)`，正好匹配纯英文括号，于是：

```text
技能 (Skills)        ->  技能
数据目录（Catalog）很重要 ->  数据目录很重要
```

词表明确要求保留的英文注解，被下游规则删掉了。这类冲突靠人读文档发现不了，
但可以机械检测：拿每条 term 规则的替换值去跑一遍所有 cleanup 规则，看是否被改动。

## 三、四层改造

### 第 1 层 Trace：让每一行字幕可追溯

现在 `.translation_cache.json` 是 `{block_index: 译文}` 的扁平字符串映射
（`smart_translate.py:3036`），不记录模型、规则版本、哪条规则改写过它。
所以"这行是旧规则还是新规则产出的"这个问题无法回答，任何改动都是盲改。

升级为每 block 一条 JSONL 记录：

```json
{
  "block": 142,
  "src_raw": "The WHERE clause is missing",
  "src_scrubbed": "The WHERE Claw is missing",
  "pre_rules_fired": ["standalone_claw"],
  "cn_draft": "……",
  "cn_final": "……",
  "post_rules_fired": ["ban_bushi_ershi"],
  "model": "glm-5.3",
  "rules_hash": "a3f9…",
  "glossary_hash": "7c21…",
  "judge_flags": [{"eval": "alignment", "verdict": "fail", "reason": "…"}],
  "human": {"verdict": "fail", "code": "术语错", "fix": "……", "ts": "…"}
}
```

`rules_hash` 是规则集的内容哈希，是整套东西的支点。有了它，
规则一改，所有旧 trace 自动标记为"另一个规则版本产出"，
golden set 里哪些用例需要重跑一目了然。

这一层最便宜，也是其它三层的前提。对应书的第 9 章 Observability 一节。

### 第 2 层 Rules：单一规则库 + lint

把六处规则合并成一个带元数据的库，每条规则一个对象：

```yaml
- id: fde_person
  stage: post_llm          # pre_llm | post_llm | prompt_glossary
  pattern: '(?i)Forward[\s-]*Deployed\s*Engineer(s)?\b'
  replacement: 前线部署工程师
  scope: global            # global | domain:palantir | domain:dcmm | video:<id>
  origin: manual           # manual | feedback:<id> | agent:<date> | dynamic:<video>
  evidence: ["UC28xyR3iwg#142"]
  status: active           # active | candidate | retired
  ordered_after: [fde_pattern]
  stats: {last_fired: "…", fire_count: 31, false_positive: 0}
```

`scope` 解决跨域污染。`terms.yml` 开头写着"PostOS Terminology Glossary"，
里面有 `"Owner": "数据主人"`、`"Ownership": "认责"`、`"Quality": "质量"` 这类裸常用词，
它是数据治理语境的映射，现在被无差别注入每一个 Palantir 视频的翻译 prompt。
`scope: domain:dcmm` 就能把它关在该关的地方。

`status: candidate` 解决"新规则不敢直接上"的问题。审阅界面沉淀出来的术语先进 candidate，
在接下来 N 个视频里只记录命中不实际替换，攒够证据再转 active。

`ordered_after` 把现在写在 Notes 列里的自然语言约束（"Must come BEFORE FDE Person
to avoid substring match"）变成机器可校验的依赖。

配一个 `autosub rules lint`，检查项都来自上面实测到的问题：

编译失败；替换值为空或含 `(禁止…)` 这类占位符；模式含贪婪 `.*`；
同一 pattern 多份定义；一条规则的替换值被另一条规则再次改写（词表与清理互相抵消那一类）；
pre_llm 规则的替换值含 CJK；scope 为 domain 的规则出现在其它域的运行里；
fire_count 长期为 0 的死规则。

lint 直接回答"我改的规则前后会不会矛盾"。

### 第 3 层 Evals：把检测器变成有指标的评估器

`audit_second_person_references`、`detect_misaligned_blocks`、`particle_budget_violations`、
`detect_fragmented_spans`、`clean_untranslated_english`、`subtitle_audit.py`、
`spellcheck_srt.py` 已经是很好的检测器雏形。问题是它们只在流水线里触发一次、
自动修复、然后什么都不留。

统一输出 schema `{block, evaluator, verdict, reason, confidence}` 落进 trace，
再建 golden set。书里第 9 章给的规模是起步 20 到 50 条、成熟期 100 到 200 条，
每条带人工确认的参考译文和至少一条断言。现成材料就是你过去手工修过的地方，
AIPCon 12 那批逐词 diff 出来的修正可以直接转成用例。

然后 `autosub eval` 跑 golden set，输出每个 failure mode 的通过率加 bootstrap 置信区间。
规则、prompt、模型任何一处改动先过这道门。

两个必须注意的点，都是书里反复强调的：

数据泄漏。golden set 的 block 不能同时出现在 few-shot 示例或 `PREBUILT_GLOSSARY` 里，
否则测的是记忆不是泛化。第 9 章建议把"golden 输入与 prompt 内容做 diff"自动化，
这里可以直接做成 lint 的一条。

顺序。第 5 章和第 12 章都说先修规约错误再建评估器，因为规约错误改一行 prompt 就好，
为它建评估器是浪费。第二节列的四个缺陷全部属于规约错误，
应该先修掉，不要为它们写 evaluator。

LLM-as-judge 留给代码测不了的维度，比如"这句中文地不地道"。
按第 5 章的四要素写：单一失败模式、明确的 Pass/Fail 定义、few-shot、结构化 JSON 输出。
用 train/dev/test 三分（约 15% / 42% / 43%，dev 和 test 各保证 30 到 50 个 Pass 和 Fail），
拿人工标注算 TPR/TNR，再用 TPR/TNR 校正观测通过率。
judge 的模型版本要钉死，别用 alias。

### 第 4 层 Review UI：人的判断入口

Studio 现在有 task / style / output / model / log / history 六个页面，
没有字幕审阅界面。你看到问题只能口述给 Codex，Codex 改文件，
还得记得删掉旧的 `.bi.srt` 和 `.bi.ass` 否则 merge 不生效，再重压重传。
整条路上没有任何东西被写回词表或规则库。

界面做在现有的 Studio 里，作为一个原生页面，不走浏览器套壳。
Studio 已经有页面路由（`_select_studio_page`）、视频帧渲染
（`_render_preview_frame_worker` / `_display_preview_frame`）、时间轴选择器
（`StudioVideoRangeSelector`）、可滚动表格和卡片组件，审阅页需要的东西基本都在。
span 级标注用 `tk.Text` 的 tag 绑定就能做：给每条中文字幕行打 tag，
点击选中词组并高亮，替换文本走一个普通输入框。快捷键用 `root.bind`。

三栏：左边复用现有的视频预览加时间轴，中间 EN/CN 对照且中文可行内选中，
右边该行的 trace（哪条规则改过它、哪个模型、judge 怎么说）。

这里有个顺序上的好处：P1 到 P3 产出的都是纯 JSON/JSONL 文件，
界面只是它们的读取器。所以先用 Tk 做，将来若发现 span 标注在 Tk 里确实局促，
同一批产物可以直接换一个渲染层，P1 到 P3 不用重做。

选中一段中文后三个动作：

改成什么，直接给正确译文，写回 cache 并进 golden set 候选。
记一笔，自由文本 open code，攒着。
沉淀为术语，EN 词到 CN 译法，直接写规则库，status=candidate，
origin 记 feedback id，evidence 记当前 block。

第 10 章说键盘快捷键是性价比最高的单项，N 下一条 / F 标错 / D 暂缓 / G 沉淀术语，
能翻倍吞吐。暂缓按钮必须有，否则低置信度判断会污染数据。
标签必须可回溯修改，这是 EvalGen 用户研究的核心教训：
人自己的标准也会漂移，前 20 条的标注和后 20 条不一致，
界面不支持改标签就等于让漂移悄悄腐蚀数据集。
配套做法是留一个 10 到 15 条的锚点集，定期重标，用来发现自己的漂移。

审阅队列按第 10 章的比例混采：50% 失败驱动（检测器已标红的）、
30% 不确定（LLM judge 与规则检测器判断分歧的）、20% 随机。
随机那部分不能省，它是唯一无偏的整体质量估计，
没有它审阅会话会全是边缘案例，给出过度悲观的判断。

最后是"提炼规则"按钮，对应 DocWrangler 的模式：
把累积的 open code 加当前规则集喂给模型，产出规则 diff，
左右并排给你看，你确认才落库，落库后自动跑 lint 和 eval。
注意第 3 章的警告，不要让模型从零生成失败模式分类，
它的先验偏向"幻觉""指令遵循"这类通用标签，
对"词表注解被清理规则删掉"这种只有读真实数据才看得见的问题没有先验。
模型只负责把你已经写下的 open code 聚类，判断和取舍留在人这边。

## 四、P0 到 P3 已落地

2026-12-22 实施。回退方式见同目录 `ROLLBACK.md`，每一层都能单独关掉。

### P0 规则止血

`load_regex_rules()` 和 `load_style_guide()` 现在先剥掉 `<!-- -->` 块，
再按结构识别表头行和分隔行，不再依赖硬编码的表头拼写。
规则条数从 146 降到 73。降掉的 73 条里包括：注释块里那份重复表格、
表头被当成规则产生的 `Replacement` → `Notes`（它是 asr 类，
会在 LLM 看到之前改写英文原文）、以及分隔行产生的 `:---` 空规则。

`不是.*而是`、`不仅是.*更是`、`不要.*而`、`提了个醒` 四条移入注释块退休，
理由写在原位置：前三条的意图（不要让模型凭空造对比）已经由
`WritingStyle/README.md` 第 4 条在 prompt 层覆盖，
而它们无法靠事后删文本实现，因为同样的表层形式也承载着原文里真实存在的对比。
`Standalone Claw` 一并退休，等 P2 的 scope 机制就位后按视频重新加回。
四条空替换的 ban 规则改成 `有一说一[，,]?` 这种形式，
顺带吞掉尾随逗号，否则删完会留下悬空标点（`Remove Leading Punctuation`
在第 2 节，跑在第 3 节之前，接不住）。

`common/STYLE_GUIDE.md` 和 `apply_style.py` 加了死文件警示头，
后者的 `main()` 现在需要 `AUTOSUB_ALLOW_DEPRECATED_APPLY_STYLE=1` 才肯运行。
两个文件都没有删除。

### P1 Trace

新增 `trace_log.py`，流水线在每个视频旁写 `<video>.trace.jsonl`，
三类事件：`run_start`（模型、provider、style、block 数、规则指纹）、
`block_translation`（每块的 src_raw / src_scrubbed / pre_rules /
cn_pre_humanize / cn_final / post_rules）、`run_end`（状态、输出、
规则命中汇总、注入的 glossary 指纹）。

`humanize_text` 多了一个可选的 `trace` 参数，接收实际改动过文本的 rule_id 列表。
不传就是原来的行为。规则 id 由 `load_regex_rules` 从表格的 Description 列
派生（`fde_person`、`remove_parentheses_en`、`ban_意味着`），稳定可读。

规则指纹按来源分别给 sha256 前 16 位，覆盖 `HARD_CONSTRAINTS.md`、
`terms.yml`、`glossary_prebuilt.md`、`WritingStyle`、`humanizer-zh`、
`verbalizer`、`subtranslator`，外加一个 combined。
`AUTOSUB_TRACE=0` 完全关闭，实测不产生文件。

顺带把 `PREBUILT_GLOSSARY` 从 `main()` 里的字符串常量提到
`common/glossary_prebuilt.md`，加载时补回开头那个换行，
实测 sha256 与原字面量逐字节一致（`bfb9e2ff1e538a15`），prompt 没有变化。

### P2 规则库与 lint

新增 `rules_lib.py`，把四个来源编译成 166 条带 id / stage / scope / origin /
status 的记录，写到 `rules/compiled_rules.json`。
它是分析视图，不接管流水线的规则加载，所以默认零风险。
`id_drift` 检查会拿编译结果和 `smart_translate.REGEX_RULES` 逐条比对，
两边不一致就报错，这是防止分析视图和真实行为脱节的锚。

`terms.yml` 改用 `yaml.safe_load` 解析，和 `common_utils.load_terms()` 同源。
原先的正则在 `"Alpha": "核心优势" # 金融借喻：…不译为"阿尔法"` 这种
注释里带引号的行上会把注释吞进值里。

`python rules_lib.py lint [--corpus DIR] [--json]` 当前报 0 error / 15 warning。
warning 主要是 `bare_word_glossary`：`terms.yml` 开头写着它是
PostOS 数据治理词表，里面 `Owner`→`数据主人`、`Quality`→`质量`、
`Catalog`→`数据目录` 这类裸词现在被无差别注入每一个 Palantir 视频。
还有一条 `glossary_undone` 机械复现了 `技能 (Skills)` → `技能` 那个冲突，
一条 `divergent_store` 指出 `STYLE_GUIDE.md` 与在用的规则文件已经分叉。

带 `--corpus` 时给出真实命中率。在 `/Users/shanfu/cc/Projects` 上
扫了 7444 行原始转录和 5497 行译文，73 条正则规则里 72 条从未命中，
唯一命中的是 `space_after_comma`，2 次。
这个数字要连着语料构成一起看：`Spracks`、`CompleteStack`、`Claw`
那几条是给 Karpathy 的视频写的，而这个语料里没有他的视频，
所以"死规则"里有一部分只是没被采样到。但结论的方向是清楚的：
机械规则层现在几乎不做功，质量杠杆在 glossary 和 prompt 那一侧。

### P3 Golden set 与 eval

新增 `autosub_eval.py` 和 `evals/golden.jsonl`，61 条用例。
20 条是按缺陷手工写的（含两条 `known_fail`，对应上面那个尚未修的
glossary 与 cleanup 冲突），40 条由 `sample` 子命令从真实语料里抽：
它只挑当前经过后处理保持不变的行，所以接受一条用例就等于锁住一个
已经正确的行为。5088 行里只有 2 行会被改写，都是逗号后补空格。

`python autosub_eval.py run` 当前 58/60 通过、2 条 known fail、0 blocking，
退出码 0。`leakage` 子命令按书里第 9 章的建议，
把 golden 输入和 prompt 内容做 diff，防止测试用例泄漏进 few-shot。
`--with-llm` 才跑 LLM-as-judge 用例，默认不联网。

### 测试

新增 44 个用例（`test_rule_loading` 8、`test_trace_log` 10、
`test_rules_lib` 14、`test_autosub_eval` 12），
连同原有 107 个共 151 个全绿。
`test_rules_lib.LiveRuleSetTests` 和 `test_autosub_eval.ShippedGoldenSetTests`
直接对真实规则集和真实 golden set 断言，所以往 `HARD_CONSTRAINTS.md`
里加一条坏规则会让测试失败，而不是等到某个视频被改坏。

全量跑 47 个测试模块：35 个通过，7 个失败，5 个因联网超时。
7 个失败都与本次改动无关，已逐个核对：
`test_burn_engine`、`test_subtitle_style_options`、`test_transcript_language`、
`test_connection_cli`、`test_gemini_api`、`test_list_models`
是 `No module named 'Library'` / `'llm_utils'` / `'cloud_drives'`
这类调用目录导致的导入问题（`test_burn_engine` 从仓库根目录跑就通过）；
`test_subtitle_style_options` 的 5 条断言和 `test_autosub_state` 的 2 个错误
都在测 `autosub_gui.py` 的 Tk 控件属性与 `sub_position_var`，
该文件本次未改动，缺陷在 HEAD 里。
这三个模块对 `smart_translate` / `common_utils` / `HARD_CONSTRAINTS` /
`trace_log` / `rules_lib` 的引用数都是 0。

## 附：常用命令

```bash
cd /Users/shanfu/cc/Library/Tools/autosub/Library/Tools/autosub
PY=/Users/shanfu/cc/.venvs/autosub/bin/python

$PY rules_lib.py lint                                  # 规则冲突，0 error 才算干净
$PY rules_lib.py lint --corpus ~/cc/Projects           # 加上真实命中率与死规则
$PY rules_lib.py compile                               # 重编译 rules/compiled_rules.json
$PY autosub_eval.py run                                # golden set 回归门，退出码即结论
$PY autosub_eval.py leakage                            # golden 输入是否泄漏进 prompt
$PY autosub_eval.py sample --corpus ~/cc/Projects -o evals/golden.jsonl
```

改规则或改 prompt 之后跑前两条加 `autosub_eval.py run`，
三条都干净再压片。
## 五、域过滤与词记忆

同批实施。

### 域过滤

`terms.yml` 是 PostOS 共享的扁平词表，改它的格式会波及别的工具，
所以域信息放在旁挂文件 `common/glossary_scope.yml` 里。
没有列出的条目按 global 处理，行为与之前一致。
`~/cc/config/glossary_scope.yml` 优先于仓库里那份，可以在不动工具的前提下调整。

收录标准只有一条：换个语境就是错译。
仅仅是"只在某领域出现"不算，`Data Steward`、`Governance Plane`、`DCMM`
的键本身就自带限定，留在 global 不会误伤。
`Quality`→`质量`、`Security`→`安全`、`Metadata`→`元数据` 在一般语境下也是对的，同样不收。
最终收了六个：`Owner`、`Ownership`、`Catalog`、`Lineage` 归 data_governance，
`Alpha`、`alpha` 归 business。

`Alpha` 归 business 而不是 data_governance 是个容易搞错的判断。
terms.yml 的注释写明它是金融借喻，指企业通过 AI/数据获得的独有超额收益，
那正是 Palantir 那套叙事里的用法，而 autosub 的素材以这类内容为主。
数据治理内容走的是 DCMM Audit System，不经过这里。
所以默认激活集合是 `general,business`：
数据治理的四个错义被挡掉，商业借喻保留。

`smart_translate` 新增 `--glossary-domain`，默认取 `AUTOSUB_GLOSSARY_DOMAIN`
或 `general,business`；`AUTOSUB_GLOSSARY_SCOPE=0` 完全关闭过滤。
关闭时 `render_terms_glossary(None)` 与 `common_utils.load_terms()`
逐字节一致，这一点有测试守着，是打开过滤的安全前提。

真实流水线上验证过：默认域下注入 69 条、跳过 4 条，
一段含 "the owner of the dataset" 的素材译成"数据集的主人"，
不再被词表强推成"数据主人"。

### 词记忆

新增 `term_memory.py`，把 `scan_source_terminology` 每次跑完就扔的结果
存进 `rules/dynamic_terms.jsonl`（append-only）。
两条进入注入的路径：三个以上视频给出同一译法，或者人工在审阅里确认过。
人工确认的立刻生效，不需要等其它视频佐证。

译法不一致的术语不注入。三个视频里两个译"本体"、一个译"本体论"，
自动挑一个等于替人做了决定，所以这类只进 `inconsistent` 报告，
等人工 settle。settle 之后它从冲突列表消失并变为可注入。

接进去之后立刻发现一个新冲突类：动态扫描和人工词表互相矛盾。
真实 Palantir 转录上，扫描给出 `Shyam: 沙姆` 和 `Karp: 卡普`，
而 terms.yml 要求保留英文原形，两块内容进的是同一个 prompt。
修法是让扫描知道哪些词已经定过：`rules_lib.settled_terms()` 生成
"term: rendering" 清单传进 `scan_source_terminology`，
prompt 里明确要求不得另拟译法、也不要重复输出。
重跑同一段转录，`Shyam: Shyam`、`Karp: Karp`，lint 的冲突项归零。

`rules_lib lint` 相应加了两项检查。`dynamic_vs_curated_conflict`
比对词记忆与人工词表，只在人工条目是"保留英文"这类恒等映射、
且动态译法不是它的子串时才报，避免把 `FDE: 前线部署工程师`
对 `前线部署工程师 或 FDE模式，视语境而定` 这种细化误判成矛盾。
`dynamic_term_noise` 报句首话语标记（`Look: 听着`）这类候选提取漏进来的噪声。

## 六、P4 审阅页

做在 Studio 里，原生页面，不走浏览器。

拆成两层。`review_store.py` 是数据层，不含任何 Tk 代码：
发现项目、解析 `.bi.srt`（或 `.cn.srt` 配 `.en.srt`）、
按 block index 关联 `.trace.jsonl`、
用 `subtitle_audit.local_risk_reasons` 算风险信号、分桶、排队、
写回字幕、沉淀术语、加入回归集。
`review_page.py` 是一个 mixin，只有控件和回调。
`autosub_gui_studio.py` 因此只多了几行：类基座加 `ReviewPageMixin`、
页面 key 加 `"review"`、导航组加一个按钮、`setup_ui` 里多一次构建调用。

布局是 master-detail。列表用 Treeview，因为一个项目常有五百块，
逐块建 frame 会明显卡。选中块的英文和中文全文单独给一个阅读区，
表格单元格恰好会截断审阅最需要读的那部分。
右侧抽屉放判定分段控件、问题类型复选框、备注框和三个动作按钮。
快捷键 N/P/G/F/D 绑在页面 frame 上，图标按钮配 tooltip，
页面上不写快捷键说明。

队列按 50/30/20 混采：规则命中或硬风险信号的排最前，
软信号的其次，随机抽样垫底但不会被丢掉。
判定和备注写进 `<video>.review.jsonl`，append-only，
同一块的后一条覆盖前一条，所以改主意不会污染历史。

写回只动 `.cn.srt` 和 `.bi.srt`，各备份一份 `.bak_review`，
备份只在第一次生成，不会被第二次写回覆盖。
`.bi.ass` 和压好的视频故意不碰：从一次点击静默重新生成一个 700 MB
的视频不是合理的默认行为，状态栏会提示需要重新压片。

三个动作分别落到三个已有的产物上。
"采用译文"写回字幕文件。
"沉淀为术语"调 `term_memory.record_review_term`，人工确认过所以立即生效。
"加入回归集"往 `evals/golden.jsonl` 追加一条 `post_llm` 用例，
输入就是改后的中文、断言就是它本身，
以后任何规则或 prompt 改动再破坏这一行，`autosub_eval.py run` 就会红。

一个实现上的坑值得记：项目目录名带视频 id 的方括号
（`... [UC28xyR3iwg]`），`glob` 会把它当字符类，
`glob.glob(dir + "/*.bi.srt")` 返回空。
stem 探测改用 `os.listdir`，`find_projects` 的根路径用 `glob.escape`。

## 七、三件遗留问题

同批修完。

### 括号注解冲突

`rules_lib.protected_annotations()` 从两个词表里取出所有纯 ASCII 术语，
生成半角和全角两种括号形式（164 条），按长度降序排列。
`humanize_text` 在后处理通道开始前把它们替换成 `\x00A{n}\x00` 占位符，
规则跑完再还原。只作用于后处理通道：预处理只跑 asr 规则，不碰括号，
保持逐字节不变更划算。

保护范围刻意收窄。只保护词表里确实存在的术语的括号形式，
所以 `（Music）`、`(laughs)`、`（English comment）` 照旧被删，
`技能 (Skills)` 和 `数据目录（Catalog）` 保留。
不按域过滤：某个术语是否注入 prompt，
和它的括号注解能否从输出里被删掉，是两件事，
缓存译文或人工编辑都可能带着注解出现。

golden set 里那两条 `known_fail` 随即转绿，eval 主动提示摘标签
（`NOW PASSING ...: remove the known_fail tag`），标签已摘，现在 65/65 全通过。
5000 行的后处理耗时 0.15 秒，164 个分支的正则没有可感开销。

### COMMON_DIR

先更正上一轮的一处报告错误。当时我在 `/Users/shanfu/cc/Library/Tools/common`
目录下跑的探测，导入的是那一份 `common_utils`，
于是得出"autosub 的 `COMMON_DIR` 指向 `/Users/shanfu/cc/common` 那份七月旧副本"。
实际不是。机器上有三份 `common_utils.py`，
同一个 `ROOT_DIR/../common` 算式在三处解析到三个不同位置：

```text
/Users/shanfu/cc/common/                        -> /Users/common                        不存在
/Users/shanfu/cc/Library/Tools/common/          -> /Users/shanfu/cc/common              存在（七月副本）
autosub/Library/Tools/common/                   -> autosub/common                       不存在
```

autosub 用的是第三份，解析到一个不存在的目录，
所以 `load_style_guide()` 一直返回 0 条规则，
`deterministic_scrub()` 实际上什么都不改。
不是"读了旧规则"，是"一条规则都没读"。

改成 `COMMON_DIR = AGENTS_DIR`，也就是这个文件自己所在的目录，
这本来就是算式的意图。改完 `load_style_guide()` 返回 73 条，
与 `smart_translate.REGEX_RULES` 数量一致，两个解析器终于看到同一份文件。

改之前确认过影响面：`deterministic_scrub` 和 `build_deai_protocol`
在 autosub 树内没有任何调用点，`unslop_skills/` 目录也不存在，
所以对字幕流水线零影响。

另外两份在仓库外，属于 PostOS 和数据治理那条链。
`/Users/shanfu/cc/Library/Tools/common/` 那一份确实会读到七月副本，
修它等于给文章流水线一次性打开 128 条为字幕写的规则，
风险不对等，所以没动，留给你决定。
`rules_lib` 的 `divergent_store` 检查改成显式枚举这三处，
不再依赖 `common_utils.COMMON_DIR`（修完它会指向自己）。

### 预置词表的域标注

`glossary_scope.yml` 是两个词表共用的，`glossary_prebuilt.md` 的条目同样可以标注。
`filter_glossary_block()` 按行过滤，`domains` 为空时原文逐字节返回，有测试守着。

目前只标了一条：`telemetry`。理由是这条自己写着
"in enterprise context means operational/usage data"，
也就是出了企业语境该译回"遥测"。归 business，默认激活，
所以当前行为不变；`--glossary-domain general` 时它会被跳过。

`Conviction` 那条没标，上一轮把它说成"缺 scope 的补偿"是不准确的。
它的两个义项（Sarah Guo 的基金 / 普通名词"确信"）是同一个域内的词义分歧，
靠上下文判断，域标签表达不了，现在这种在条目里写清判据的做法是对的。

### 顺带修掉的一个

端到端复验时 trace 显示词记忆收进了 `Cloud Code -> Cloud Code`。
原因是 `scan_source_terminology` 从 `blocks` 取原文，
而 ASR 修正是在 chunk worker 里做的，`blocks` 到这里还是未修正的转录。
改成先过一遍 `humanize_text(is_source=True)` 再抽候选。
复验后同一段素材记的是 `Claude Code`。

## 八、当前状态

```text
测试    218 个用例，12 个模块全绿（含 12 个 GUI 用例）
lint    0 error / 16 warning / 4 info
eval    65/65 通过，0 known fail，0 blocking
leakage 无泄漏
```

16 条 warning 的构成：13 条 `bare_word_glossary`（terms.yml 里的裸常用词，
其中 4 条已通过域标注消除误伤，其余是 `Quality`→`质量` 这类一般语境也成立的，
留着当提示）、1 条 `divergent_store`（仓库内那份死的 `STYLE_GUIDE.md`）、
1 条 `glossary_undone`（`Qwen` 条目里的分号被 `semicolon_normalization`
改成全角，属于同一类冲突的无害实例）、
1 条 `dynamic_vs_curated_conflict`（词记忆里有历史数据时才出现）。

GUI 测试用子进程探针检测 Tk 是否可用：`tk.Tk()` 在窗口服务不可达时会无限阻塞，
进程内捕获不了，探不到就整模块跳过，不会拖住套件。
本轮窗口服务恢复后 12 个用例实跑通过，
其中两个暴露了测试自身对队列顺序的错误假设（队列把失败驱动的块排在前面，
所以首条不是 block 1），已改成按队列断言。

## 附：复现命令

```bash
cd /Users/shanfu/cc/Library/Tools/autosub/Library/Tools/autosub
PY=/Users/shanfu/cc/.venvs/autosub/bin/python

# 规则分类与条数
$PY -c "import smart_translate as st; from collections import Counter; \
  print(len(st.REGEX_RULES), Counter(r[2] for r in st.REGEX_RULES))"

# clause -> Claw
$PY -c "import smart_translate as st; \
  print(st.humanize_text('The WHERE clause is missing', is_source=True))"

# 词表注解被清理规则删除
$PY -c "import smart_translate as st; \
  print(st.humanize_text('技能 (Skills)', is_source=False))"

# 贪婪删除
$PY -c "import smart_translate as st; \
  print(st.humanize_text('最重要的不是绝对天资，而是对天资的管理，', is_source=False))"

# 116 条 cleanup 规则在真实字幕上的命中率（见正文，3 命中 / 113 从未命中）
```
