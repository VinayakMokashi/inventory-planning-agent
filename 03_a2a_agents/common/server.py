"""Server side, shared by the three agents.

    app = create_agent_app(card, {"skill_id": handler, ...})

builds a FastAPI app with the three protocol routes:

    GET  /.well-known/agent.json   the agent card (discovery)
    POST /tasks/send               run a task with one of the card's skills
    GET  /tasks/{task_id}          a task's state, artifacts or error

A handler receives the request's parsed input and returns artifacts. It raises
TaskError for a request it can't serve (no product named, unknown product, bad
input); the task then ends FAILED with that message instead of an answer about
some default product. A skill the card doesn't list fails the same way.
"""

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, HTTPException

from .catalog import find_product_id
from .types import AgentCard, Artifact, Message, Task, TaskRequest, TaskResponse, TaskState


class TaskError(Exception):
    """A request the skill can't serve. The message becomes the task's error."""


@dataclass
class TaskInput:
    """What a message asks for: data merged from its data parts, text joined from its text parts."""
    data: dict[str, Any] = field(default_factory=dict)
    text: str = ""

    @classmethod
    def from_message(cls, message: Message) -> "TaskInput":
        parsed = cls()
        for part in message.parts:
            if part.data:
                parsed.data.update(part.data)
            if part.text:
                parsed.text = f"{parsed.text} {part.text}".strip()
        return parsed

    def product_id(self, known: dict) -> str:
        """The product the message is about: data["product_id"] if given, else found in the text."""
        product_id = self.data.get("product_id") or find_product_id(self.text)
        if not product_id:
            raise TaskError("No product found in the message. Send product_id (for example SKU-001) "
                            "or name the product.")
        if product_id not in known:
            raise TaskError(f"Unknown product '{product_id}'. Known products: {', '.join(known)}.")
        return product_id

    def number(self, key: str, default: float | None = None, low: float = 0, high: float = 1e9) -> float | None:
        """An optional number from the data part, checked against a range."""
        value = self.data.get(key, default)
        if value is None:
            return None
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise TaskError(f"{key} must be a number, got {value!r}.") from None
        if not low <= value <= high:
            raise TaskError(f"{key} must be between {low:g} and {high:g}, got {value:g}.")
        return value


Handler = Callable[[TaskInput], Awaitable[list[Artifact]]]


class TaskStore:
    """The most recent tasks, kept in memory so that GET /tasks/{id} can return them."""

    def __init__(self, limit: int = 1000):
        self.limit = limit
        self._tasks: OrderedDict[str, Task] = OrderedDict()

    def put(self, task: Task) -> None:
        self._tasks[task.id] = task
        self._tasks.move_to_end(task.id)
        while len(self._tasks) > self.limit:
            self._tasks.popitem(last=False)

    def get(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)


def create_agent_app(card: AgentCard, handlers: dict[str, Handler]) -> FastAPI:
    """A FastAPI app that serves the card and runs tasks with the given skill handlers."""
    advertised = {skill.id for skill in card.skills}
    if advertised != set(handlers):
        raise ValueError(f"The card's skills and the handlers differ: {sorted(advertised ^ set(handlers))}")

    app = FastAPI(title=card.name)
    store = TaskStore()

    @app.get("/.well-known/agent.json")
    async def agent_card() -> dict:
        return card.model_dump()

    @app.post("/tasks/send")
    async def send_task(request: TaskRequest) -> TaskResponse:
        task = Task(skill_id=request.skill_id, message=request.message)
        store.put(task)
        handler = handlers.get(request.skill_id)
        if handler is None:
            task.error = f"Unknown skill '{request.skill_id}'. This agent offers: {', '.join(handlers)}."
            task.move_to(TaskState.FAILED)
            return TaskResponse(task=task)

        task.move_to(TaskState.WORKING)
        try:
            task.artifacts = await handler(TaskInput.from_message(request.message))
            task.move_to(TaskState.COMPLETED)
        except TaskError as exc:
            task.error = str(exc)
            task.move_to(TaskState.FAILED)
        except Exception as exc:  # noqa: BLE001 - a bug should fail the task, not the server
            task.error = f"{type(exc).__name__}: {exc}"
            task.move_to(TaskState.FAILED)
        return TaskResponse(task=task)

    @app.get("/tasks/{task_id}")
    async def get_task(task_id: str) -> Task:
        task = store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail=f"No task with id {task_id}.")
        return task

    return app
