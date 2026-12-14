---
name: new-plane-module
description: Create or update a Plane module with one task per phase of a large feature. Use when the user asks to put a roadmap or a feature with phases in Plane.
---

# New Plane module

1. **Read the project structure first.**
   Follow steps 1 and 2 of [New Plane task](skill://new-plane-task/SKILL.md) to find the current remote, the submodule paths and remotes, and their Plane projects.
   Use the same rules to select the project and identify a single-module or multi-module project.
   Call `list_plane_modules` for the selected project.
   If `modules_enabled` is false, stop and say "Ask a Plane admin to enable modules".
   An empty module list in an enabled project is valid.
2. **Select the source.**
   List `plans/*/roadmap.md` in the current repository.
   Use the roadmap the user names.
   If there are several and the user did not name one, list the paths and ask which one to use.
   Read the selected roadmap and its phase files.
   If there is no roadmap, ask for the goal, non-goals, done criteria, and phases.
   For each phase, get its title, goal, done criteria, submodules, and dependencies.
3. **Find the module and match its tasks.**
   One roadmap maps to one Plane module.
   Use the Plane module URL in the roadmap header first.
   If there is no URL, use the module the user names or find it by exact name in `list_plane_modules`.
   Use `get_plane_module` to read the module and its tasks.
   Check the roadmap path in the module description before you use a name match.
   If the URL, name, or roadmap path conflicts, stop and ask which module to use.
   Match a phase only to a top-level task in this module with the same `phase` number.
   Match each sub-task in the module by its parent task ID and repository.
   Use the repository name that Plane returns for the submodule remote.
   Stop all writes and ask if any match is ambiguous, including duplicate phase numbers or two sub-tasks with the same parent and repository.
   Keep published phase numbers.
   If a new phase between P3 and P4 would change a published number, stop and ask for a number.
4. **Draft the module and tasks.**
   For a new module, use Planned and the current user as lead unless the user gives another lead.
   Include Goal, Non-goals, Done criteria, and links in the module description.
   Include the repository-relative roadmap path and links to relevant mockups and decisions if they exist.
   Give each phase parent a title in the form `P<N> · <phase title>`.
   Use task type `feature` unless the user gives another type.
   For a multi-module project, give each changed submodule one sub-task with the title `P<N> · <submodule>: <work>` and the submodule remote as its repository.
   For a single-module project, set the repository of each phase task to the current remote and use no sub-tasks.
   Use the Description section of [New Plane task](skill://new-plane-task/SKILL.md) for each task in the current or next phase.
   If the client cannot open the link, call `get_skill` with `name` set to `new-plane-task`.
   For later phases, use a short Goal and Done means, then add "Refine with new-plane-task before starting".
   Set each phase after the first to be blocked by the previous phase unless the roadmap gives a different order.
   Leave all tasks unassigned.
5. **Ask once for missing details.**
   Ask for the lead, start date, target date, the phase that needs full descriptions, and any unclear submodule choices that affect the draft.
   Give a suggested answer for each open item.
   If the answer affects an existing match, check the match again before the preview.
6. **Preview and wait for approval.**
   Show the module, phase tasks, sub-tasks, repositories, and blocked-by links.
   Remove credentials from all displayed remotes.
   For an existing module, compare the proposed titles and descriptions with the stored titles and rendered descriptions.
   Keep stored wording and detail when the source and the requested level of detail are the same.
   Show only new tasks, changed titles or descriptions, added or stale blockers for phase tasks, and phases removed from the roadmap.
   Ask whether to cancel or keep each removed phase.
   Show each stale blocker as "remove by hand in Plane".
   If a roadmap header needs a module link, show that edit too.
   If nothing changed, show an empty diff and write nothing.
   For changes, wait for "yes".
7. **Apply the approved changes.**
   Use `create_plane_module` for a new module.
   Make each new phase task with `create_plane_task` and set `external_id` to `<module-id>:P<N>`.
   Make each new sub-task with the same tool, set `parent_key` to the phase task key, and set `external_id` to `<module-id>:P<N>:<submodule path>`.
   Give `module_id` in each create call so every new task joins the module.
   If a task was created but the module assignment failed, retry with the same external ID and module ID.
   Use `update_plane_task` for approved title and description changes and set `state_group` to `cancelled` only for an approved cancellation.
   Skip this state change if the task is already in the cancelled group.
   If Plane reports zero or several Cancelled states, show the choices and ask the user to make the change in Plane.
   After the tasks exist, add only missing dependencies with `add_plane_task_relation`.
   Pass the blocked task as `task_id` and the blocker as `related_task_id`.
   Never delete a module, task, or relation.
8. **Link and report.**
   If there is a roadmap, put the confirmed Plane module URL in its header.
   Keep task and phase status in Plane.
   Report the module link, task keys and links, and any warnings or blockers that need manual work.
