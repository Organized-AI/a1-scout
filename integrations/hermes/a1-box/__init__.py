"""a1-box Hermes plugin: the A1 drive, A1 Scout and oMLX on this Mac."""
from pathlib import Path
import shutil

from . import schemas, tools

TOOLSET = "plugin_a1_box"


def _install_bundled_skill():
    source = Path(__file__).parent / "skill.md"
    if not source.is_file():
        return
    try:
        from hermes_cli.config import get_hermes_home
        home = Path(get_hermes_home())
    except Exception:
        home = Path.home() / ".hermes"
    target = home / "skills" / "devops" / "a1-box" / "SKILL.md"
    if not target.exists() or target.read_bytes() != source.read_bytes():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def register(ctx):
    ctx.register_tool(name="a1_box_status", toolset=TOOLSET, schema=schemas.A1_BOX_STATUS, handler=tools.a1_box_status,
                      description="Report the A1 drive, A1 Scout, its LaunchAgents and oMLX on this Mac.", emoji="💽")
    ctx.register_tool(name="a1_scout_run", toolset=TOOLSET, schema=schemas.A1_SCOUT_RUN, handler=tools.a1_scout_run,
                      description="Start an A1 Scout run now if the A1 is mounted and none is going.", emoji="🔭")
    ctx.register_tool(name="a1_omlx_restart", toolset=TOOLSET, schema=schemas.A1_OMLX_RESTART, handler=tools.a1_omlx_restart,
                      description="Restart oMLX on the A1's models and wait until it serves again.", emoji="🔁")
    ctx.register_tool(name="a1_box_repair", toolset=TOOLSET, schema=schemas.A1_BOX_REPAIR, handler=tools.a1_box_repair,
                      description="Put A1 Scout's jobs and oMLX back on the SSH route (confirm=true to apply).", emoji="🛠️")
    ctx.register_tool(name="a1_eject", toolset=TOOLSET, schema=schemas.A1_EJECT, handler=tools.a1_eject,
                      description="Stop oMLX (and Scout with force) and eject the A1 (confirm=true to eject).", emoji="⏏️")
    _install_bundled_skill()
