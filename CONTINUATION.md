# Mini Alexa continuation plan

## A. CLI parity and desktop wake feedback

1. Reconcile the checkout with the handoff, preserve the existing daemon edits, and establish a full-suite baseline.
2. Exercise the CLI with IPC available and offline. Verify explicit Spotify commands, unknown commands, desktop operation failures, split and multi-window results, and routine save, list, run, and delete against a temporary SQLite store. Keep timers, dictation, session history, and confirmation-gated actions in the daemon.
3. Prevent direct retries after a command reaches IPC. A delayed response must never cause a second launch, click, or settings change.
4. Route wake, capture, response, timeout, and lock transitions through the overlay's GUI thread. Keep the desktop ring centered, click-through, and visible only during an interaction. Preserve the locked emblem and pointer animation behavior.
5. Test success, errors, rapid consecutive wakes, pointer completion, and unlock during a response before advancing.

## B. System audio and radio controls

1. Add explicit system/master volume and microphone routes before generic Spotify and hardware rules. Keep existing Spotify volume phrases.
2. Use WirePlumber to read the default sink, set or step volume within 0–100%, and read or change mute on the default source. Propagate missing devices, missing tools, API errors, and timeouts through both command paths.
3. Read Wi-Fi radio state through NetworkManager and Bluetooth adapter power through BlueZ. Keep radio queries available in offline CLI mode.
4. Resolve each toggle to an explicit on/off target before prompting. Use the daemon confirmation gate for radio changes and test yes, no, unrelated replies, expiry, failed changes, and chained commands. Verify the applied radio state before reporting success.
5. Resolve named connection requests to one saved NetworkManager Wi-Fi profile or a paired BlueZ device. Freeze the selected identity at confirmation, recheck the profile or pairing before activation, and verify the resulting connection. Test duplicate names, changed profiles, lost pairing, and connections still activating.

## C. Clipboard and Chrome

1. Read text on demand from the desktop clipboard with a timeout and size limit. Cover missing tools, empty and non-text clipboard contents, oversized text, and controls in the output.
2. Read aloud on voice request or print locally for the CLI. Keep clipboard payloads out of shared overlay text, logs, and history.
3. Route clipboard lookup through the existing read-only search, check the text for sensitive data before any request, and test blocked lookups with a mocked network client.
4. Parse Chrome targets before generic app launching. Preserve URL path case and query syntax, support known spoken site names and domains, restrict navigation to HTTP(S), and launch Chrome with a single URL argument in both command paths.
5. Keep the browser and the last successful site in conversation context so “what about GitHub?” and “open that page in Chrome” resolve to Chrome navigation.

## Release verification

Run targeted tests after each slice, then check documentation links, byte-compile source and scripts, and run the full suite. Restart and check `kestrel-desk.service` when the desktop session bus is accessible. Use mocked radio mutations and clipboard payloads for automated verification.

| Area | Integration checks |
| --- | --- |
| CLI | Check success and failure exit codes. Confirm that only a connection failure activates fallback, and a timed-out reply never duplicates an action. |
| Ring | Exercise idle desktop, listening, processing, responding, timeout, rapidly repeated wake, pointer start/end, and lock/unlock. Verify on the desktop that keyboard focus stays with the active app. |
| Audio and radio | Check zero and maximum volume, microphone unmute, unavailable tools, and radio cancellation and expiry. Use status queries on the running system before trying a confirmed radio change. |
| Clipboard and Chrome | Verify private text stays out of overlay and logs, only the requested lookup can use the network, malformed URLs never launch Chrome, and path case survives conversation context and argument parsing. |

The implementation uses WirePlumber for default audio devices, NetworkManager for Wi-Fi radio power, BlueZ for Bluetooth adapter power, and the KDE rule book for Wayland overlay placement. [WirePlumber command reference](https://pipewire.pages.freedesktop.org/wireplumber/man/wpctl.html), [NetworkManager command reference](https://networkmanager.pages.freedesktop.org/NetworkManager/NetworkManager/nmcli.html), [BlueZ command reference](https://manpages.debian.org/trixie/bluez/bluetoothctl.1.en.html), [KWin rule book](https://raw.githubusercontent.com/KDE/kwin/master/src/rulebooksettings.cpp).

The offscreen suite passed 235 tests. The two existing IPC integration tests were run separately and blocked at Unix socket bind in the sandbox. The sandbox also denied the user systemd bus, leaving the live service restart and native desktop checks pending.

## Chrome tab follow-up

1. Route browser tab operations before app and window controls. Preserve the distinction between switching to an existing tab, opening a site, pointing, and closing after confirmation.
2. Match named tabs in the verified Chrome window. Handle duplicates, numbered and neighboring tabs, hidden close buttons, and multiple windows without selecting an arbitrary match.
3. Use native accessibility controls for tab-close guidance and actions. Verify the same tab and window at confirmation, keep the last tab open, and clear stale general screen highlights.
4. Check a real Chrome window with several tabs, duplicate site titles, and a single remaining tab when the desktop bus is available. [Chrome keyboard shortcuts](https://support.google.com/chrome/answer/157179), [Chromium tab strip accessibility](https://chromium.googlesource.com/chromium/src/+/495ba7ea1b83fe4761f8cb9c740442d0b8ec3373/chrome/browser/ui/views/frame/tab_strip_region_view.cc).

The offscreen suite passed 270 tests with the two sandbox-blocked IPC tests excluded. The service restart was denied by the sandbox, so the native Chrome and Wayland checks remain pending.
