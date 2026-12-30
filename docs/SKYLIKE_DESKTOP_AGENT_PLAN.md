# Desktop-agent plan: from voice assistant to a grounded observe → act → verify loop

_Date: 30 December 2026. Status: P0 implemented in this change; P1+ are planned, not built._

This note maps what ORI actually has today (read from the code, not the
marketing copy), where the loop is weak compared with a Skydive/Freefall-style
desktop agent, and the order to fix it in. Nothing here claims ORI matches
Skydive's speed; the published SkyBench numbers behind the research handoff
were a small Mac test (15-field form: Skydive 24 s median vs Freefall 0.3.0 +
Claude Opus 5.6 at 71 s), which is not a Windows result and not parity evidence
for ORI. ORI's own numbers must come from `scripts/desktop_benchmark.py` runs
on a real Windows desktop.

## What ORI is today

- Python/PyQt6, Windows-first, voice-first. The live conversation runs on
  Gemini Live (`core/gemini.py` model ladders: LIVE → FAST → SMART → SEARCH).
- Tools are self-describing `TOOL` dicts in `actions/*.py`, auto-discovered by
  `core/action_loader.py`; `main.py` dispatches them and times each call.
- Screen: one-shot capture (`actions/screen_processor.py`, ≤1280×720 JPEG) and
  an explicit 1 FPS continuous watch in `main.py`. The primary monitor only.
- Input: pyautogui + clipboard typing (`actions/computer_control.py`),
  cancellable between grapheme-safe batches when the user barges in.
- Safety: `core/confirm.py` puts irreversible actions behind an on-screen
  button the model cannot forge; `core/undo.py` covers reversible changes.
- Tests: a large headless pytest suite runs on Windows CI
  (`.github/workflows/ci.yml`), including installer/update contract tests.

## The loop, honestly mapped

| Stage | Exists | Verified behaviour | Gap |
|---|---|---|---|
| Observe | Screen/camera capture, 1 FPS watch | Frames labelled; SCREEN indicator shown | Primary monitor only; watch is for the Live model, not for grounding |
| Ground | `screen_find` (FAST-tier vision call) | **Now:** normalized 0–1000 reply, arithmetic mapping to pixels, strict bounds validation, downscaled JPEG | Single point, no confidence/bbox; multi-monitor unsupported |
| Act | Click/type/hotkey via pyautogui | Typing is chunked, clipboard-restoring, cancellable | Input goes to whatever window is focused |
| Verify | `focus_window`, `close_window` re-check state | **Now:** `screen_click` diffs pre/post frames and reports verified vs unverified | Typing still unverified (said out loud, by design); no target-state check after click |
| Focus | `focus_window` verifies the active window | **Now:** optional `expected_window` guard refuses type/smart_type/screen_click when a different window is verifiably foreground | Opt-in; model must supply it |
| Stop | Esc/button, voice barge-in | Long typing stops between batches; grounding loop now checks cancellation before clicking | A running click itself is atomic (as it must be) |
| Confirm | `core/confirm.py` UI-token gate | Model cannot self-confirm shutdown/wifi/etc. | Coverage is per-action opt-in by the action author |
| Models | Tier ladders in `core/gemini.py` | Quota cooldowns, measured ladders | Grounding always FAST; no SMART retry on a miss |
| Latency | Comments document measured ladder timings | **Now:** every tool call logs elapsed ms; grounding logs its own ms | No persisted, aggregated profiling yet |

## P0 — done in this change (ground → act → verify hardening)

1. **Normalized grounding protocol.** The model now replies in 0–1000
   coordinates (resolution-independent, survives image downscaling) instead
   of raw pixels. `_parse_grounded_point` maps them to physical pixels and
   rejects NOT_FOUND, garbage, negatives, and any out-of-bounds pair. A raw
   pixel reply from an older prompt habit is still accepted — only inside
   the screen. *Tradeoff:* relative grounding can be less precise than pixel
   grounding on huge monitors; the bounded, checkable error wins.
2. **Smaller grounding image.** Longest side capped at 1280, JPEG q82 (was a
   full-screen PNG). Less upload, less latency; accuracy for typical targets
   is unchanged because coordinates are relative.
