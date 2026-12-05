"""Compatibility imports for the Qwen3-ASR WebSocket adapter."""

from server.asr_server import asr_websocket_handler, is_funasr_available, remote_health

__all__ = ["asr_websocket_handler", "is_funasr_available", "remote_health"]
