"""A2A-style protocol types.

The model follows the A2A protocol's main ideas: an agent card that lists skills,
tasks with a lifecycle, messages made of parts (free text or structured data),
and artifacts as results. The wire format is plain JSON over REST, not the
official JSON-RPC binding; the README lists the differences.
"""

import uuid
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class TaskState(str, Enum):
    SUBMITTED = "submitted"
    WORKING = "working"
    COMPLETED = "completed"
    FAILED = "failed"


class Skill(BaseModel):
    """A capability that an agent advertises on its card."""
    id: str
    name: str
    description: str
    input_modes: list[str] = ["text/plain", "application/json"]
    output_modes: list[str] = ["application/json"]


class AgentCard(BaseModel):
    """Who the agent is, what it can do and where to reach it (served at /.well-known/agent.json)."""
    name: str
    description: str
    url: str
    version: str = "1.0.0"
    skills: list[Skill] = []

    def has_skill(self, skill_id: str) -> bool:
        return any(skill.id == skill_id for skill in self.skills)


class MessagePart(BaseModel):
    """One part of a message: free text, or structured data."""
    type: str = "text"
    text: str | None = None
    data: dict[str, Any] | None = None


class Message(BaseModel):
    role: str = "user"
    parts: list[MessagePart]


class Artifact(BaseModel):
    """A result produced by a task."""
    name: str
    type: str = "application/json"
    data: dict[str, Any]


class Task(BaseModel):
    """One unit of work: submitted -> working -> completed or failed."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    skill_id: str | None = None
    state: TaskState = TaskState.SUBMITTED
    history: list[TaskState] = Field(default_factory=lambda: [TaskState.SUBMITTED])
    message: Message | None = None
    artifacts: list[Artifact] = []
    error: str | None = None

    def move_to(self, state: TaskState) -> None:
        self.state = state
        self.history.append(state)


class TaskRequest(BaseModel):
    """Body of POST /tasks/send: which skill to use, and the message."""
    skill_id: str
    message: Message


class TaskResponse(BaseModel):
    task: Task
