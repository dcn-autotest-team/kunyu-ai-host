###############################################################################
#  Output — WebRTC 输出
###############################################################################

from streamout.base_output import BaseOutput
from registry import register
from utils.logger import logger
from typing import TYPE_CHECKING, Optional

from server import frame_source, show_audio

if TYPE_CHECKING:
    from avatars.base_avatar import BaseAvatar


@register("streamout", "webrtc")
@register("streamout", "rtcpush")
class WebRTCOutput(BaseOutput):
    """WebRTC 输出模式 — 通过 aiortc 推送音视频"""

    def __init__(self, opt=None, parent: Optional['BaseAvatar'] = None, **kwargs):
        super().__init__(opt, parent)
        self._player = None

    def start(self) -> None:
        """WebRTC 输出由 rtc_manager 管理，此处无需额外启动"""
        pass

    def push_video_frame(self, frame) -> bool:
        # 旁路取最新帧：舞台无回传时 /api/show/frame 用它兜底（2–5fps 节流）。
        frame_source.SOURCE.observe(frame)
        if self._player:
            return self._player.push_video(frame)
        return False

    def push_audio_frame(self, frame, eventpoint=None):
        # 旁路取本场 20ms PCM：/api/show/audio 的无 TURN 兜底（不参与 RTP）。
        show_audio.SOURCE.observe(frame)
        if self._player:
            return self._player.push_audio(frame, eventpoint)
        return False



    def get_buffer_size(self) -> int:
        if self._player and hasattr(self._player, 'get_buffer_size'):
            return self._player.get_buffer_size()
        return 0

    def queue_depths(self):
        if self._player and hasattr(self._player, 'queue_depths'):
            return self._player.queue_depths()
        return (None, None)

    # 停顿探针接口：只有 WebRTC 输出（HumanPlayer）能真正 duck/报播报能量；
    # 其它 transport 没有这些方法，HostRunner 会按“duck 不可用”退回。
    def duck(self, ms) -> bool:
        player = self._player
        if player is None:
            return False
        duck = getattr(player, 'duck', None)
        if not callable(duck):
            return False
        try:
            return bool(duck(ms))
        except Exception:
            logger.exception("[OUTPUT] duck failed:")
            return False

    def playback_level(self):
        player = self._player
        if player is None:
            return None
        level = getattr(player, 'playback_level', None)
        if not callable(level):
            return None
        try:
            return level()
        except Exception:
            return None

    def flush_pending(self) -> None:
        if self._player:
            self._player.flush_pending()

    def stop(self) -> None:
        pass
