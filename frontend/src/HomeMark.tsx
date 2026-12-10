/** Flat colour-block 2.5D house mark placed beside the TexBang logo in the
 *  workspace header to return to the Projects home screen.
 *
 *  Drawn in pure flat SVG polygons with zero gradients and zero blurry
 *  shadows. Every facet reads CSS classes driven by the active theme's
 *  `--pen`, `--hint`, `--warn`, `--surface`, `--tint-c` and `--edge` tokens
 *  so the icon recolours live across all 16 themes.
 */
export default function HomeMark({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 48 48"
      aria-hidden="true"
      className="nx-home-mark shrink-0"
    >
      {/* 2.5D ground plinth ledge */}
      <polygon points="8,41 36,41 42,44 13,44" className="nx-home-ledge" />

      {/* Back-right chimney in secondary theme accent (--hint) */}
      <polygon points="35.5,10 39,12 39,22 35.5,22" className="nx-logo-hint-lip" />
      <polygon points="30.5,10 35.5,10 35.5,22 30.5,22" className="nx-logo-hint-lo" />
      <polygon points="29.5,8.5 36.2,8.5 39,10.5 32.3,10.5" className="nx-logo-hint-hi" />

      {/* 2.5D right side wall extrusion */}
      <polygon points="35,21 41.5,24.2 41.5,41 35,41" className="nx-home-wall-side" />

      {/* Crisp front facade wall */}
      <polygon points="9,21 22,10.5 35,21 35,41 9,41" className="nx-home-wall-front" />

      {/* Pitched 2.5D roof: extruded thick side + lit left slope + shaded right slope */}
      <polygon points="22,6.5 42.5,22.5 39.2,25.2 22,12" className="nx-logo-pen-lip" />
      <polygon points="22,6.5 5.2,21.2 8.2,24 22,12" className="nx-logo-pen-hi" />
      <polygon points="22,6.5 38.8,21.2 35.8,24 22,12" className="nx-logo-pen-mid" />
      <polygon points="22,12 35.8,24 35,24.8 22,14.2 9,24.8 8.2,24" className="nx-logo-pen-lip" />

      {/* Door in secondary accent (--hint) with recessed jamb */}
      <rect x="13.5" y="27" width="8.5" height="14" rx="1.4" className="nx-logo-hint-lo" />
      <polygon points="13.5,27 16,27 16,41 13.5,41" className="nx-logo-hint-lip" />
      <circle cx="19.8" cy="34.2" r="1.15" className="nx-logo-spark" />

      {/* Sunlit window framed in primary accent */}
      <rect x="25.2" y="25.5" width="7" height="7" rx="1.2" className="nx-home-window-frame" />
      <rect x="26.5" y="26.8" width="4.4" height="4.4" rx="0.5" className="nx-logo-spark" />
    </svg>
  );
}
