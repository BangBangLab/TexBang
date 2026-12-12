// Runtime binding for moderncv in latexml_oxide HTML preview builds.
LoadClass("article");
RequirePackage("hyperref");

DefMacro("\\moderncvstyle[]{}", "");
DefMacro("\\moderncvcolor{}", "");
DefMacro("\\moderncvicons{}", "");
DefMacro("\\moderncvtheme[]{}", "");
DefMacro("\\moderncvbody{}", "");
DefMacro("\\moderncvhead{}", "");
DefMacro("\\moderncvfoot{}", "");
DefMacro("\\nopagenumbers", "");
DefMacro("\\photo[]{}{}", "");
DefMacro("\\social[]{}{}", "");

DefMacro("\\lx@cv@first", "");
DefMacro("\\lx@cv@last", "");
DefMacro("\\lx@cv@title", "");
DefMacro("\\lx@cv@addr", "");
DefMacro("\\lx@cv@phone", "");
DefMacro("\\lx@cv@email", "");
DefMacro("\\lx@cv@web", "");
DefMacro("\\lx@cv@extra", "");
DefMacro("\\lx@cv@quote", "");

DefMacro("\\name{}{}", "\\def\\lx@cv@first{#1}\\def\\lx@cv@last{#2}");
DefMacro("\\firstname{}", "\\def\\lx@cv@first{#1}");
DefMacro("\\familyname{}", "\\def\\lx@cv@last{#1}");
DefMacro("\\title{}", "\\def\\lx@cv@title{#1}");
DefMacro("\\address{}{}{}", "\\def\\lx@cv@addr{#1, #2, #3}");
DefMacro("\\phone[]{}", "\\def\\lx@cv@phone{#2}");
DefMacro("\\mobile{}", "\\def\\lx@cv@phone{#1}");
DefMacro("\\email{}", "\\def\\lx@cv@email{#1}");
DefMacro("\\homepage{}", "\\def\\lx@cv@web{#1}");
DefMacro("\\extrainfo{}", "\\def\\lx@cv@extra{#1}");
DefMacro("\\quote{}", "\\def\\lx@cv@quote{#1}");

DefMacro(
    "\\makecvtitle",
    "\\setcounter{secnumdepth}{0}"
    + "\\begin{center}"
    + "{\\LARGE\\bfseries \\lx@cv@first\\ \\lx@cv@last}\\par"
    + "\\ifx\\lx@cv@title\\@empty\\else\\medskip{\\large\\itshape \\lx@cv@title}\\par\\fi"
    + "\\medskip{\\small"
    + "\\ifx\\lx@cv@addr\\@empty\\else \\lx@cv@addr\\fi"
    + "\\ifx\\lx@cv@phone\\@empty\\else\\quad \\lx@cv@phone\\fi"
    + "\\ifx\\lx@cv@email\\@empty\\else\\quad \\href{mailto:\\lx@cv@email}{\\lx@cv@email}\\fi"
    + "\\ifx\\lx@cv@web\\@empty\\else\\quad \\url{\\lx@cv@web}\\fi"
    + "\\ifx\\lx@cv@extra\\@empty\\else\\quad \\lx@cv@extra\\fi"
    + "}\\par"
    + "\\ifx\\lx@cv@quote\\@empty\\else\\medskip{\\itshape \\lx@cv@quote}\\par\\fi"
    + "\\end{center}\\bigskip"
);

DefConstructor(
    "\\cventry[]{}{}{}{}{}{}",
    "<ltx:para class='ltx_cv_entry'>"
    + "<ltx:block class='ltx_cv_entry_date'>#2</ltx:block>"
    + "<ltx:block class='ltx_cv_entry_content'>"
    + "<ltx:p><ltx:text class='ltx_font_bold'>#3</ltx:text>"
    + "?#4(<ltx:text>, </ltx:text><ltx:text class='ltx_font_italic'>#4</ltx:text>)()"
    + "?#5(<ltx:text>, #5</ltx:text>)()"
    + "?#6(<ltx:text>, </ltx:text><ltx:text class='ltx_font_italic'>#6</ltx:text>)()"
    + "</ltx:p>"
    + "?#7(<ltx:p class='ltx_cv_entry_desc'>#7</ltx:p>)()"
    + "</ltx:block></ltx:para>"
);

DefConstructor(
    "\\cvitem[]{}{}",
    "<ltx:para class='ltx_cv_item'>"
    + "<ltx:block class='ltx_cv_item_label'>#2</ltx:block>"
    + "<ltx:block class='ltx_cv_item_content'>#3</ltx:block>"
    + "</ltx:para>"
);

DefConstructor(
    "\\cvdoubleitem[]{}{}{}{}",
    "<ltx:para class='ltx_cv_item'>"
    + "<ltx:block class='ltx_cv_item_label'>#2</ltx:block>"
    + "<ltx:block class='ltx_cv_item_content'>#3; <ltx:text class='ltx_font_bold'>#4</ltx:text>: #5</ltx:block>"
    + "</ltx:para>"
);

DefConstructor(
    "\\cvlistitem[]{}",
    "<ltx:para class='ltx_cv_item'>"
    + "<ltx:block class='ltx_cv_item_label'></ltx:block>"
    + "<ltx:block class='ltx_cv_item_content'>• #2</ltx:block>"
    + "</ltx:para>"
);

DefConstructor(
    "\\cvitemwithcomment[]{}{}{}",
    "<ltx:para class='ltx_cv_item'>"
    + "<ltx:block class='ltx_cv_item_label'>#2</ltx:block>"
    + "<ltx:block class='ltx_cv_item_content'>#3 (<ltx:text class='ltx_font_italic'>#4</ltx:text>)</ltx:block>"
    + "</ltx:para>"
);

DefMacro("\\cvlanguage{}{}{}", "\\cvitemwithcomment{#1}{#2}{#3}");
