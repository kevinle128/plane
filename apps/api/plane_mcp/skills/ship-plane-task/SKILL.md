---
name: ship-plane-task
description: Ship the work of this pane's Plane task. Run the tests, commit, push the branch <type>/<KEY>-<slug>, and open a PR or MR whose title starts with the task key and whose body links the task. Use when the user asks to ship, to open a PR or MR, or to create the branch for a Plane task.
---

# Ship a Plane task

Do the steps in order. Stop and report when a step fails for a reason you cannot fix inside this task.

## 1. Find the task

- The pane task is in this conversation. When the user attached the task, Paseo put the task key (for example
  `NT-42`), the workspace slug and the task link in the first turn.
- If you cannot find them, ask the user for the task key and the workspace.
- Call `get_plane_task` with the key and the workspace slug. Read the title, the labels, "Done means",
  "Verification" and "Constraints". If the task is not found, stop and tell the user.

## 2. Check the repository

- Run `git status` and `git branch --show-current`.
- The target branch is the branch named in the task's Constraints (for example `dev`). If none is named, use the
  remote default branch (`git symbolic-ref --short refs/remotes/origin/HEAD`).
- Ship only the changes of this task. Leave unrelated changed files alone and tell the user about them.
- If there is nothing to ship (no changes and no commits ahead of the target), stop and say so.

## 3. Test

- Find the test commands in the repository's `AGENTS.md`, `CLAUDE.md`, README or CI configuration.
- Run the tests for the changed code first. Then run the checks named in the task's Verification section.
- If a test fails because of this change, fix it and run the tests again. If it fails for another reason, stop
  and report the output. Never skip or weaken a test to make it pass.

## 4. Branch

- The name is `<type>/<KEY>-<slug>`.
  - `<type>` comes from the task's type label: `bug` gives `fix`, `feature` gives `feat`, `chore` gives `chore`
    and `docs` gives `docs`. If the task has none of these labels, use `feat`.
  - Write `<KEY>` exactly as Plane shows it (`NT-42`).
  - `<slug>` is three to six words of the title in lower-case ASCII, joined by `-`, at most 40 characters.
  - Example for a bug: `fix/NT-42-fix-wallet-topup-rounding`.
- If the current branch already has the form `<type>/<KEY>-<slug>` for this key, keep it.
- Otherwise create the branch from the current HEAD: `git switch -c <name>`.

## 5. Commit

- Stage only the files of this task.
- Follow the repository's commit rules. If it has none, use Conventional Commits (`fix: …`, `feat: …`).
- Do not name tools, agents or AI in the message.

## 6. Push

- `git push -u origin <branch>`. Never force-push. If the push is rejected, stop and report.

## 7. Open the PR or MR

- Pick the tool from the remote host: `gh pr create` for GitHub; `glab mr create` (or the GitLab MCP when it is
  connected) for GitLab. If neither works, give the user the title and body to paste.
- Title: `<KEY> <summary>`, for example `NT-42 Fix wallet top-up rounding`. The title must start with the key.
- Body:

  ```
  Plane: [<KEY>](<task link>)

  ## Summary
  <what changed and why>

  ## Tests
  <commands run and their result>

  ## Done means
  <the checklist from the task, with the finished items checked>
  ```

- Target: the branch from step 2. Open it ready for review. Open it as a draft only when the task's Constraints
  ask for a draft.
- If a PR or MR already exists for this branch, push only and report its link.

## 8. Report

Tell the user the branch, the commit, the PR or MR link and the test result. Do not change the task state in
Plane.
