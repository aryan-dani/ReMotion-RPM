from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Optional

from shared.schemas import TelemetryPacket

from .local_buffer import LocalPacketBuffer


@dataclass
class EdgeSendResult:
    delivered: int
    buffered: int
    duplicates: int
    replayed: int


class EdgeClient:
    """
    Simulated wearable edge gateway supporting connectivity toggles and
    store-and-forward replay in chronological/sequence order on reconnect.
    """

    def __init__(
        self,
        buffer: LocalPacketBuffer,
        transport_fn: Optional[Callable[[List[TelemetryPacket]], dict]] = None,
    ) -> None:
        self.buffer = buffer
        self.transport_fn = transport_fn
        self.offline = False

    def set_offline(self, is_offline: bool) -> None:
        self.offline = is_offline

    def emit(self, packet: TelemetryPacket) -> EdgeSendResult:
        if self.offline or self.transport_fn is None:
            self.buffer.enqueue(packet)
            return EdgeSendResult(delivered=0, buffered=1, duplicates=0, replayed=0)

        try:
            replayed = 0
            duplicates = 0
            if self.buffer.size() > 0:
                sync_res = self.flush_buffered()
                replayed = sync_res.replayed
                duplicates += sync_res.duplicates

            resp = self.transport_fn([packet])
            duplicates += int(resp.get("duplicates", 0))
            return EdgeSendResult(
                delivered=int(resp.get("inserted", 1)),
                buffered=0,
                duplicates=duplicates,
                replayed=replayed,
            )
        except Exception:
            self.buffer.enqueue(packet)
            return EdgeSendResult(delivered=0, buffered=1, duplicates=0, replayed=0)

    def flush_buffered(self, batch_size: int = 100) -> EdgeSendResult:
        if self.offline or self.transport_fn is None:
            return EdgeSendResult(delivered=0, buffered=self.buffer.size(), duplicates=0, replayed=0)

        total_replayed = 0
        total_dupes = 0
        while True:
            items = self.buffer.peek_ordered(limit=batch_size)
            if not items:
                break
            ids = [row_id for row_id, _ in items]
            packets = [pkt for _, pkt in items]
            resp = self.transport_fn(packets)
            total_replayed += int(resp.get("inserted", len(packets)))
            total_dupes += int(resp.get("duplicates", 0))
            self.buffer.remove_ids(ids)

        return EdgeSendResult(delivered=total_replayed, buffered=0, duplicates=total_dupes, replayed=total_replayed)
