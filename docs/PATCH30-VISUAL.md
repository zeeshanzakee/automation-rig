# Optional Sarratum visual review

Use the same structured project brief as [project planning](PATCH30-PROJECTS.md). The visual sidecar operates on supplied evidence and trusted local design references. It invokes no image provider, issues no permission or approval and never replaces a reference image.

## Propose one reviewable screen state

```sh
python -m engine.visual_brief < docs/visual-brief-example.json
python -m pytest -q tests/test_visual_brief.py
```

The example has two keys. `document` is an ordinary project brief. `visual` selects one requirement, audience, goal, screen, state, theme and the elements to compare. Omit `visual` to skip visual work. The example's test names describe intended project checks. They are distinct from the equipment browser trial.

The `project-visual-v1` contract binds the exact project digest, workspace, story, criterion IDs, visual scope, Sarratum profile and design-token versions and hashes. Review each screen and state separately. Choose `existing` to preserve the application's language, as the equipment trial does. Choose `nocturnal` or `luminous` for explicit Sarratum direction and exact solid palette membership. Novel colours or unresolved contrast require review. The dashboard's normative creative baseline does not automatically grant approval for another application.

Name every element with a stable ID, role, accessible name and focus order. Non-interactive elements have order zero. Interactive controls use consecutive positive positions within the chosen set. Select distinct functional rectangles without intentional overlap. This profile requires solid foreground and background colours, at least 4.5 to 1 text contrast, visible focus and targets at least 24 CSS pixels in both dimensions. It also detects hidden content, page overflow, clipping outside the viewport, missing controls and overlaps. These checks alone cannot establish WCAG compliance.

## Capture a disposable booking agenda

Use the existing Playwright environment and its approved Chromium binary. Set `CHROMIUM_PATH` if the executable is outside Playwright's installation. From the checkout root run

```sh
evidence="$(mktemp -d)"
python scripts/verify-equipment.py --visual "$evidence/agenda"
python -m engine.visual_brief < "$evidence/agenda/observation.json"
```

The capture command requires a new destination. It runs the local equipment fixture, takes an empty agenda screenshot at 1280 × 1800 CSS pixels and tabs through the day selector button, equipment and borrower inputs, and Reserve. The normal booking, overlap, print and responsive checks also run. The folder contains `agenda.png`, the exact `observation.json`, `sources.json` and `visual-report.json`. Keep the folder private. No existing project or personal booking data is needed.

The final review command intentionally exits 2 when the approved reference is missing. Check `issues` and `golden_status` even when the booking trial succeeds. A pending reference must stay pending. Never use an unreviewed capture to promote itself.

## Compare with an independently reviewed reference

Use the observation file as the format for other controlled captures. Supply the independently expected current source digest in `source_sha256`. The capture must contain that same value and the expected contract hash. Bind the environment to the exact platform, browser version, language, font fingerprint, reduced motion and viewport at scale 1. Supply `rgb_zlib` as base64 of zlib-compressed row-major RGB bytes with no alpha or padding. The visual CLI accepts at most 36 MiB of UTF-8 JSON, four million pixels per image and 64 elements. Decoder limits are enforced before comparison.

For a previously approved golden, add its original `observed` object under `golden` and its separate `approval_ref` at the top level of a new request. The older source may differ. Both captures must have the same contract and environment. The read-only trusted ApprovalStore must already contain an unexpired, exact human review under `workflow_continuation`, principal `design`, action `design.approve_golden`, matching the resource and fingerprints shown in the reference's `candidate_review_request`. This is an evidence lookup only. No approval issuer or live approval workflow is added. An inline approval flag has no authority.

`comparison_matched` requires exact geometry, style, focus order, visibility and every decoded RGB pixel. Geometry and pixel tolerances are fixed at zero. A changed golden cannot reuse a prior approval. Missing or mismatched evidence, validation errors and differences return exit code 2. No result authenticates a supplied capture, verifies a provider, changes project status or approves a release.

## Remaining assurance

RIG-0005.39 AC1 checks the existing optional agent and eight selected skills. AC2 adds project-specific deterministic comparison, with partial coverage of SARR-AC-04, 05, 15 and 23. The font fingerprint in the fixture samples rendered text widths. It cannot establish installed font provenance. The capture covers four controls in one state. Complete browser and device coverage, assistive-technology review, additional states and artistic judgement still require separate evidence. AC3 remains open for authorised multimodal qualification, Noah's trusted capture provenance and Solomon's independent decision.
