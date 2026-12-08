# Changelog

Each release of biscuits, newest first. A release is the only thing that changes
the version, and every release goes to prod. See "Releases" in `README.md`.

## 0.11.1 (2026-12-08)

- **Everything that reaches OpenProject now goes through biscuits** (#3502).
  Assistants such as the Frank Lab bot and the biscuits agent can no longer bypass
  biscuits' write rules and write log by accident. Nothing changes in the app.

Behind the scenes:
- `biscuits mcp` no longer falls back to the direct server when only
  `OPENPROJECT_*` is set. It answers "not configured" and points to
  `biscuits mcp-direct`, which is still there as break glass.
- `biscuits agent` won't start without `[agent] mcp_url` and `mcp_token_file`, so
  agent sessions never use `mcp-direct`. This is checked at launch, so a config
  without them still loads for everything else.
- Frank Lab's pi runs `biscuits mcp` from a client install pinned to the latest
  release (`~/.local/share/biscuits-client`), not the dev install. The release
  routine updates it once prod is up.

## 0.11.0 (2026-12-07)

- **Biscuits keeps itself up to date** (#3473). You no longer need to remember
  to sync. An open biscuits tab checks OpenProject on its own every minute and a
  half while you're looking at it, when you come back to it, and a couple of
  seconds after you save a change. Each check fetches only what changed, so it
  takes about a second instead of up to half a minute. The sync button is still
  there for an immediate check. Once an hour biscuits also does a complete
  refresh, which catches tasks deleted in OpenProject.
- **Open a task as a full page** (#3467). The new expand button at the top of a
  task's panel opens it as a page that fills the screen, at its own address you
  can bookmark or share. The panel button on the page puts it back in the side
  panel, and the close button (or Esc) goes back to where you were. "Open in
  OpenProject" has moved to a small footer under the comment box, with the
  task's number and when it last changed, which also lifts the comment box off
  the bottom of the screen.

Behind the scenes:

- Full downloads from OpenProject now fetch their pages in parallel. In between,
  quick syncs ask only for tasks updated since the day before the last sync. If
  OpenProject ever refuses that filter, biscuits falls back to a full download.
- Each change to a person's cached copy gets a revision number, and the browser
  asks for changes since its revision (`GET /api/changes`). The cached copy is
  still a JSON file per account, now with its revisions; older files load and
  get a full refresh on the next sync.
- The task name box re-sizes when the panel's width changes, so it no longer
  leaves a gap under the title.

## 0.10.0 (2026-12-07)

- **Manage projects in biscuits** (#3469). Click the **+** next to "Projects" in
  the sidebar to create a new, blank project. You become its Project admin. Every
  project now has a **Settings** button, where you can change its name and
  description, add people or groups and choose their role, change someone's role,
  or take them out of the project. A project always keeps at least one Project
  admin. What you can do depends on your OpenProject permissions. Projects can't
  be deleted from biscuits, and archiving works as before.

Behind the scenes:

- Project and member changes go through the same write check and write log as
  every other change, with each person's own OpenProject key. Creating a project
  needs writes turned on for every project.
- Taking someone out of a project is the second kind of delete, after deleting a
  task. Bots and agents (MCP) have no project tools.

## 0.9.0 (2026-11-14)

- **Delete a task** (#3464). Open a task and click the trash can at the top of
  its panel, then confirm. This deletes it from OpenProject for good, with its
  comments and files, and it can't be undone. Tasks are deleted one at a time. A
  task with subtasks can't be deleted until its subtasks are deleted or moved,
  and sections can't be deleted. You need permission to delete tasks in that
  project.
- **See who created each task** (#3519). A project's list has a new "Created by"
  column, and each card on the board says who created it.

Behind the scenes:

- Deletes go through the same write check and write log as every other change.
  The MCP tools still can't delete anything, so bots and agents can't either.

## 0.8.0 (2026-11-13)

- **Change many tasks at once** (#3506). Tick the small square box on a task (or
  Ctrl/Cmd-click it, or Shift-click for a range) in a project list, the board or
  All tasks, then choose **Bulk edit**. You can set the status, assignee,
  priority, start and due dates, and section for all of them together. Fields
  the tasks don't share show "multiple values". Before anything is saved you see
  a summary of every change, and tasks that can't take a change are left out and
  listed. Undo puts them all back.
- **Move several tasks at once** (#3497). With tasks selected, drag any one of
  them to another section and they all move.
- **No more round "complete" circles** (#3506). They looked too much like the new
  select boxes. Mark a task complete by changing its Status, or with the Mark
  complete button in the task pane. Finished tasks are crossed out.

### Behind the scenes

- New `POST /api/wp/bulk` endpoint: each task goes through the usual write
  checks and the write log, up to 100 at a time, and one failure doesn't stop
  the rest.

## 0.7.0 (2026-11-13)

- **New tasks start today** (#3512). When you add a task or subtask, its start
  date is filled in with today's date, which you can change or clear. If the
  task's due date has already passed, the start date is set to the due date.

## 0.6.0 (2026-11-08)

- **Assistants and bots go through biscuits** (#3490, #3476). Programs such as the
  Mattermost assistant and agent sessions now reach OpenProject through biscuits
  instead of directly. Each one signs in as a biscuits account, so its changes
  follow biscuits' write settings, appear in the write log, and show who really
  made them. Only reachable from this machine and the tailnet for now.
- **Assistants know about sections and archived projects** (#3490): a new
  `list_sections` tool, the section a task is in, and archived projects left out
  of the project list.

Behind the scenes:

- `biscuits tokens add/list/revoke` makes API tokens for programs; `biscuits mcp`
  is now a small client for the server's `/mcp` endpoint, and the old direct
  server is `biscuits mcp-direct`, for emergencies. New `[mcp]` and `[agent]
  mcp_url`/`mcp_token_file` settings, and a new database table (#3490).
- The release steps no longer try the public health check, which is behind
  exe.dev's login (#3495).

## 0.5.0 (2026-11-08)

- **Pictures and files on tasks** (#3494). Pictures show as previews you can
  click to enlarge, and other files as downloads. Add them with "+ Add files", by
  dragging them onto a task, or by pasting a screenshot. Paste or drop one while
  writing a description or comment and it appears right there in the text. Up to
  10 MB each. You only see files you can already see in OpenProject.
- **The assistant can attach files too** (#3494): the MCP server has a new
  `add_attachment` tool, and `get_work_package` lists a task's attachments.

Behind the scenes:

- Releases are now tagged and deployed to prod with `deploy_release`, and the dev
  server shows how far it is past the last release (#3495).

Versions before 0.5.0 weren't tagged. The git history has their details.
