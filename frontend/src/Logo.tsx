/** TexBang brand mark: Layered Supernova Facet (flat color-block 2.5D).
 *
 *  Drawn in pure flat SVG polygons with zero gradients and zero blurry
 *  shadows. Two interlocking 4-point geometric burst stars (cardinal in
 *  `--pen`, diagonal in `--hint`) split into lit and shaded facets over
 *  solid offset 2.5D extrusion ledges, framed by orbiting diamond sparks
 *  and anchored by a chiseled TeX backslash at the core.
 *
 *  Every facet takes its fill from `.nx-logo-*` CSS rules in `styles.css`,
 *  derived from the active theme's `--pen`, `--hint`, `--warn` and
 *  `--surface`, so the mark adapts live to all 16 themes without repeating
 *  a single literal colour here.
 */
export default function Logo({ size = 20 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 48 48"
      role="img"
      aria-label="TexBang"
      className="nx-logo shrink-0"
    >
      {/* Back diagonal 4-point burst: 2.5D solid extrusion + lit/shaded facets */}
      <polygon
        points="9.5,9.5 24,14.5 38.5,9.5 33.5,24 38.5,38.5 24,33.5 9.5,38.5 14.5,24"
        className="nx-logo-hint-lip"
        transform="translate(1.2,2.8)"
      />
      <polygon
        points="9.5,9.5 24,14.5 38.5,9.5 33.5,24 38.5,38.5 24,33.5 9.5,38.5 14.5,24"
        className="nx-logo-hint-lo"
      />
      <polygon points="9.5,9.5 24,14.5 24,24 14.5,24" className="nx-logo-hint-hi" />
      <polygon points="38.5,9.5 24,14.5 24,24" className="nx-logo-hint-hi" />

      {/* Front cardinal 4-point supernova burst: 2.5D solid extrusion + 4-quadrant facets */}
      <polygon
        points="24,2.5 30.2,16.6 44.5,22.8 30.2,29 24,43.2 17.8,29 3.5,22.8 17.8,16.6"
        className="nx-logo-pen-lip"
        transform="translate(1.2,3.0)"
      />
      <polygon points="24,2.5 24,22.8 17.8,16.6" className="nx-logo-pen-hi" />
      <polygon points="3.5,22.8 24,22.8 17.8,16.6" className="nx-logo-pen-hi" />
      <polygon points="24,2.5 30.2,16.6 24,22.8" className="nx-logo-pen-mid" />
      <polygon points="30.2,16.6 44.5,22.8 24,22.8" className="nx-logo-pen-mid" />
      <polygon points="3.5,22.8 24,22.8 17.8,29" className="nx-logo-pen-mid" />
      <polygon points="17.8,29 24,22.8 24,43.2" className="nx-logo-pen-mid" />
      <polygon points="44.5,22.8 30.2,29 24,22.8" className="nx-logo-pen-lo" />
      <polygon points="30.2,29 24,43.2 24,22.8" className="nx-logo-pen-lo" />

      {/* Orbiting geometric 2.5D burst shards */}
      <polygon
        points="41.5,5.5 45,9 41.5,12.5 38,9"
        className="nx-logo-spark-lip"
        transform="translate(0.7,1.4)"
      />
      <polygon points="41.5,5.5 45,9 41.5,12.5 38,9" className="nx-logo-spark" />
      <polygon
        points="6.8,34 9.5,36.8 6.8,39.6 4.1,36.8"
        className="nx-logo-spark-lip"
        transform="translate(0.6,1.2)"
      />
      <polygon points="6.8,34 9.5,36.8 6.8,39.6 4.1,36.8" className="nx-logo-spark" />
      <rect
        x="6.6"
        y="7.4"
        width="3.6"
        height="3.6"
        rx="0.8"
        className="nx-logo-spark"
        transform="rotate(45 8.4 9.2)"
      />

      {/* Chiseled flat-facet 2.5D TeX backslash core */}
      <polygon
        points="16.8,13.2 21.8,11.8 31.4,32.2 26.4,33.6"
        className="nx-logo-pen-lip"
        transform="translate(1.2,2.2)"
      />
      <polygon
        points="16.8,13.2 21.8,11.8 31.4,32.2 26.4,33.6"
        className="nx-logo-slash-side"
      />
      <polygon
        points="16.8,13.2 21.8,11.8 26.8,22.5 21.8,23.9"
        className="nx-logo-slash-top"
      />
    </svg>
  );
}
