"""Simulated wearable/IoT edge client with persistent store-and-forward buffering."""

from .client import EdgeClient, EdgeSendResult
from .local_buffer import LocalPacketBuffer

__all__ = ["EdgeClient", "EdgeSendResult", "LocalPacketBuffer"]
