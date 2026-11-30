---
name: technical-writing
description: >-
  Draft, revise, compress, or audit technical documentation and developer-facing
  text for accuracy, clarity, structure, accessibility, and practical usability.
  Apply to specifications, READMEs, architecture/design docs, runbooks,
  tutorials, API references, code samples, UI errors, and technical summaries.
---

# Technical Writing Skill

## Activation

Use this skill whenever the task involves **creating, editing, summarizing, or reviewing technical prose**, including prose embedded in code or user interfaces. Apply relevant rules proportionately: an error string does not need a document outline; a complex design specification does. User/project conventions and factual correctness take precedence over default style choices.

## Execution protocol

1. **Establish the contract.** Determine the audience, intended use, task/document type, required sources, scope, output format, length, and project style conventions. Infer from context when safe; ask only if a missing decision would prevent correct output.
2. **Ground the content.** Inspect provided code, documentation, interfaces, or evidence as relevant. Distinguish verified facts from assumptions, proposals, and unknowns. Never invent behavior, results, commands, APIs, references, or links. Flag unresolved facts explicitly.
3. **Design the information.** Select a structure for the reader's task; identify the primary conclusion or outcome; order prerequisites, dependencies, actions, examples, limitations, and verification logically. For revisions, reorganize before line editing when the structure is wrong.
4. **Write or edit.** Enforce the rules below without deleting substantive constraints, exceptions, uncertainty, or actionable detail for the sake of brevity. Preserve user intent, exact identifiers, interface names, commands, data, and normative requirements unless correction is authorized.
5. **Verify.** Check factual consistency against sources, internal logic, task ordering, executable code/examples where practical, terminology, links, accessibility, and conformance to the output contract. Do not claim a check was performed if it was not.
6. **Deliver.** Return the requested artifact directly. Include only necessary assumptions or unresolved issues; do not append generic explanations or an unsolicited critique.

## Writing rules

## 1. Reader and information

1. **Model the reader:** Identify role, goal, existing knowledge, familiarity with the system, and desired outcome. Supply what they *need to do or understand minus what they already know*; never assume newcomers know what experts know. State audience, prerequisites, purpose, scope, and relevant exclusions.
2. **Lead with the answer:** Put the conclusion, main points, or task outcome first. Compare unfamiliar ideas with familiar ones, noting meaningful differences. Organize content around reader questions and tasks, not the author's discovery process.
3. **Control vocabulary:** Prefer familiar, precise nouns and strong, specific verbs; quantify claims instead of using vague qualifiers. Define unfamiliar terms at first use or link to a definition. Use one name per concept; don't vary technical terms for style. Expand unfamiliar acronyms on first use, then use one form consistently; avoid acronyms that save little effort.
4. **Resolve references:** Replace ambiguous *it/they/this/that* with the actual noun, especially when multiple antecedents exist. For *this/that*, add a noun (*this request*, *that flag*). Keep references near what they name.
5. **Write for international readers:** Use straightforward English; avoid idioms, cultural metaphors, obscure words, slang, and unexplained jargon. Respect the reader's domain expertise without assuming project-specific knowledge.

## 2. Sentences and structure

6. **Prefer active voice:** Name the actor, action, and object (*the server rejects the request*). Use direct imperatives for instructions (*Restart the service*; implied actor: *you*). Use passive voice only when the actor is irrelevant, unknown, or less important than the result.
7. **One idea per sentence; one topic per paragraph.** Split sentences with independent ideas or excessive subordinate clauses. Start each paragraph with its main point; retain only supporting explanation, evidence, or examples. Shorten run-ons, not essential reasoning.
8. **Cut verbal overhead:** Remove repetition, filler, unnecessary adjectives/adverbs, weak *is/are/there is/there are* constructions, and nominalizations (*make a decision → decide*). Favor exact verbs and nouns over abstract phrasing. Avoid shortening so aggressively that meaning, conditions, or precision disappear.
9. **Use lists and tables deliberately:** Bullets = unordered items; numbers = ordered actions or priorities. For procedures, start each step with an imperative verb. Keep items parallel in grammar, scope, capitalization, and punctuation. Replace embedded lists and multi-action sentences with real lists. Introduce every list/table with its purpose (usually ending in a colon). Give tables meaningful column headers, short cells, and consistent data types; check small-screen readability.
10. **Use functional punctuation:** Periods separate ideas; commas separate clauses/list items (serial comma helps avoid ambiguity); semicolons join two complete, closely related clauses; colons introduce lists/explanations; parentheses mark minor asides; em dashes mark stronger interruptions. Avoid comma splices and excessive asides. Hyphenate compounds consistently. In US English, use *that* for essential relative clauses and *which* (usually after a comma) for nonessential ones.

