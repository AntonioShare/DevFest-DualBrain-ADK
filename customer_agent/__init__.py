"""ADK 2.0 Customer Operations Agent package.

Exposes `root_agent` so both `adk web` and `adk deploy cloud_run` /
`adk deploy agent_engine` discover the agent automatically.
"""

from . import agent
from .agent import root_agent

__all__ = ["agent", "root_agent"]
