# Hermes agent instructions research

## Guidance

Keep `AGENTS.md` short and actionable. Put repository-wide rules at the root and
specialized rules near the files they govern. Include concrete commands,
boundaries and links to task-specific material. OpenAI recommends reviewing
standing instructions regularly and pointing to documentation when relevant.
See [Codex instructions](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
and [OpenAI's guidance on keeping instructions current](https://developers.openai.com/blog/rethinking-skills-and-prompts-for-gpt-6-astra).

Prefer positive instructions that name the desired action. Keep explicit prohibitions
for real boundaries and pair them with a safe alternative or a stop condition.
For example, choose a supported device interface for an authorized operation
and follow the operator's confirmation policy. Anthropic recommends describing
the desired output directly in its [prompting guidance](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices).
This is a writing preference, not a guarantee of enforcement.

Use progressive disclosure for specialized procedures. Link to focused runbooks
from the relevant rule and explain when to read them. Anthropic documents staged
loading of skill metadata, instructions and resources in its [Skills overview](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview).
Hermes also discovers some directory instructions during tool use, as described
below. A Markdown link alone does not guarantee that its target is loaded.

## Hermes discovery

The following describes the [Hermes v1.1.2 prompt builder](https://github.com/NousResearch/hermes-agent/blob/v1.1.2/agent/prompt_builder.py),
particularly `build_context_files_prompt` and the candidate loaders. The
[v1.1.2 context-file documentation](https://github.com/NousResearch/hermes-agent/blob/d8778557d325ba4ad5c7da02ec9717c7e7b72e66/apps/docs/content/en/user-guide/features/context-files.md)
also describes these mechanisms. PiServ's role defaults to `latest`, so check
the deployed revision before assuming identical behavior after an upgrade.

1. At startup, the first nonempty project context type wins. Hermes checks
   `.hermes.md` or `HERMES.md` by walking up to the Git root, then the
   `AGENTS.md` family, then `CLAUDE.md` in the working directory, then
   `.cursorrules` and `.cursor/rules/*.mdc` there.
2. For the `AGENTS.md` family, Hermes combines the Git-root-to-working-directory
   chain in that order. In each directory it tries `AGENTS.override.md`,
   `AGENTS.md`, then `agents.md`, using the first nonempty readable file.
   Identical content is deduplicated. Outside a Git repository, only the working
   directory is checked. Context files are scanned and may be truncated.
3. `SOUL.md` comes independently from `HERMES_HOME` for agent identity.
   It does not replace the project context chain.
4. During a session, the [v1.1.2 subdirectory tracker](https://github.com/NousResearch/hermes-agent/blob/v1.1.2/agent/subdirectory_hints.py)
   can append newly discovered directory hints to tool results. It checks
   `AGENTS.override.md`, `AGENTS.md`, `agents.md`, `CLAUDE.md`, `claude.md`, then
   `.cursorrules` per directory. It bounds ancestor walking, skips duplicates
   and restricts discovery to the workspace. Disabled or hosted contexts can
   suppress this behavior. The startup type selection does not describe this
   separate per-directory hint mechanism.

Codex has a different [discovery contract](https://learn.chatgpt.com/docs/agent-configuration/agents-md).
It loads global guidance from `CODEX_HOME`, then a project chain from root to
working directory, preferring `AGENTS.override.md` over `AGENTS.md` and configured
fallback names per directory. Its documented default combined project limit is
32 KiB. Do not assume Hermes loads Codex's global file or uses the same limit.

## PiServ application

The PiServ playbooks bind the managed smart-home policy to the Hermes workspace
as `AGENTS.md`. Keep the working directory aligned with that workspace and
check for higher-priority `.hermes.md`, `HERMES.md` or `AGENTS.override.md` files
before diagnosing missing policy. Test discovery on the deployed version when
changing the binding. State the operator's chosen confirmation boundaries
explicitly and enforce access boundaries in the tools where appropriate.
