---
name: organize_files
description: Inspect incoming documents, choose a folder structure, resolve ambiguities, move input → data, and update the catalog.
---

# Skill: organize_files

## When to use
When the user asks to look at `workspace/input/`, propose a structure, organize documents by
topic, or move files between `data/` folders.

## Procedure

1. **Inspect.** Call `ls("input")`. If there are subfolders, walk through them.
   For each file, read the start (`head`) or the whole file (`read`).
2. **Classify by content.** Determine the document's topic from its text, not just its name.
   Group documents into ≥2–3 topic folders with short Latin names (for example `search`,
   `indexes`, `projects`, `meetings`).
3. **Ambiguity.** If a document fits several topics, pick the most pronounced one and explain
   the choice to the user. If it is unclear, ask, but never leave a file unprocessed silently.
4. **Empty file.** Keep it in the catalog with status `empty`, do not move it to a topic
   folder if it carries no content; explain this to the user.
5. **Move.** For each document call `move(source, destination)`, where `source` is the current
   path in `input/` and `destination` is `data/<topic>/<name>`. Never silently overwrite
   existing files: on a conflict, propose a new name.
6. **Update the catalog.** After a move, update `workspace/catalog.json`: `document_id` and
   `content_hash` stay, `current_path` changes to the new one.
7. **Report.** List which files moved where, which topics you identified, and what stayed
   ambiguous.

## Rules
- Work only inside `workspace/`; `..` and symlink escapes are forbidden.
- Copying through `write` does NOT replace a move.
- New files the user adds during a session are found by re-running `ls`; process only those,
  leaving already organized files alone.