3. **Post-click verification.** `screen_click` keeps the pre-click frame,
   clicks, then compares thumbnails. It says "the screen changed" only when
   pixels actually changed, and "unverified" otherwise — mirroring the
   existing honest wording for typing. *Tradeoff:* a clock tick or caret
   blink can change pixels without the click having worked; the wording
   ("whether the intended control activated is not confirmed") keeps that
   honest. This is a cheap signal, not proof.
4. **Focus guard.** `expected_window` (title fragment) on type/smart_type/
   screen_click: if a *different* window is verifiably foreground, input is
   refused with instructions to focus first. If focus cannot be determined
   (non-Windows, no pygetwindow), the action proceeds — unknown never blocks.
5. **Windows DPI awareness.** Requested at import before the UI is built, so
   screenshot pixels and click coordinates share one physical space at
   125%/150% scaling instead of Windows virtualizing them apart.
6. **Latency visibility.** Tool dispatch logs elapsed ms per call; grounding
   logs its own time. Bottlenecks become measurable from existing logs.
7. **Baseline harness.** `scripts/desktop_benchmark.py` (dry-run by default)
   scores screenshot, verified focus, type-and-readback, and a grounding
   probe as pass/fail/unavailable with seconds, to JSON.

## P1 — measure on a real Windows desktop (next)

```cmd
python scripts\desktop_benchmark.py            :: dry run, lists tasks
python scripts\desktop_benchmark.py --run      :: live tasks on THIS desktop
```

Run it on a clean test desktop and at 100%/125%/150% display scaling. Record:
which tasks pass, median seconds, grounding misses, and any click offsets at
scaling >100%. That run — not SkyBench's Mac numbers — is ORI's baseline.
Then re-run after each later change and compare JSON summaries.

## P2 — faster, surer grounding

- **Accessibility tree first, vision second.** pywinauto is already a Windows
  dependency (used by `game_updater`), and `requirements.txt` already
  anticipates a `screen_agent` plugin using it "to aim without a model call".
  For standard Win32/Qt/self-drawn-lite controls, the accessibility tree
  gives exact rectangles with no model call, no latency, and no guessing.
  Vision grounding stays as the fallback for canvas/custom-drawn UI.
- **Multi-monitor.** Capture and size currently cover the primary display
  (`screen_processor` grabs `monitors[1]`; pyautogui is primary). Grounding
  needs monitor-relative→virtual-desktop mapping before secondary screens
  are clickable.
- **Confidence + box.** Ask the model for a normalized bounding box and a
  confidence; reject below threshold, click the box centre.

## P3 — stronger verification

- Optional read-back for typing where safe (select-all + copy + compare),
  off by default near password fields.
- `screen_click` target-state checks: window-title change, or re-grounding
  the same target to confirm it disappeared/appeared.
- A form-fill task in the benchmark (per-field read-back scoring) modelled
  on SkyBench's 15-field form, so progress is measured the same way the
  research was.

## P4 — latency routing

- On a FAST grounding miss, one SMART-tier retry before giving up
  (costs latency only on misses).
- Short-TTL coordinate cache keyed by (description, active window, frame
  hash) so repeated clicks on a stable UI skip the model call.

## Licensing

ORI carries inherited MARK LV portions under CC BY-NC 4.0 (see `LICENSE`,
`ATTRIBUTION.md`, `THIRD_PARTY_LICENSES.md`): non-commercial use only for
those portions. This change copies no code from Freefall or OpenSkydive —
the ideas were implemented independently against ORI's own interfaces. Their
upstream licences were not verifiable from this environment on 2026-12-30
(the GitHub licence API lookup failed); check each repo's `LICENSE` before
any future reuse of their code, and keep the distinction between their
documented claims and ORI's measured results.

## Tests for this change

```cmd
python -m pytest tests/test_screen_grounding.py tests/test_desktop_benchmark.py -q
python -m ruff check --select F821,F822,F823,F811 main.py ui.py core actions memory dashboard tests
```

The new tests are headless (fake screenshot/click/focus) and run anywhere;
the live behaviour (clicks at 150% scaling, grounding accuracy, benchmark
scores) can only be measured on a real Windows desktop — see P1.
