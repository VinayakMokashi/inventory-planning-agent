"""Client side: discover an agent from its card, check the skill, then send it a task."""

import ssl

import httpx

from .types import AgentCard, Message, MessagePart, Task, TaskRequest, TaskResponse

# Built once and shared. By default every new httpx client loads its own CA bundle,
# which takes over a second on some Windows machines.
SSL_CONTEXT = ssl.create_default_context()

# Agent cards already fetched, by base URL: discovery happens once per agent.
_cards: dict[str, AgentCard] = {}


class SkillNotOffered(Exception):
    """The agent's card does not list the requested skill."""


class A2AClient:
    """Talks to one agent.

        async with A2AClient("http://127.0.0.1:8002") as pricing:
            task = await pricing.send_task("calculate_price", data={"product_id": "SKU-001"})
    """

    def __init__(self, base_url: str, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=timeout, verify=SSL_CONTEXT)

    async def __aenter__(self) -> "A2AClient":
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.close()

    async def get_agent_card(self, refresh: bool = False) -> AgentCard:
        """Discovery: read the agent's card (cached after the first call)."""
        if refresh or self.base_url not in _cards:
            response = await self.client.get(f"{self.base_url}/.well-known/agent.json")
            response.raise_for_status()
            _cards[self.base_url] = AgentCard(**response.json())
        return _cards[self.base_url]

    async def send_task(self, skill_id: str, text: str | None = None, data: dict | None = None) -> Task:
        """Send a task, after checking on the agent's card that it offers the skill."""
        card = await self.get_agent_card()
        if not card.has_skill(skill_id):
            card = await self.get_agent_card(refresh=True)  # the agent may have changed
            if not card.has_skill(skill_id):
                offered = ", ".join(skill.id for skill in card.skills)
                raise SkillNotOffered(f"{card.name} does not offer '{skill_id}' (it offers: {offered})")

        parts = []
        if text:
            parts.append(MessagePart(type="text", text=text))
        if data:
            parts.append(MessagePart(type="data", data=data))
        request = TaskRequest(skill_id=skill_id, message=Message(role="user", parts=parts))
        response = await self.client.post(f"{self.base_url}/tasks/send", json=request.model_dump(mode="json"))
        response.raise_for_status()
        return TaskResponse(**response.json()).task

    async def get_task(self, task_id: str) -> Task:
        """A task's current state, artifacts or error."""
        response = await self.client.get(f"{self.base_url}/tasks/{task_id}")
        response.raise_for_status()
        return Task(**response.json())

    async def close(self) -> None:
        await self.client.aclose()
