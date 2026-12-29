# ORI Assistant for Android

This is the optional native Android companion for **phone-to-ORI screen sharing**.
The browser-based remote dashboard remains the normal phone controller. Android
Chrome currently does not expose the full-device `getDisplayMedia()` API, so a
native app is required to request Android's system `MediaProjection` permission.

## What it does

- Pairs with an already authenticated ORI phone dashboard using a one-time code.
- Requests Android's native screen-capture permission. Android shows its own
  consent prompt; the user must approve it each time the app starts sharing.
- Captures a downscaled JPEG frame about once per second and sends it to the
  paired ORI desktop over the same LAN.
- Frames are kept in ORI memory only. They are not written to disk.
- The user returns to the ORI phone dashboard and taps **ASK ORI ABOUT THIS
  SCREEN** to send the most recent frame into the active Gemini Live session.

## Build

1. Open this `android-companion` folder in Android Studio (Giraffe or newer).
2. Install Android SDK Platform 36 and a compatible JDK 17.
3. Let Android Studio sync the Gradle project.
4. Build the `app` debug APK and install it on the Android phone.

## Assistant and local commands

The QA workflow builds the debug APK with Gradle 9.6.1 and JDK 17. An APK build does not prove device compatibility.

- Type `brief`, `timer 10` or `alarm 07:15` and tap **Run command**. **Help** lists the supported commands. The clock and dialer open their own system screens.
- Save a named routine with `study = battery, volume 30, timer 25`. Enter `study` to run it or `forget routine study` to clear it.
- **Import model** accepts a compatible LiteRT-LM model file from your device. Use **Ask offline** for CPU inference. The APK omits model weights. A vision-capable model is required for **Choose picture** or **Ask about photo**. The latter uses the camera app's preview. Android speech recognition and TTS depend on installed system services. The recognition service receives a preference for offline recognition.
- Accessibility is optional. After enabling ORI, type `tap Details`, `scroll down` or `fill Search = Delhi`, tap **Pilot**, switch apps and verify the action in the floating strip. Each approval acts once, expires in 30 seconds and can be stopped. Fill is limited to one matching empty labeled field. Review the result yourself. Disable the service in Android Settings after testing.
- **Sync with PC** requires trusted HTTPS, pairing, desktop sync and the phone checkbox. It sends up to 100 recent records and caches the shared response. Notes and chat are kept in app-private storage. Avoid secrets. Clearing one copy leaves the other devices unchanged.

## Pairing

1. Start ORI on the Windows PC and pair the phone normally by scanning the ORI QR.
2. In the phone's ORI Remote page, open **PHONE SHARE** and tap
   **PAIR ANDROID SCREEN COMPANION**. A one-time eight-character code appears
   and expires after five minutes.
3. Open ORI Screen Companion. Enter the ORI server address shown in the remote
   page header and the one-time code. Tap **PAIR WITH ORI**.
4. Tap **SHARE PHONE SCREEN** and approve Android's native screen-capture prompt.
5. Return to the ORI Remote web page and tap **ASK ORI ABOUT THIS SCREEN**.

## Local HTTPS certificate

ORI generates a per-install self-signed LAN certificate in
`config/certs/jarvis.crt`. Android does not trust a self-signed certificate by
itself. For HTTPS use, copy that public `.crt` file to the phone and install it
as a user CA certificate from Android Settings → Security → Encryption &
credentials → Install a certificate. The app's network security configuration
allows user-installed certificates. **Never copy `jarvis.key` to the phone.**
This companion requires HTTPS. Never install a certificate from an unknown device.

## Security notes

- Pairing codes are one-time and expire after five minutes.
- The companion token is protected at rest with Android Keystore AES-GCM.
- ORI accepts screen frames only from a paired bearer token.
- Use trusted private Wi-Fi. Do not port-forward the ORI remote server to the
  public internet.
- Revoke paired devices from the ORI remote dashboard when finished.
