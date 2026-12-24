###############################################################################
#  全局会话管理器 (Session Manager)
###############################################################################

import asyncio
import time
import uuid
from typing import TYPE_CHECKING, Dict, Optional
from utils.logger import logger

if TYPE_CHECKING:
    from avatars.base_avatar import BaseAvatar


class MaxSessionError(Exception):
    """会话数达到上限时抛出"""
    pass


class DuplicateSessionError(ValueError):
    pass


class SessionCancelledError(RuntimeError):
    """会话在构建期间被取消/关闭，构建结果已清理且不会写回。"""
    pass


def _rand_session_id() -> str:
    """生成 UUID session ID"""
    return str(uuid.uuid4())

class SessionManager:
    """
    全局数字人会话管理器。
    
    统一管理 avatar_sessions 生命周期，并在脱离 WebRTC 时依然保持服务可用。
    """
    _instance = None
    
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if not hasattr(self, "initialized"):
            self.sessions: Dict[str, Optional["BaseAvatar"]] = {}
            self.build_session_fn = None
            self.max_session = 1   # default, override via set_max_session()
            # 构建期间被取消/关闭的 sessionid 哨兵：完成回调据此清理孤儿头像并拒绝写回。
            self._cancelled_builds = set()
            # sessionid -> 本次构建的令牌；防止旧构建的完成回调误删同 id 的新占位。
            self._build_tokens: Dict[str, object] = {}
            self.initialized = True

    def set_max_session(self, n: int):
        """设置最大并发会话数"""
        self.max_session = max(1, n)

    def init_builder(self, build_session_fn):
        """配置用于构建 avatar_session 的工厂函数"""
        self.build_session_fn = build_session_fn
        
    def get_session(self, sessionid: str) -> Optional["BaseAvatar"]:
        """获取已存活的会话"""
        return self.sessions.get(sessionid)

    def has_session(self, sessionid: str) -> bool:
        """检查会话是否存在"""
        return self.sessions.get(sessionid) is not None
        
    async def create_session(self, params: dict, sessionid: str = None) -> str:
        """
        在异步环境中创建一个新会话
        如果 sessionid 为 None，则自动生成。
        """
        if self.build_session_fn is None:
            raise Exception("SessionManager builder not initialized")
            
        if sessionid is None:
            sessionid = _rand_session_id()
            
        if sessionid in self.sessions or sessionid in self._build_tokens:
            raise DuplicateSessionError("sessionid already in use")
        # 创建中的会话也占用推理资源。此处到占位之间不能让出事件循环。
        active_count = len(self.sessions)
        if active_count >= self.max_session:
            raise MaxSessionError(
                f"Maximum session limit reached ({active_count}/{self.max_session})"
            )

        logger.info('Creating sessionid=%s, current session num=%d', sessionid, active_count)
        # 预先占位防止重复
        self.sessions[sessionid] = None
        build_token = object()
        self._build_tokens[sessionid] = build_token
        self._cancelled_builds.discard(sessionid)

        # 在线程池中构建 session（加载模型非常耗时）
        t0 = time.monotonic()
        try:
            build = asyncio.get_running_loop().run_in_executor(
                None, self.build_session_fn, sessionid, params
            )
            avatar_session = await asyncio.shield(build)
            if avatar_session is None:
                raise RuntimeError("Session builder returned no avatar")
        except asyncio.CancelledError:
            # 请求取消无法中止线程池中的模型加载，等线程真正退出再清理产物并归还名额。
            self._cancelled_builds.add(sessionid)

            def release_build(future, _sid=sessionid, _token=build_token):
                avatar = None
                if not future.cancelled():
                    exc = future.exception()
                    if exc is not None:
                        logger.warning("Abandoned session %s build failed: %s", _sid, exc)
                    else:
                        avatar = future.result()
                if avatar is not None:
                    self._dispose_abandoned_avatar(_sid, avatar)
                self._release_build_slot(_sid, _token)

            build.add_done_callback(release_build)
            raise
        except Exception:
            if sessionid in self._cancelled_builds:
                self._release_build_slot(sessionid, build_token)
            else:
                self._build_tokens.pop(sessionid, None)
                self.sessions.pop(sessionid, None)
            raise
        if sessionid in self._cancelled_builds:
            # 构建期间被 close_session/remove_session 回收：清理产物并拒绝写回，
            # 否则已关闭的会话会在 sessions 里“复活”并永久占住 max_session 槽位。
            self._release_build_slot(sessionid, build_token)
            self._dispose_abandoned_avatar(sessionid, avatar_session)
            raise SessionCancelledError(
                f"Session {sessionid} was cancelled while building")
        logger.info('session %s built in %.2fs', sessionid, time.monotonic() - t0)
        self._cancelled_builds.discard(sessionid)
        self._build_tokens.pop(sessionid, None)
        self.sessions[sessionid] = avatar_session
        return sessionid

    def _release_build_slot(self, sessionid: str, build_token: object):
        """构建结束/取消后只清理本次构建留下的占位与令牌。"""
        if self._build_tokens.get(sessionid) is not build_token:
            return
        self._build_tokens.pop(sessionid, None)
        self._cancelled_builds.discard(sessionid)
        if self.sessions.get(sessionid) is None:
            self.sessions.pop(sessionid, None)

    @staticmethod
    def _dispose_abandoned_avatar(sessionid: str, avatar_session: "BaseAvatar"):
        """销毁被放弃的构建产物：停 TTS/渲染/录制，避免孤儿线程与临时文件泄漏。"""
        if avatar_session is None:
            return
        try:
            flush_talk = getattr(avatar_session, "flush_talk", None)
            if callable(flush_talk):
                flush_talk()
        except Exception:
            logger.exception(f"abandoned session {sessionid} flush_talk error")
        try:
            quit_event = getattr(avatar_session, "quit_event", None)
            if quit_event is not None:
                quit_event.set()
        except Exception:
            logger.exception(f"abandoned session {sessionid} quit_event error")
        try:
            close_recording = getattr(avatar_session, "close_recording", None)
            if callable(close_recording):
                close_recording()
        except Exception:
            logger.exception(f"abandoned session {sessionid} close_recording error")
        
    def add_session(self, sessionid: str, avatar_session: "BaseAvatar"):
        """同步添加静态或外部管理的会话（供非服务端入口调用）"""
        if sessionid in self.sessions:
            raise DuplicateSessionError("sessionid already in use")
        self.sessions[sessionid] = avatar_session
        
    def remove_session(self, sessionid: str):
        """销毁会话资源：置位 quit_event，级联停掉 render/推理/合帧/TTS 线程"""
        if sessionid not in self.sessions:
            return
        avatar_session = self.sessions.pop(sessionid, None)
        if avatar_session is None:
            # 构建中占位：标记取消并释放占位；构建结束回调会清理孤儿头像且不再写回。
            if sessionid in self._build_tokens:
                self._cancelled_builds.add(sessionid)
            logger.info(f"Cancelling building session {sessionid}")
            return
        self._cancelled_builds.discard(sessionid)
        logger.info(f"Removing session {sessionid}")
        try:
            quit_event = getattr(avatar_session, "quit_event", None)
            if quit_event is not None:
                try:
                    avatar_session.flush_talk()
                finally:
                    quit_event.set()
        except Exception:
            logger.exception(f"session {sessionid} cleanup error")

# 单例抛出
session_manager = SessionManager()
