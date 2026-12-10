"""CultAgent automation: bridge mod events -> rules/missions -> exactly-once rewards.

See ``docs/automation/`` and the plan (``plan.md`` §4). ``AutomationService`` lives in
:mod:`cultagent.automation.service`; it is imported lazily so that importing the config
models from ``cultagent.settings`` stays cheap and cycle-free.
"""

from __future__ import annotations

from typing import Any

__all__ = ["AutomationService"]


def __getattr__(name: str) -> Any:
    if name == "AutomationService":
        from cultagent.automation.service import AutomationService

        return AutomationService
    raise AttributeError(name)
