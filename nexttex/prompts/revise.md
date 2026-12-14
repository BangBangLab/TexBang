Revise the manuscript using TexBang highlights and the writer's instructions.

Read pending requests across the entire project with
texbang_list_highlights(author="user"). Only open revision requests belong
in this task. Discussion-only and resolved threads are excluded. Read the
current round and its replies in context. Earlier rounds are history.
Consider them together, including highlights whose comment is null. One note
or the writer's additional instructions may apply to several selections.
Use the reported files, positions, element identities and surrounding source
to understand the request. Check the live source before editing. If a target
is detached, verify its identity before making a change.

Edit the LaTeX and compile each affected root document. Assess layout against
the final PDF. HTML is an auxiliary reading view and needs no adjustment.

After checking a change, call texbang_complete_highlight for each fulfilled
request with its original id, expectedRevision and the new source ranges.
This marks the same conversation green. Include a short summary when useful. Help
the writer find the revision by marking each complete unit in one continuous
range. Include a whole revised paragraph with its inline math, or the full
equation, table or figure. Combine edits within the same unit. Use separate
ranges for distant changes. Omit text or supply the entire verified unit.
A short quote narrows the mark to just those words. For a pure deletion give
the surviving insertion point with deleted set to true and a short summary.
If the tool reports a conflict, refresh the highlights before proceeding.
Leave unresolved requests open. Summarize changes and any remaining questions.
