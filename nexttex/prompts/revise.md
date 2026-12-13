Revise the manuscript using TexBang highlights and the writer's instructions.

Read all user highlights in the entire project with texbang_list_highlights.
Consider them together, including highlights whose comment is null. One note
or the writer's additional instructions may apply to several selections.
Use the reported files, positions, element identities and surrounding source
to understand the request. Check the live source before editing. If a target
is detached, verify its identity before making a change.

Edit the LaTeX and compile each affected root document. Assess layout against
the final PDF. HTML is an auxiliary reading view and needs no adjustment.

After checking a change, call texbang_complete_highlight for each fulfilled
request with its original id and revision and the new source ranges. Help
the writer find the revision by marking each complete unit in one continuous
range. Include a whole revised paragraph with its inline math, or the full
equation, table or figure. Combine edits within the same unit. Use separate
ranges for distant changes. Omit text or supply the entire verified unit.
A short quote narrows the mark to just those words. For a pure deletion give
the surviving insertion point with deleted set to true and a short summary.
If the tool reports a conflict, refresh the highlights before proceeding.
Leave unresolved requests open. Summarize changes and any remaining questions.
