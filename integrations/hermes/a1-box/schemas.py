"""Schemas for the a1-box tools."""
_NONE = {"type": "object", "properties": {}, "required": []}

A1_BOX_STATUS = {
    "name": "a1_box_status",
    "description": "Report the A1 on this Mac: mounted or not, space, A1 Scout's current run and recent log, each LaunchAgent "
                   "(running, last exit, started over SSH or directly), the stall watchdog's pending restarts, oMLX "
                   "(models served on 127.0.0.1:8000) and the Scout code version.",
    "parameters": {"type": "object", "properties": {
        "log_lines": {"type": "integer", "minimum": 0, "maximum": 50, "default": 8,
                      "description": "Recent scout.log lines to include (session-sync and status-bar lines left out)."}},
        "required": []},
}
A1_SCOUT_RUN = {
    "name": "a1_scout_run",
    "description": "Start an A1 Scout run now (its mount job): scan picks, download approved models into the A1, push the catalog. "
                   "Does nothing if the A1 isn't mounted or a run is already going.",
    "parameters": _NONE,
}
A1_OMLX_RESTART = {
    "name": "a1_omlx_restart",
    "description": "Restart oMLX serving the A1's MLX models on 127.0.0.1:8000 and wait until it lists models again.",
    "parameters": {"type": "object", "properties": {
        "wait_seconds": {"type": "integer", "minimum": 5, "maximum": 180, "default": 90}}, "required": []},
}
A1_BOX_REPAIR = {
    "name": "a1_box_repair",
    "description": "Reinstall A1 Scout's LaunchAgents with the SSH route (so they can read the A1 without a screen) and the oMLX job, "
                   "and route the stall watchdog the same way. Use after a reboot or update if jobs fail with 'Operation not "
                   "permitted' or show route 'direct'. Without confirm it only reports what it would do.",
    "parameters": {"type": "object", "properties": {
        "confirm": {"type": "boolean", "default": False, "description": "Set true to make the changes."}}, "required": []},
}
A1_EJECT = {
    "name": "a1_eject",
    "description": "Prepare the A1 to be unplugged: stop oMLX, stop A1 Scout's run if force is set, then eject the drive. "
                   "Refuses while Scout is downloading unless force is true. Without confirm it only reports what it would do.",
    "parameters": {"type": "object", "properties": {
        "confirm": {"type": "boolean", "default": False, "description": "Set true to eject."},
        "force": {"type": "boolean", "default": False, "description": "Also stop a Scout run that is downloading."}},
        "required": []},
}
