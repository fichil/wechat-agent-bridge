"""Global Agent selection and media recognition, with a disabled adapter for legacy callers."""

from typing import Protocol


class AgentAdapter(Protocol):
    async def available(self) -> bool: ...


class UnavailableAgent:
    async def available(self) -> bool:
        return False
