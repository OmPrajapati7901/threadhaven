"""In-process event bus: an observer of committed run events. It never breaks a writer."""

import asyncio
import uuid

import structlog

from threadhaven_contracts.events import RunEvent

QUEUE_SIZE = 1000

log = structlog.get_logger(__name__)

type EventQueue = asyncio.Queue[RunEvent | None]


class EventBus:
    def __init__(self) -> None:
        self._subscribers: dict[uuid.UUID, list[EventQueue]] = {}

    def subscribe(self, run_id: uuid.UUID) -> EventQueue:
        queue: EventQueue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subscribers.setdefault(run_id, []).append(queue)
        return queue

    def unsubscribe(self, run_id: uuid.UUID, queue: EventQueue) -> None:
        queues = self._subscribers.get(run_id)
        if queues is None or queue not in queues:
            return
        queues.remove(queue)
        if not queues:
            del self._subscribers[run_id]

    def publish(self, event: RunEvent) -> None:
        """Deliver to every subscriber of the event's run. Never raises.

        A subscriber whose queue is full is removed: its queue is emptied and then receives a
        single None, meaning "you fell behind; close and replay from the store".
        """
        try:
            for queue in list(self._subscribers.get(event.run_id, ())):
                self._deliver(event, queue)
        except Exception:
            log.exception("event_bus_publish_failed", run_id=str(event.run_id), seq=event.seq)

    def _deliver(self, event: RunEvent, queue: EventQueue) -> None:
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            self.unsubscribe(event.run_id, queue)
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)
            log.warning("event_bus_subscriber_dropped", run_id=str(event.run_id), seq=event.seq)
