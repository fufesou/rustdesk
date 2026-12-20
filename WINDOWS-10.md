# RustDesk #17500 on Windows 10 x64

The ZIP contains a native named pipe comparison. It does not install RustDesk, change accounts or send results anywhere. Service and connection manager checks use a separate RustDesk build. Use a disposable VM with no personal data. Windows 10 1909 is out of support.

## Offline comparison

Use 1909 (build 18363) first, then 22H2 (19045) for comparison. Record the build including the update revision. Extract the entire `windows-10-native-x64` artifact from a successful run. Open 64-bit Windows PowerShell in that directory. No Rust toolchain, GitHub runner or network connection is needed.

Run the first command in a standard user's session. Run the second in an elevated PowerShell window on the same VM. Substitute `22H2` for `1909` on the newer image.

```powershell
.\Test-Windows10.ps1 -Target 1909 -ExpectedRole Standard
.\Test-Windows10.ps1 -Target 1909 -ExpectedRole Administrator
```

Each row covers 1,800 separate Win32 reads, 1,200 first reads across two client connection orders, and 600 register-after-open controls. The cases use Tokio 1.44.2 and parity-tokio-ipc d0ae39b. The ZIP includes only native binaries. No completion is injected.

| Label | Mio |
| --- | --- |
| stock | Released 1.0.3 |
| backport | 1.0.3 with the Windows pipe source from [ec28b6db](https://github.com/fufesou/mio/commit/ec28b6db15852b358bdfd7fd5a6327072fc3173b) |
| latest | Released 1.2.6 |

- `pending_then_536` counts raw Win32 reads that reported 536 asynchronously. These are separate trials from the IPC tests.
- `first_read_536_eof` counts failed IPC first reads followed by client EOF after the probe closed the server.
- `stock_failed_backport_passed` records a native IPC difference on this build and account. It does not establish a full RustDesk session result.
- `stock_failure_not_reproduced` means the comparison did not trigger the original 1.0.3 first-read failure, even if all round trips succeeded.
- A wrong OS, wrong account, failed control, incomplete trial, process error, timeout or patched first-read failure fails the check. A Server 2022 `HostedCheck` verifies the package only.

## Installed service and new connection manager

Use two clean copies of the same Windows snapshot. Compare a build of [the parent before the override](https://github.com/rustdesk/rustdesk/commit/ab110839387f69c406fe2853ef40354bb4302625) with [RustDesk 5940fc9c8](https://github.com/rustdesk/rustdesk/commit/5940fc9c8dee4db53c4ebe06927add845cf45c38). Record the actual build SHA and package SHA-256 for each. Use the same isolated test peer and connection settings on both. Keep credentials and logs on the VM.

1. Install the selected build with its service and configure unattended access for the test peer. Reboot and leave Windows at the sign-in screen with no interactive user. Connect from the test peer and verify the sign-in screen stays accessible past the reported six-second drop. Record elapsed time and disconnect reason.
2. Sign in while connected. Check whether a fresh connection manager (CM) starts and the session remains usable. The [CM bootstrap](https://github.com/rustdesk/rustdesk/blob/5940fc9c8dee4db53c4ebe06927add845cf45c38/src/server/connection.rs#L6693-L6749) waits during pre-login.
3. Independently start from a clean signed-in session with no CM already running. Make a new incoming connection. Verify a new CM starts, the session stays usable for at least 30 seconds and the peer can close it normally. A pre-existing CM makes this startup case inconclusive.
4. For each case record only OS build, RustDesk revision, role, service state, CM startup result, counts of error 536 and CM startup failures, session duration and close reason. Mark any unobserved step untested. Share no IDs, passwords or raw logs.

## Optional Actions runner

Offline testing avoids registering the VM with a public repository. If using Actions, use a disposable runner in an isolated, trusted fork. The Windows 10 job downloads the tested artifact and uses its current account. It creates no accounts. Repeat under the other role separately. The required labels are `self-hosted`, `Windows`, `X64` and either `rustdesk-17500-1909` or `rustdesk-17500-22H2`.

The workflow lives on a non-default branch. The repository owner can push the reviewed E2E commit to one of the following temporary branches. No change to the default branch is required.

| Trigger branch | Jobs |
| --- | --- |
| `test/17500-win10-hosted` | Build and verify the ZIP on Windows Server 2022 |
| `test/17500-win10-1909` | Also run on a dedicated 1909 runner |
| `test/17500-win10-22H2` | Also run on a dedicated 22H2 runner |

Only select a Windows 10 trigger when the matching runner is available. Remove the temporary trigger branch after the run. If the workflow exists on the default branch, the same targets are available through manual dispatch.
