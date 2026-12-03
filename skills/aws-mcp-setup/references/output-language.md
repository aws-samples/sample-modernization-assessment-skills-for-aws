# Output language and localization

Skill definitions, references, canonical templates and code stay in English.

## One language per run

A run has one report language: **English unless the person gave `lang <tag>`** (for example `lang ko`, or `4 ko` in
the scope interview). The language the person happens to write in does not change it, and neither do the AWS region,
the OS locale or the account. `scope.json` records it as `output_language`; every stage reads it from there.

Every artifact the agents write is **English**, whatever the report language: manual checks, key issues, Specialist SA
Agent advice and candidates, list-price labels, diagram graph labels and captions. The validators refuse text in another
language. For a report in English, `06-assessment/assessment.html` is the deliverable. For another language, the
finished English report is translated once, at the end, into `06-assessment-<tag>/assessment.html`; that folder is the
deliverable. Nothing is ever half translated: the English draft is all English and the localized copy is all in the
target language, and the layout check flags English sentences left in it.

Record the decision for the helper:

```bash
python3 "$TOOLKIT_SKILL/scripts/localize_artifacts.py" language \
  --language "<scope.json output_language>" --output "$RUN_DIR/output-language.json"
```

## Translating the finished report (report language other than English)

The helper does not translate; the agent does, in parallel chunks, and the helper checks every unit.

1. Finish canonical reports and source HTML/SVG, preserving the original snapshot.
   Paths are fixed so every run looks the same: `CANONICAL_RUN="$RUN_DIR/06-assessment"`,
   `LOCALIZATION_WORK="$RUN_DIR/localization-work"`, `LOCALIZED_RUN="$RUN_DIR/06-assessment-<language>"`
   (for Korean `06-assessment-ko`). `apply` refuses any other output folder for `06-assessment`.
2. Prepare a translation plan outside the source bundle. `--reuse` carries the translations of an earlier plan of the
   same language (a re-render of the same run) so only changed text is translated again; glossary terms are pre-filled:

   ```bash
   python3 "$TOOLKIT_SKILL/scripts/localize_artifacts.py" prepare \
     --source "$CANONICAL_RUN" --context "$RUN_DIR/output-language.json" \
     --output "$LOCALIZATION_WORK/ko.plan.json" [--reuse "$LOCALIZATION_WORK/ko.plan.previous.json"]
   ```

