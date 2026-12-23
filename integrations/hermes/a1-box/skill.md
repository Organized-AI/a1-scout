---
name: a1-box
description: Check and run the A1 drive on this Mac (claws-mac-mini) - A1 Scout, its LaunchAgents and oMLX - with no screen.
---

# A1 box

This Mac has no screen. The A1 (2 TB NVMe, exFAT) holds the model stash. A1 Scout downloads approved models into it,
and oMLX serves its MLX models on 127.0.0.1:8000. macOS keeps background jobs out of removable drives until someone
approves a prompt on screen, so every job that reads the A1 runs over SSH to this Mac (`~/.nvme-stash/with-disk-access`),
where Remote Login's Full Disk Access covers it. Use the `plugin_a1_box` tools; never run Scout or oMLX by hand.

- `a1_box_status` first, for any question about the A1, Scout's downloads or oMLX. It lists what needs doing under `advice`.
- `a1_scout_run` when Jordan asks for a run, or after a re-plug if no run started.
- `a1_omlx_restart` when oMLX doesn't answer while the A1 is mounted.
- `a1_box_repair` when a job shows route `direct`, a job is missing, or scout.log shows `Operation not permitted`. Call it
  without `confirm` to show the plan, then with `confirm=true`. It won't run while Scout is downloading.
- `a1_eject` before the A1 is unplugged. It refuses while Scout downloads unless `force=true`; it always needs `confirm=true`.

Report results plainly: what is mounted, what is downloading, how many models oMLX serves, anything in `advice`.
Don't change files on the A1 or Scout's settings from here.