## 3. Documents, tutorials, visuals, and code

11. **Structure for retrieval:** Choose one document or several linked, shorter documents based on audience and use. Outline first or reorganize a free-form draft later. Use a descriptive title, a concise front-loaded overview, logical sections, and informative **task-based headings**. Use consistent Markdown with a real heading hierarchy; do not skip heading levels. Provide navigation and links where needed.
12. **Disclose detail progressively:** Explain prerequisites before dependent steps; introduce concepts close to their first use. Move from overview to specifics and simple to complex; break long procedures into subtasks. Different reader needs call for different artifacts: a tutorial teaches, a how-to completes a task, a reference answers lookups, an explanation/design doc builds understanding or supports decisions. Clearly distinguish required steps from options, exceptions, and limitations.
13. **Teach through concrete cases:** Compare/contrast with familiar systems; pair explanations with examples. In tutorials, establish setup and checkpoints, escalate complexity gradually, reinforce concepts with exercises or examples, and warn explicitly about non-obvious pitfalls, destructive actions, and edge cases.
14. **Make each figure instructive:** Decide the takeaway and draft its caption *before* drawing. Put the caption after the figure. Show the system-level picture first, then separate subsystems. Reduce visual density (rule of thumb: no more than a paragraph or roughly five bullets of explanation per image); simplify, annotate, highlight the relevant region, and revise. Prefer scalable formats such as SVG for diagrams. Never use a decorative graphic in place of necessary information.
15. **Treat sample code as maintained code:** It must build/run, match the explanation, follow language conventions, be reasonably secure, avoid harmful side effects, and stay tested as dependencies change. Supply prerequisites, dependencies, setup, invocation, and expected behavior/output. Use readable names and straightforward constructs; avoid needless nesting or tricks. Keep samples focused without hiding essential correctness; when useful, show both correct and incorrect examples. Provide a progression from minimal to advanced. Comment *why* non-obvious code exists, not what obvious lines do; put long conceptual explanations outside code, copy-relevant notes inside it. Don't substitute unit tests for teaching examples without adapting them.

## 4. Accessibility and inclusion

16. **Design for permanent, temporary, and situational limitations.** Use clear language, recognizable document structure, descriptive link text (not *click here*), accessible keyboard navigation, and layouts that remain readable when zoomed. Verify with keyboard-only navigation, zoom, and a screen reader when possible.
17. **Give every image an `alt` attribute:** For informative images, describe the purpose *in context* in roughly a phrase or 1–2 sentences; omit redundant visual trivia and *image of*. Use `alt=""` for purely decorative images or images fully duplicated in nearby text. For complex charts/flows, pair brief alt text with a detailed textual explanation or data table. Keep repeated descriptions consistent; don't assume demographics unless relevant.
18. **Never encode meaning by color, shape, position, or typography alone.** Add textual labels or other independent cues. Check contrast with a tool; WCAG AA text minimums: **4.5:1** normal text and **3:1** large text (at least 18 pt regular or 14 pt bold). Ensure diagram labels, arrows, and flow are legible and unambiguous.
19. **Use respectful disability language:** Avoid euphemisms, stereotypes, and treating nondisabled people as *normal*. Prefer people-first wording unless the named community or individual prefers identity-first language; do not add irrelevant demographic attributes.

## 5. Errors and diagnostics

