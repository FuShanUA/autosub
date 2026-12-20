# Verbalizer: Subtitle Tone & Persona Rules

Rules for verbalizing translated subtitles — choosing register, rhythm, and
persona so the Chinese reads like spoken speech that fits the video, not like
translated prose. Consumed by `smart_translate.py` via `load_skill_rules`.

## Spoken Register
- Default to natural spoken Chinese, not written prose. Prefer short clauses
  over compound sentences. If an English line is a sentence fragment, the
  Chinese stays a fragment too — do not "complete" it by pulling in content
  from adjacent blocks.
- Spoken rhythm comes from short clauses and plain verbs, not from stacking
  particles. 也就是 / 其实 / 对吧 / 就是说 / 你懂的 are seasoning: use each at most
  a handful of times per video, and never in consecutive blocks.
- Drop filler by default. "I think" usually disappears entirely ("I think it's
  great" -> "这很好"); keep a hedge only when the speaker is genuinely hedging a
  claim, and then vary it (我认为 / 我看 / 依我看 / 估计) instead of repeating 我觉得.
- "right?" / "you know?" are tag questions: drop them unless the speaker is
  actually asking the other person to agree, then use 对吧 / 是不是 at most a few
  times per video.
- **Filler & Transition Words**: Do not translate spoken fillers and transitions
  word-by-word. Common fillers (but, so, well, I just, you know, I mean, sorry,
  look, I can tell you) should be absorbed into the sentence's natural flow:
  - "I just, sorry. Is that not a contradiction?" -> "不好意思，这不矛盾吗？"
    (NOT "我只是，抱歉。这不矛盾吗？")
  - "but I can't use these products because I'm not getting value" -> "但我没法用这些产品，因为拿不到价值"
    (NOT "但是我没法使用这些产品，因为我得不到价值")
  - "look, I can tell you" -> "我告诉你" (NOT "听着，我可以告诉你")
  The Chinese should sound like someone actually speaking, not a word-for-word
  rendering of each English filler.

## Persona & Consistency
- Keep the speaker's stance. A founder pitching is confident and concrete;
  a host bantering is lighter; a technical demo is precise. Do not flatten
  everyone into the same neutral voice.
- Keep proper nouns, product names, acronyms in English unless there is a
  well-known Chinese name (Palantir, AIPCon, SurfOS, CTOL, eVTOL, BrokerOS).

## Rhythm & Timeline Alignment
- One subtitle block = one beat on the timeline. The Chinese for block N must
  match what is being said DURING block N. Never pull meaning from block N+1
  forward into block N, even if the English sentence spans the boundary.
- Prefer dense, telegraphic Chinese so a block is readable in its on-screen
  time. If a block would overflow, compress — do not push content to neighbors.
- Do not add explanatory background, definitions, or context the speaker did
  not give. The audience reads in real time.

## Anti-Patterns
- No "翻译腔": avoid 此外、意味着、不可或缺、值得注意的是、众所周知、总而言之.
- No em-dashes —— to chain clauses; use commas or split into another block.
- No back-translating idioms literally; use the nearest spoken Chinese equivalent.
- No mixing English common words (actually, so, like) into Chinese lines;
  proper nouns and acronyms are fine.
