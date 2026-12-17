# Cursor verification for PR 80

The runs below tested [ea7ecddc9](https://github.com/fufesou/rustdesk/commit/ea7ecddc989b2c48e883e5d564c42eaf47868da8) against `master` at `6879717d2`. The workflow commit identifies the test scripts. Package manifests identify the builds.

| Runner check | What it verified |
| --- | --- |
| [Ubuntu 24.04](https://github.com/fufesou/rustdesk/actions/runs/50064677539) | All 78 required X11 cases passed. One group needed a rerun after a button release timed out. The dual-image job also ran official 1.2.3 Flutter and 1.3.9 Sciter viewers. Both selected the 32×32 image, used hotspot (7, 19) and clicked (681, 419). |
| [Windows Server 2022 capture](https://github.com/fufesou/rustdesk/actions/runs/50044996076) and [sessions](https://github.com/fufesou/rustdesk/actions/runs/50056031423) | Shared system cursors at requested scales 1× → 1.5× → 2× → 1×, PE imports, XOR outline, clicks and live resolution changes. The scale probe supplied each target scale on one display. |
| [macOS 26 capture](https://github.com/fufesou/rustdesk/actions/runs/50045514369) | Four AppKit shapes at 1× and 2×, including decoding the logical image and hotspot with the 1.4.9 schema. |
| [Packaged viewers](https://github.com/fufesou/rustdesk/actions/runs/50064897442) | Windows and macOS at 1× connected to a loopback protocol peer. Independent desktop probes checked installed cursor pixels, dimensions, hotspots, click positions and ID replay. |

## LAN checks and limits

- The packaged Mac viewer also passed at 2× on a physical Retina display. With the Mac as host, Linux 1.2.3 Flutter, 1.3.9 Sciter, 1.4.9 Flutter and PR viewers each showed the arrow, I-beam and arrow again. The PR viewer also connected to the official macOS 1.4.9 release. All 18 clicks across six completed sessions landed within one logical pixel per axis.
- The private Web client at `c08fbb56e` decoded 14 cursor messages in a local browser test and replayed each ID. The public Chromium checks start with decoded pixels.
- During a held drag, the X11 cursor changed size across outputs inside All Displays. Across separate windows, both the PR and `master` kept the source cursor until release while routing coordinates to the destination.
- The 78 required cases exclude the extended hardware matrix. This revision still lacks a live move between physical 100% and 200% Windows monitors and an end-to-end capture from a hardware DRM cursor plane. The Mutter job measures live output density. The Web padding test uses supplied pixels.