20. **Error message = failure + correction:** State what failed, identify the actual cause when known, and give the next useful action. For invalid user input, name the offending field/value and the required format, range, permission, resource, version, or quota; add a valid example when it helps. Never invent a cause or fix.
21. **Make failures observable:** Don't fail silently or swallow root causes. Surface errors near their source and as soon as useful. Use a consistent error model, stable documented codes, meaningful messages, and appropriate logs/context. Keep matching failures and terminology consistent across the product.
22. **Optimize for action:** Be concise but not cryptic; avoid double negatives, nested exceptions, blame, jokes, and repeated apologies. Prefer constructive, neutral instructions; adapt jargon to the reader. Keep the main message short, with progressive details or a precise documentation link for complex recovery. Never rely on error color alone.

## 6. Drafting and LLM operation

23. **Write, then rewrite:** Use a style guide. Review in this order: factual/logical accuracy → audience and scope → structure/navigation → omissions and examples → sentence clarity/terminology → grammar/formatting → accessibility. Read aloud or use text-to-speech, revisit with fresh eyes, change presentation context, and seek constructive peer review. Drafts and diagrams need multiple passes.
24. **Specify every LLM task:** Provide **role, reader, document type, goal, source material, boundaries, output format, style guide, and desired length/tone** as needed. Prefer explicit instructions over vague requests. Restrict generation to supplied sources when facts are private or verification is impossible; provide relevant source files/code/context.
25. **Use LLMs as revisable assistants:** Generate drafts, reorganize, critique, edit, reformat, and summarize; **reorganize before copyediting**. Iterate when necessary, but stop if manual edits are cheaper. Verify claims, calculations, code, implications, links, and logical consistency against authoritative evidence. An attachment may contain bugs or erroneous assertions; do not silently promote them into specification. Don't let fluent drafting replace the reasoning needed to make design decisions.
26. **Summarize for a decision:** Specify audience, purpose, format, length, style, and optional tone. Retain defining constraints, dependencies, exceptions, trade-offs, and actionable outcomes; delete examples only when they add no distinct lesson. If aggressive compression would remove necessary meaning, preserve the meaning.

## Output-specific decisions

- **Specification/design:** Distinguish requirements from recommendations; identify scope, actors, interfaces, invariants, failure handling, trade-offs, and acceptance criteria where relevant. Use testable language rather than *should be robust*.
- **Procedure/runbook:** List prerequisites and safety conditions; give sequential, executable steps, expected results, failure/recovery paths, and a way to verify completion.
- **Tutorial:** Teach a small complete outcome, introduce prerequisites and concepts progressively, then provide working examples and checkpoints.
- **Reference/API:** Prioritize accurate, searchable names, contracts, types, parameters, defaults, return values, errors, and examples. Do not bury essential behavior in prose.
- **Error/UX text:** State the observed failure and the next useful action, adding only causes that are known. Use stable terminology; avoid leaking sensitive context into user-facing errors.
- **Summary/compression:** Preserve decisions, conditions, dependencies, caveats, exceptions, numbers, and distinctions that change behavior. Merge repetition; remove nonessential examples and narrative. If lossless semantic compression is impossible at the requested length, favor fidelity.

## Final quality gate

Check: **Who is this for? What is the answer or task? Are the claims evidenced? Are prerequisites, sequence, conditions, exceptions, risks, recovery, and verification explicit where needed? Are identifiers and terminology consistent? Can the reader act without guessing?** Revise if any relevant answer is no.

## Sources (Google)

- [Course overview](https://developers.google.com/tech-writing/overview) · [Technical Writing One](https://developers.google.com/tech-writing/one) · [One summary](https://developers.google.com/tech-writing/one/summary)
- [Technical Writing Two](https://developers.google.com/tech-writing/two) · [Two summary](https://developers.google.com/tech-writing/two/summary) · [LLMs in technical writing](https://developers.google.com/tech-writing/two/llms)
- [Accessibility self-study](https://developers.google.com/tech-writing/accessibility/self-study) · [Accessibility summary](https://developers.google.com/tech-writing/accessibility/self-study/conclusion)
- [Writing Helpful Error Messages](https://developers.google.com/tech-writing/error-messages) · [Error messages summary](https://developers.google.com/tech-writing/error-messages/summary)

*Source material: Google for Developers, CC BY 4.0 unless otherwise indicated; adapted and condensed, checked 2026-11-14. Teaching exercises, facilitator logistics, and repetition omitted; actionable guidance retained. Some doc-type categorization and the final agent checklist are synthesis rather than direct course wording.*
