# Content Fabric Agent Rules

- Treat “восстанови бота” as a request to restore all Content Fabric services unless the user narrows the scope. Check Docker and the existing PostgreSQL database, Redis, Telegram polling, both Celery workers and beat, scheduled jobs, and the local and public Django admin login pages, including the SSH tunnel. Verify live responses and queue activity before reporting recovery. Keep healthy services running and report any deferred or unavailable service.
- Start, stop, restart, and inspect the Telegram bot only through `scripts/botctl.sh`.
- Do not run the bot directly with `.venv/bin/python main.py` unless the user explicitly asks for a foreground debug run.
- Do not start the bot with `launchctl`, `nohup`, PyCharm, or ad hoc shell commands from Codex.
- Before changing bot process state, run `scripts/botctl.sh status`.
- If `scripts/botctl.sh status` reports an unmanaged bot-like process, do not kill it unless the user explicitly asks. Adopt it with `scripts/botctl.sh adopt <pid>` when needed to continue normal bot management, unless the user explicitly says not to.
- After code changes that affect the running bot, restart it yourself through `scripts/botctl.sh restart` unless the user explicitly says not to restart.
- After changes to the admin panel (including models, forms, templates, configuration, or admin registration), restart the admin service yourself unless the user explicitly says not to restart. Restarting the Telegram bot does not restart the admin panel. Use the existing admin service manager and verify the affected admin page after restart.
- After each deployed change to the marketer, give the existing Codex chat “Ревьюер маркетинга Content Fabric” the live links to both blogs and the saved editions. Have it open the reports, check original sources and the filming decisions, and return its findings. Follow the review procedure in `docs/marketer.md`. This review is triggered by the update.
- Start or inspect final video build workers only through `scripts/botctl.sh final-worker <run_id>`, `scripts/botctl.sh final-worker-foreground <run_id>`, and `scripts/botctl.sh final-worker-status`.
- After every code change, review the complete task diff for correctness, regressions, security, and accidental unrelated edits; fix every issue found and run the relevant tests.
- When the reviewed change is complete, commit only the task-related files and push the current branch to `origin` immediately, without waiting for a separate request, unless the user explicitly says not to commit or push.

## Disk cleanup

- Before cleaning Content Fabric media, run `.venv/bin/python -I -B scripts/guard_unpublished_finals.py --apply`. Stop cleanup on errors. Recheck the database and paths immediately before deleting anything.
- Exclude every original final video of an unpublished run or language, its parent folders and `artifacts/protected_finals/`. Include old builds, drafts, runs without a project and files in publication folders. Preserve the only remaining delivery copy when a master is missing. A Telegram receipt, age, approval or scheduled post does not prove publication.
- Never remove a run or its records as part of disk cleanup if that would detach a protected final. Check the original files and admin choices again after cleanup.

## Audience-facing writing, every project and language

- Keep reference links and author credits internal. Never append “По мотивам ролика”, “Inspired by”, or equivalent credits to viewer copy in any language.
- Include a price per serving and its calculation in recipe content only when the user explicitly requests it. This applies to dialogue, on-screen text and descriptions in every language, including budget meals.
- For «Дисциплина», each platform description, including Instagram Trial, conveys the central idea in one short, natural sentence. Skip the scene recap, technical commentary, hashtags and extra lines. Read RU and EN independently before bot delivery or saving in admin. This does not shorten titles, dialogue or subtitles.

- Apply `app/writing_style.py` to new scripts, voiceovers, captions, posts and replies. Review meaning and speakability, not only forbidden punctuation or stock phrases.
- Establish who speaks, the concrete situation, what the character wants, the action and its consequence. Reject unexplained fragments such as “Сначала путался” or “Я уже немного другой” when the surrounding speech does not explain what happened.
- Keep one coherent point of view and natural connections. Do not assemble generic aphorisms, forced jokes or repeated abstract lessons. Never invent historical facts or quotations to make prose vivid.
- Read scripts as continuous spoken speech and check them against the storyboard. Editorial acceptance must name concrete defects and fixes; a checklist or prior approval is not evidence that a script sounds natural.
- Preserve the user's requested ending, factual constraints and approved wording unless the current task explicitly requests editing. Refer to Wikipedia:Signs_of_AI_writing as editorial guidance, not an authorship detector or promise of virality.

## Film and animation direction

- In vertical edits, including manual exports, follow the project title and subtitle layout from `app/post_production.py`. Use the default title margins of 5% above and 10% on each side and the word-synced subtitle anchor at 81% of frame height unless a specific approved layout applies. Check actual RU and EN frames for clipping, spacing, faces, hands and product visibility. Avoid overriding the margins with hardcoded ASS positions.
- For «Дисциплина» and «У бабушки дома», follow the [Veo budget and review rules](docs/shot_design/filmmaking_rules.md#экономия-veo). Before any Veo submission from Codex, including a retry or manual edit, check the episode's shared RU/EN plan with `scripts/check_veo_plan.py`. Keep the same attempt history across revisions. Resolve ambiguous submissions before repeating them. Plan one take per new shot and one reserve for the entire episode.
- Always use the active project's approved voice for each character. Before recording, dubbing or manually replacing a line, check the character's current voice ID for the mode and language, including project overrides. If the assignment is missing, check approved past episodes. Never substitute another voice without the user's explicit approval. Compare the finished audio with the project's voice reference in each language.
- For film, cartoon and video planning, prompts, edits and review, use `docs/shot_design/filmmaking_rules.md` together with the active project's approved brief. Use the matching Syntx example in `docs/shot_design/filmmaking.html`. Keep only the relevant directions in each generation request.
- For revisions to the Syntx guide, apply `docs/shot_design/filmmaking_reviewer.md`. Walk through both examples, fix reported issues and repeat the walkthrough. When a separate reviewer is requested, reuse the Codex chat identified there.
