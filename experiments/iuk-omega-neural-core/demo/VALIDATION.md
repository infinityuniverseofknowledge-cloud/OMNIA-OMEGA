# Validation record — 2026-12-05

This is a standalone local memory/tasks/experiments demo. It is **not an LLM integration**: `/api/status` reports inference unavailable and training not measured; `/api/generate` deliberately returns 503 rather than inventing output. No model weights, user data, credentials, or external service configuration are included.

## Reproduced checks

From this directory, `python3 -m unittest -v test_demo.py` completed with **9 tests passing** (0.602 s reported by unittest). The suite exercises the HTTP endpoints plus state validation, memory deduplication, snapshot restore, size limits, safe arithmetic, invalid input, and rejected cross-origin/host requests. Tests use temporary data directories.

The demo binds to loopback and uses local static assets. This branch contains only its source, tests, README, and this validation note; it does not modify `main` and is not a release or merged change.

## Rights and scope

No model weights or third-party model assets are part of this demo. The repository currently has no `LICENSE` file; none is added here, so public visibility must not be read as a license to reuse or redistribute the code. The model-backed ONNX candidate was tested separately and is intentionally excluded while the converted weights' redistribution rights remain unconfirmed.
