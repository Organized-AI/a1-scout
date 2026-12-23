#!/usr/bin/env python3
"""Run unchanged Python tests with an isolated, fake agent configuration."""
import os,subprocess,sys,uuid
from pathlib import Path
root=Path(__file__).resolve().parents[1]
state=root/'.test-state'/uuid.uuid4().hex
state.mkdir(parents=True)
(state/'tmp').mkdir()
(state/'scout.env').write_text('SCOUT_URL=https://worker.invalid\nSCOUT_TOKEN=test-token-not-real\nA1_UUID=TEST-VOLUME-UUID\nA1_MOUNT='+str(state/'absent-volume')+'\n')
sys.exit(subprocess.run([sys.executable,'-m','pytest','tests'],cwd=root,env={**os.environ,'SCOUT_STATE_DIR':str(state),'PYTHONDONTWRITEBYTECODE':'1','TMPDIR':str((state/'tmp').resolve())}).returncode)