3. Split what is left into chunks with a brief and the glossary, translate the chunks in parallel, merge, and list every
   unit the checker would refuse:

   ```bash
   python3 "$TOOLKIT_SKILL/scripts/localize_artifacts.py" chunks --plan "$LOCALIZATION_WORK/ko.plan.json" --folder "$LOCALIZATION_WORK/chunks"
   # one sub-agent per chunk-NN.src.txt, at low effort (see below for the model), at most four at a time (close the
   # finished Specialist SA Agent and translator sub-agents first: clients cap open sub-agents), with this prompt and
   # the paths written out in full (a sub-agent shares neither your shell variables nor your conversation):
   #   Read $LOCALIZATION_WORK/chunks/BRIEF.md and follow it. Translate chunk-NN.src.txt into chunk-NN.ko.txt.
   #   Run the check line from the brief and reply with its output only.
   python3 "$TOOLKIT_SKILL/scripts/localize_artifacts.py" merge --plan "$LOCALIZATION_WORK/ko.plan.json" --folder "$LOCALIZATION_WORK/chunks"
   python3 "$TOOLKIT_SKILL/scripts/localize_artifacts.py" check --plan "$LOCALIZATION_WORK/ko.plan.json"
   ```

   A chunk is numbered lines (`12| <English>`) and its translation the same numbers with the target (`12| <Korean>`),
   written with the file tool: the translator writes only the translations, not unit ids or a script. Each chunk
   carries the glossary terms it uses (`chunk-NN.glossary.json`), and the translator's `chunk-check` applies the rules
   of `check` to its own lines, so most refusals are fixed inside the translator. `merge` exits 3 and lists a chunk
   under `invalid` when its numbers are missing, repeated or empty; start a translator again for that chunk only.

   Translation needs care with numbers and terms, not deep reasoning, and `check` refuses changed numbers and
   identifiers, avoided terms, English labels left in place and verb sentence endings, so the translators run at low
   effort, on a small model where the client allows it. On a measured run, Opus translators cost about
   40% of the whole assessment.

   | Client | How to start each translator |
   |---|---|
   | Claude Code | Agent tool with `model: "haiku"` and `effort: "low"`; `moda-skill config` maps `haiku` to Claude Haiku 5.5 in the project settings (`ANTHROPIC_DEFAULT_HAIKU_MODEL`, a value already set there is kept) |
   | Codex | `spawn_agent` without `model`, with `reasoning_effort: "low"` and `fork_turns: "none"`: your own model at low effort, from the brief alone, also when a translator is started again. Codex hands a sub-agent its task in a form only the parent's model reads: a Luna or Terra translator under a Sol session reported an empty task, and a forked translator starts with the whole parent conversation (about 235,000 tokens) in every request |
   | Kiro CLI | the sub-agent `moda-translator`, which `moda-skill config` installs in `.kiro/agents/` pinned to `claude-haiku-5.5` (edit its `model` to use another model); when it is missing or does not start, the default sub-agent |

   When the small model is not available in the client's setup (the first translators fail at once with a model error),
   start them again one size up at low effort (Claude Code: `model: "sonnet"`; Kiro CLI: the default sub-agent) and say
   so in one line.

   `chunks` keeps units without words (numbers, IDs) as they are and sends the rest. `merge` marks a target equal to its
   source as preserved, except when another unit of the same form (the same words around other names or IDs, such as
   `NAT gateway shopnow-nat-a` and `NAT gateway shopnow-nat-b`) was translated: it then takes that translation with its
   own identifiers, and `check` refuses any unit of a translated form still left in English. `check` also refuses a target that still reads as English (three English function words, or an
   English word glued to the translation), the trace of word-by-word substitution; translate those units again as whole
   sentences. `check` exits 3 with every remaining problem and its reason (a changed number or ID, a glossary
   phrase to avoid, an English label left in place); fix those targets in the plan and run `check` again until it
   passes. Without a sub-agent tool, translate the chunks yourself one after another. When a translator does not deliver its chunk, start it again once, then translate that chunk yourself; never use a translation package, engine or service, and install nothing (the guard refuses package installs during a run).
4. Apply into a fresh directory outside the canonical source (running `apply` again after a fix replaces its earlier
   output, which moves to `localization-work/replaced-<UTC time>/`; do not delete it by hand):

   ```bash
   python3 "$TOOLKIT_SKILL/scripts/localize_artifacts.py" apply \
     --plan "$LOCALIZATION_WORK/ko.plan.json" --output "$LOCALIZED_RUN"
   ```

5. Review titles and body text for completeness, meaning and terminology. HTML lang
   alone is insufficient. Set appropriate CJK fallbacks or right-to-left layout
   when needed. Then check each localized page from the DOM, not from screenshots:

   ```bash
   node "$TOOLKIT_SKILL/scripts/render_artifact.mjs" "$LOCALIZED_RUN/assessment.html" "$LOCALIZATION_WORK/qa-assessment" --check
   ```

   `--check` renders every page of the report at 1280 px and 390 px and records page overflow, elements
   wider than their container, clipped text, images and SVGs that did not render,
   same-page links without a target and English sentences left in a non-English page
   (`layout-check.json`). Exit code 0 is the pass; on failure it also writes `page.png`
   for the person, and you fix what the issue list names (an untranslated unit, a long
   unbroken label) and run it again. Diagrams drawn by `diagram.py` carry their render inputs;
   `apply` translates their labels whole and redraws them, so boxes fit the translated text. Do not rerun an old English
   report-authoring script over localized output.
