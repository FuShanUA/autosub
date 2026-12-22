<!-- 由 smart_translate.py 在导入时读取，作为 PREBUILT_GLOSSARY 注入翻译与注释 prompt。
     加载方式是在文件内容前补一个换行，以保持与原先内联字面量逐字节一致。
     这个文件原先是 smart_translate.py main() 里的一个字符串常量，既不能被人编辑，
     也不能被规则 lint 读到。改规则请同时跑 rules_lib.py lint。 -->

### PRE-BUILT GLOSSARY (always apply)
- Qwen: 通义千问 (Alibaba's LLM; use "千问" after first mention)
- telemetry: 运行数据 (NOT "遥测"; in enterprise context means operational/usage data)
- Conviction: Keep in English when referring to Sarah Guo's venture capital FUND/FIRM (e.g. "inside of Conviction", "when you started Conviction", "Conviction内部最大的分歧"). Translate as "确信" or "信念" when used as a common noun meaning personal belief or investment conviction (e.g. "leap of conviction" -> "纵身一跃的确信", "climb to conviction" -> "慢慢建立确信", "behind conviction" -> "在确信的背后", "what conviction looks like" -> "确信是什么样的"). Context determines which sense applies.
- diffusion model: 扩散模型
- diffusion-based LLM: 基于扩散模型的大语言模型
- serve a model / serving models: 提供模型推理服务 (never compress this into fragments such as "快么服务")
- service (technical deployment context): 服务 (translate the complete word; never truncate or phoneticize it)
- trial (CEO/job context): 试用期 or 试任 (NOT "审判"; a legal trial is "审判")
- Varun Mohan: 瓦伦·莫汉 (correct ASR variants include Baron/Barron Millich)
- John Schulman: 约翰·舒尔曼
- Charlie O'Neill: 查理·奥尼尔
- Ali Ghodsi: 阿里·戈德西 (correct ASR variants include Ali Goetze)
- Stefano Ermon: Stefano Ermon (correct ASR variant "Ermann")
- Chad Wahlquist: Chad Wahlquist (correct ASR variant "Walkwest")
- Baseten: Baseten (company name; correct ASR variant "Base10")
- Zyphra / Thinking Machines / OpenAI: keep the established company spelling unless a standard Chinese name is explicitly required
