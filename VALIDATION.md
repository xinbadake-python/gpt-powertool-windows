# Windows x64 preview validation

- A probe against the official Codex app-server read the active subscription's 5-hour and 7-day windows without external reports or spreadsheet data. Replaying a real, completed local turn exercised the automatic refresh and recalculation. A fresh installation correctly left estimates blank until it had enough samples.
- Regression tests cover both quota windows, account rebinding, invalid image handling, and background replacement. The Windows control window was tested for image selection and restoring defaults.
- A separate Desktop launch and its local endpoint worked with an empty profile. A joint end-to-end test of both features in a separate, signed-in Codex Desktop window is still pending.

## Installation

Windows PowerShell 5.1 installed correctly from both the preview ZIP and source. Tests verified the installed version and Start menu entry, reinstallation and rollback, refusal to overwrite an unrecognized program directory, and removal of the program while preserving separate user data. The ZIP includes the timing component; installing from source also compiled it successfully with the Windows compiler.