6. After language review and the layout check pass, mark the bundle complete with the helper (not by editing
   localization.json): `python3 "$TOOLKIT_SKILL/scripts/localize_artifacts.py" finalize --output "$LOCALIZED_RUN"
   --plan "$LOCALIZATION_WORK/ko.plan.json" --layout-check <qa folder>/layout-check.json`. It records
   language_review and visual_qa and exits 3 with what is still open. Deliver the localized bundle. Pending
   translations, raster regeneration or QA mean the result is still incomplete.

The agent can supply any language it can translate faithfully; no fixed locale
catalog is imposed. Uncertain translations require review, not silent English
fallback. Structural validation does not prove linguistic accuracy or meaning.

## Glossary and style rules

`assets/glossary.<lang>.json` (currently `ko`) carries preferred renderings for recurring report
labels, phrases to avoid with the reason, sentence endings to avoid (`target_patterns`, regular
expressions) and style rules. `prepare` attaches the glossary to the plan and pre-fills units whose
source is an exact glossary term; `apply` rejects a target that contains an avoid-phrase (bullet
separators are tolerated in short labels such as chips and legends) or matches a target pattern. Add run-specific terms under `glossary_extra` in the plan rather than editing the bundled
file during an assessment; propose durable additions through the repository.

Korean style rules the agent applies when translating narrative:

- End sentences in the noun form of a bulleted Korean report (the nominal endings the glossary's style rules list),
  not in the polite or plain verb endings. The glossary's `target_patterns` reject those endings, so `check` lists
  every unit that still has one.
- Keep sentences short: one claim each, about 50 characters; render hedges such as "would" or "worth considering"
  with the short suggestion ending the glossary gives instead of a long polite phrase.
- One claim per sentence; do not string nouns together with `·` or `+` in body text.
- Explain, do not transliterate, English idioms (dialect, immutable artifact, local score).
- Introduce a technical term once with a short parenthetical, then reuse the Korean term.
- Keep the reader's order: what is wrong, why it matters, what to do, then the evidence.
- Keep service names, identifiers, numbers and URLs unchanged.

Review the localized report for these rules before marking `language_review` as passed; the
glossary check is mechanical and does not judge fluency.

## Preservation rules

Localize Markdown prose, HTML/SVG visible text and accessibility labels, including
embedded SVG. JSON localization is restricted to narrative fields in findings.json,
pathways.json, candidates.draft.json, checks.enriched.json, screener-findings.json,
key-issues.json and assessment-summary.json.
Keep IDs, scores, enum values, keys, counts, URLs and references unchanged.
Product names and literal codes can remain with a localized explanation.

Raw evidence, inventory/collection manifests, code blocks, commands, link destinations,
styles, SVG coordinates/data IDs and initial D2 render evidence stay canonical.
Final human-facing SVG/PNG diagrams must use the requested language; initial
graph/D2 sources remain references. Source hashes are checked and originals are
never overwritten.

Generated diagram PNGs and report previews are removed from the localized copy
for regeneration; ordinary bitmap assets remain. Source-language QA records are
archived and marked pending for the localized copy. A source QA pass is not a
localized-output QA pass.
If an ordinary bitmap contains language-specific prose, provide a localized asset
or regenerate it during review; changing its surrounding caption does not translate
text embedded in pixels.

Never localize SKILL.md or the project source tree for a result-language request,
translate raw evidence in place, or change recommendation states or numeric results.
Preserve historical reports.

Pass the resolved language to companion diagram/Bento workflows as well. This
helper targets static reports and the listed JSON narrative formats; it does not
translate text stored in application scripts, serialized deck state, PDF or DOCX.
Use those artifacts' native authoring workflows in the requested language and
verify their rendered output separately.
