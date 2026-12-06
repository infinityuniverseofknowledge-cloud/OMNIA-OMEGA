# Validation record — 2026-12-05

This isolated demo includes local memory, tasks, experiments, bounded exact arithmetic and snapshots. It does not include a language model, model weights or inference. The generation endpoint validates input and returns 503.

## Correction of prior publication

The previous branch commit `2da85afb` included a `server.py` that imported an absent `inference.py`; a clean checkout failed to start. The earlier 9-test claim referred to a different local configuration and did not validate that published tree. This revision removes the unavailable inference dependency and preserves the separate local model experiment unchanged.

## Reproduced checks

Run `python3 -B -m unittest -v test_demo.py` from this folder. On 2026-12-05, 10 tests passed in a clean copy without `inference.py`, including HTTP routes for both new pages, 503 generation, local-origin checks, persistence and a malformed UTF-8 snapshot. The JavaScript passed `node --check app.js`. Static HTML checks verified language, unique IDs, label targets and a single main heading on each page. Tests use temporary data directories.

These checks do not establish general AI capability or the redistributability of any separately tested model. The repository has no LICENSE file; no reuse license is implied. No model weights, real user data or credentials are included. Browser and device coverage is not implied by these tests.

## Follow-up checks — 2026-12-06

On the revised local copy, `python3 -B -m unittest -v test_demo.py` passed all 10 tests, including regression coverage for spaces around an equality; `node --check app.js` passed. A Chromium/Playwright run with temporary data checked desktop (1440px) and mobile (360px), navigation, Enter handling, task/experiment deduplication and mobile overflow. It found the spaced-equality bug, subsequently fixed and covered by the unit test; browser run preceded the final whitespace and status-layout fixes. No JavaScript page errors were observed; a missing favicon returned 404. Testing in a real device, other browsers and assistive technologies remains outstanding. Experiment observations are user-reported and do not prove execution. No user data was used in browser checks.
