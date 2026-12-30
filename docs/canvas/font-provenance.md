# Sarratum fonts for Automation Rig
> Historical provenance from the v1 font package; this bundle includes selected font binaries and the Inter licence, not all files listed below.
> Historical original font-package README for provenance. The current design-system ZIP includes WOFF2 faces, Inter and selected QA evidence only, not every historical file described here. Use the current package README and tokens for Delivery Intelligence roles.

Approved visual review build, 24 December 2026. This is an integration candidate, not a claim of production certification or legal clearance.

## Contents

- `fonts/`: nine TTF and corresponding WOFF2 font files.
- `sarratum-fonts.css`: web declarations, typography variables and utility classes.
- `examples/integration.html`: practical web usage and editable example.
- `examples/approved-review.html`: self-contained version of the approved family review.
- `qa/package-checks.json` and `qa/punctuation-scope.json`: local verification evidence.
- `sources/punctuation-study-build.py`: historical scoped build script for the punctuation revision. This is provenance, not a self-contained rebuild: its earlier input font binaries and preceding build sources are not all bundled.

## Integration

1. Copy this folder (or `fonts/` and `sarratum-fonts.css` together) into the dashboard's static assets directory, e.g. `static/sarratum/`. Preserve the relative location of the CSS and fonts.
2. Load the stylesheet using your application's existing static path convention, e.g. `<link rel="stylesheet" href="/static/sarratum/sarratum-fonts.css">`. This URL is an example; do not assume the dashboard already serves this path.
3. Set interface copy to `var(--font-sarratum-ui)`, data to `var(--font-sarratum-data)`, and main headings to `var(--font-sarratum-title)`. The included example shows other roles.
4. Apply `.sarratum-calligraphic` to an expressive title to enable contextual forms and the approved Regal Z (`ss01`). Use `.sarratum-calligraphic-compact` for the earlier Z. The alternate depends on application OpenType support.
5. Avoid synthetic weights or italics; these are regular static files, not variable families or a complete weight range. Supply an actual alternate font or fallback for bold and italic if required.
6. Serve the example through the same static server and test on the Rig's intended browsers and operating systems. This package does not change the Rig or enable any dashboard functionality.

## Roles and provenance

| CSS variable | Face |
| --- | --- |
| `--font-sarratum-title` | Regalia Monumental |
| `--font-sarratum-calligraphic` | Regalia Calligraphique, with optional Regal Z |
| `--font-sarratum-ceremonial` | Regalia Imperialis |
| `--font-sarratum-computational` | Regalia Parametrica |
| `--font-sarratum-editorial` | Forma |
| `--font-sarratum-ui` | Ratio |
| `--font-sarratum-data` | Nexus |
| `--font-sarratum-handwritten` | Manus, inclined study |
| `--font-sarratum-brush` | Manus Calligraphique, more-flourished study |

All nine faces use the hollow period and comma approved in the punctuation review. Their digit zero retains the earlier slash. The signed-off preview used the v0.5.3 evaluation collection, the Regal Z study, the inclined Manus and more-flourished Manus Calligraphique studies, then added the punctuation changes. These same review binaries were used here.

## Verification and limitations

Local checks: each TTF and WOFF2 pair has identical outlines, metrics and character mappings; printable ASCII is mapped; comma and period have two contours; a sample rasterizes; TTF checksums and font vertical bounds pass. The approved Regal Z changes rendering when ss01 is selected in the local HarfBuzz/FreeType-based renderer. The punctuation-scope evidence records preservation of other glyphs, layout tables and advances.

The more-flourished Manus Calligraphique remains an experimental design: its capital flourishes need spacing and shaping refinement. The hollow counters can disappear at small sizes, particularly in UI text and numerical data. Validate legibility and spacing at actual display sizes, browser zoom, on desktop and mobile, and on light/dark backgrounds before production. Decorative script should not be used for dense data, status, or accessibility-critical text. Check clipping and wrapping of large swashes. Cross-platform rendering, comprehensive linguistic coverage, performance, and independent IP/legal clearance are not certified.

Manus variants retain internal naming inherited from their study builds; use the CSS family names above for web integration. This package does not establish ownership or a licence for third-party assets used as earlier design references.
