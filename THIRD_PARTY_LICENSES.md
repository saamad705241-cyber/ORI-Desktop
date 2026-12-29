# Third-party license register

## Inherited ORI source

The supplied ORI 3.1 archive identifies portions of the inherited application as derivative of **MARK LV by FatihMakes**, licensed under **CC BY-NC 4.0**. See `ATTRIBUTION.md`, `UPSTREAM_MARK_LV_README.md`, `LICENSE` and the upstream source notices. This is a non-commercial license; commercial redistribution requires separate permission or replacement of restricted portions with independently licensed code.

## Runtime dependencies

ORI uses packages declared in `requirements.txt`. Their exact license terms are those shipped with the exact installed distribution version. Do not infer that every dependency shares ORI's license. Before distributing a built application, run:

```cmd
python scripts\export_licenses.py
```

This writes `THIRD_PARTY_LICENSES.generated.md` using the installed Python package metadata and marks any distribution whose license metadata is missing or ambiguous for manual review. Keep the original package license files with the release and review PyQt6's licensing option before publishing binaries.

Key integrations include PyQt6, Google Gen AI SDK, FastAPI/Uvicorn, Requests, Playwright, WebRTC VAD, PyAutoGUI, Pillow, OpenCV, psutil, qrcode, cryptography, WMI/pywin32, NVIDIA's `nvidia-ml-py` NVML bindings (BSD-3-Clause; Python import name `pynvml`), and PyWinRT's `winrt-runtime` plus `winrt-Windows.Devices.Geolocation` bindings (MIT). Each retains its own copyright and license.

## Bundled browser dependency

- `dashboard/static/crypto-js.js`: CryptoJS 4.2.0 browser bundle from the official `brix/crypto-js` 4.2.0 source release. Licensed under MIT. Copyright (c) 2009-2013 Jeff Mott and Copyright (c) 2013-2016 Evan Vosberg. The complete license is included beside the asset as `dashboard/static/crypto-js-LICENSE.txt`.

## Assets

- `config/ori.ico`: ORI project icon asset retained from the supplied archive.
- `config/instagram.svg`: Instagram brand mark used only as a link to the configured project profile. Instagram is a trademark of Meta Platforms, Inc.; this is not an endorsement.
- `dashboard/static/`: remote dashboard assets are inherited and must be reviewed against the upstream notices before redistribution.

## Desktop Pilot and optional companion features

ORI adapts the Pilot loop and UI Automation reader from OpenUltron by Nitish,
archive revision aefdaaf2f5d50901437277d3d75df0621ef87ed4. See the modification
notes in core/pilot.py and core/pilot_windows.py. The Apache 2.0 license and
original notices ship in core/licenses/OpenUltron-LICENSE.txt and
core/licenses/OpenUltron-NOTICE.txt. The optional Windows component uses
Python-UIAutomation-for-Windows by yinkaisheng (Apache 2.0).


The optional speaker embedding code in core/voice_identity.py and the Android
LiteRT-LM adapter in LocalBrain.kt also adapt OpenUltron code by Nitish under
Apache 2.0. Both include modification notes. The Android assets include the
license and upstream notices. ORI downloads the WeSpeaker model only for
enrollment. Vosk and LiteRT-LM model weights are supplied separately by the user.
