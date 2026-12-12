\NeedsTeXFormat{LaTeX2e}
\ProvidesClass{ctexbook}[OmniTex HTML book]
\DeclareOption*{}
\ProcessOptions\relax
\LoadClass{book}
\RequirePackage{omnitex-ctex-web}
\providecommand{\chaptername}{}
\renewcommand{\chaptername}{}
\renewcommand{\thechapter}{第\arabic{chapter}章}
\renewcommand{\thesection}{\arabic{chapter}.\arabic{section}}
\renewcommand{\thefigure}{\arabic{chapter}.\arabic{figure}}
\renewcommand{\thetable}{\arabic{chapter}.\arabic{table}}
\renewcommand{\theequation}{\arabic{chapter}.\arabic{equation}}
\endinput
