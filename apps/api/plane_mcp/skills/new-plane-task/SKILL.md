---
name: new-plane-task
description: Create a Plane task that another agent can pick up and finish without asking questions. Use when the user asks to create, write or file a Plane task for the current repository.
---

# New Plane task

A good task is short, self-contained, has one outcome, a testable "Done means", and states its edge cases.
Create the task only after the user confirms the preview.

Tools (Plane MCP): `search_plane_tasks`, `list_plane_modules`, `create_plane_task`, `get_plane_task`.

## Steps

1. **Find the project.** Run `git remote get-url origin` in the current repository. Call `search_plane_tasks`
   with `remote` set to that URL and an empty `query`. Read `projects` in the result.
   - No project: stop. Tell the user: "Ask a Plane admin to add this repository to a project."
   - The tool asks the user to sign in to Plane: stop, and show that text to the user.
   - One project: use it. More than one: ask in step 3.
   **Master repository or single repository.** Decide from the situation, not by default:
   - No `.gitmodules` file in the repository: it is a single-repository project. Every task uses the current
     repository. Skip every submodule rule below.
   - A `.gitmodules` file exists: run `git config -f .gitmodules --get-regexp '^submodule\..*\.(path|url)$'` to list
     each submodule's path and remote, and look each remote up with `search_plane_tasks` (`remote` set to it).
     When one or more submodules belong to the chosen project, this is a master repository: plans are made here
     and each task belongs to one submodule. Name the submodules that are missing from that project to the user:
     "Ask a Plane admin to add these repositories to the project." When no submodule belongs to the project,
     treat it as a single-repository project and skip the submodule rules.
   Then call `list_plane_modules` for the chosen project (when there is more than one project, after the user
   picks one in step 3). If `modules_enabled` is false or `modules` is empty, the task gets no module: skip
   every module rule below. Otherwise find the module in step 3.
2. **Draft.** Build a first draft from what the user wrote, the current chat, and a quick read-only look at the
   repository. Do not change files. Put real file and module names in Context.
3. **Ask once for the gaps.** In one message, ask only for the required parts that are still missing or unclear:
   Goal, Scope, Done means, Verification, and the project when there is more than one. Give a suggested answer
   for each, so that the user can reply "ok". Ask about edge cases that are not stated.
   When the project has modules, the same message covers the module. Propose one from the context: the module of
   the task already linked to this conversation (call `get_plane_task` and read `modules`), or the module whose
   name or description matches the request. Ask the user to confirm it. If nothing matches, list the modules
   (name and short description) and ask the user to choose one, or "no module". Never pick a module without
   the user's confirmation.
4. **Readiness check.** Change the draft until all of these are true:
   - A new agent needs nothing from this chat to do the task.
   - The task has one outcome.
   - It fits one MR per repository. If it does not, propose a split into separate tasks and ask. In a master
     repository, propose one task per submodule the plan changes.
   - Each task has its repository: the current repository, or in a master repository the submodule whose files
     the task changes (by path). If that is unclear, ask the user to pick a submodule, or no repository.
   - Every "Done means" item can be tested.
   - No vague words ("improve", "handle properly") unless the text says what they mean.
5. **Duplicate check.** Call `search_plane_tasks` with the chosen `workspace_slug` and `project_id` and a few
   words of the title. If an open task looks the same, show its key and title and ask whether to continue.
6. **Preview.** Show the project, repository (remove any credentials from the displayed remote), module (or "no module"), title, type, priority, and description.
   Wait for "yes".
7. **Create.** Call `create_plane_task` with `repository` set to the task's repository: the output of
   `git remote get-url origin` from step 1, or in a master repository the chosen submodule's remote URL.
   Create the tasks one by one after the user confirms all of them.
   Set `module_id` to the chosen module if there is one.
   Tell the user the key, the link, and any warnings.

## Fields

| Field | Rule |
|---|---|
| Title | Verb + object, at most 80 characters. Example: "Fix wallet top-up rounding". |
| Type | `bug`, `feature`, `chore` or `docs`. |
| Priority | `urgent`, `high`, `medium`, `low` or `none`. Default `none`. |
| Assignee | Do not set one. The person who picks the task in Paseo does the work. |
| Module | Only when the project has modules. The module the user confirmed, or none. |
| Parent, target date | Only when the user gives them. |

## Description

Markdown, with these headings in this order. Keep the headings in English; the text under them can be in
Vietnamese. Leave out an optional section when it is empty.

- `## Goal` (required): what must be true at the end, and why, in one to three sentences. For a bug, add the
  current behavior and the expected behavior.
- `## Context` (required): what the agent must know that is not in the code: the repositories likely to change,
  the main files or modules, earlier decisions, who asked.
- `## Scope` (required): `In:` and `Out:` as two short lists.
- `## Done means` (required): a checklist (`- [ ]`). Each item can be tested. Include the edge cases, and at least
  one "must not" item when there is a risk (data loss, breaking an API, touching production).
- `## Verification` (required): the tests to add or run, the manual steps, and the proof to attach to the MR.
- `## Steps` (optional): only when the user already knows them. Leave the section out rather than guess.
- `## References` (optional): plans, specs, mockups, docs, other Plane tasks, MRs, Graylog queries, earlier
  Agent-Memory sessions.
- `## Constraints` (optional): no production access, a feature flag, backward compatibility, a deadline, the
  target branch (for example `dev`).

Example:

```
## Goal
A top-up of 10.5 credits must give 11 credits, not 10. Users lose credit on every half value.

## Context
Repos: vtc/core-services/x10.fun.wallet-service. Rounding is in the top-up handler
(src/topup/handler.go, roundAmount). Reported by CS on 2026-12-13.

## Scope
In: rounding of top-up amounts.
Out: withdraw, bonus, currency conversion.

## Done means
- [ ] 10.5 -> 11, 10.4 -> 10, 0.5 -> 1, 0 -> 0.
- [ ] Negative amounts are still rejected (unchanged).
- [ ] Must not change stored balances of past top-ups.

## Verification
Unit tests for roundAmount with the values above; existing wallet tests pass.

## References
Plane NT-12 (earlier rounding change). Graylog stream wallet-service, query "topup amount".

## Constraints
Target branch dev. No production data access.
```
