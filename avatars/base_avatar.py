###############################################################################
#  Copyright (C) 2024 LiveTalking@lipku https://github.com/lipku/LiveTalking
#  email: lipku@foxmail.com
# 
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#  
#       http://www.apache.org/licenses/LICENSE-2.0
# 
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
###############################################################################
#
#  Avatar 基类 — 合并自 basereal.py，集成到 Async Pipeline
#

import math
from numpy.typing import NDArray
import torch
import numpy as np
import subprocess
from pathlib import Path
import os
import time
import cv2
import glob
import resampy
import queue
from queue import Queue
from threading import Thread, Event, RLock
from io import BytesIO
import soundfile as sf
import asyncio
from enum import Enum
import json
import importlib
import registry

import torch.multiprocessing as mp
from dataclasses import dataclass, field

from av import AudioFrame, VideoFrame
from fractions import Fraction

from utils.logger import logger
from utils.image import read_imgs,mirror_index
from utils.recording import (
    RecordingError, check_recording_space, record_fps, recording_io_error,
    recording_name, recording_workspace,
)


# class State(Enum):
#     INIT=0
#     WAIT=1
#     QUESTION=2
#     ANSWER=3

@dataclass
class AudioFrameData:
    data: NDArray[np.float32]
    type: int = 0  # 默认值
    userdata: dict = field(default_factory=dict)

class BaseAvatar:
    def __init__(self, opt):
        self.opt = opt
        self.sample_rate = 16000
        self.chunk = self.sample_rate // (opt.fps*2) # 320 samples per chunk (20ms)
        self.sessionid = self.opt.sessionid

        self.speaking = False
        self.recording = False
        self._record_lock = RLock()
        self._record_closed = False
        self._record_tmp = None
        self._record_video_pipe = None
        self._record_audio_pipe = None
        self._record_started_at = None
        self._record_stop_at = None
        self._record_audio_samples = 0
        self._record_last_frame = None
        self._record_video_queue = None
        self._record_worker = None
        self._record_write_failed = False
        self.width = self.height = 0

        self.custom_audiotype = 0 # 0: normal, 1: sinlence, >1: custom audio
        self.custom_img_cycle = {}
        self.custom_audio_cycle = {}
        self.custom_audio_index = {}
        self.custom_index = {}
        self.msgqueues = []
        # self.custom_opt = {}
        self.__loadcustom()

        self.batch_size = opt.batch_size
        self.res_frame_queue = Queue(self.batch_size*2)
        self.render_event = Event()

        _tts_modules = {
            'edgetts': 'tts.edge',
            'sensetime': 'tts.sensetime',
            'kuntai': 'tts.kuntai',
            'gpt-sovits': 'tts.sovits',
            'xtts': 'tts.xtts',
            # 'cosyvoice': 'tts.cosyvoice',
            # 'fishtts': 'tts.fish',
            'tencent': 'tts.tencent',
            'doubao': 'tts.doubao',
            # 'indextts2': 'tts.indextts2',
            'azuretts': 'tts.azure',
            'qwentts': 'tts.qwentts',
            'omnitts': 'tts.omnitts'
        }

        if opt.tts in _tts_modules:
            importlib.import_module(_tts_modules[opt.tts])
            self.tts = registry.create("tts", opt.tts, opt=opt, parent=self)
        else:
            logger.error(f"TTS module {opt.tts} not found.")

        _output_modules = {
            'webrtc': 'streamout.webrtc',
            'rtcpush': 'streamout.webrtc',
            'rtmp': 'streamout.rtmp',
            'virtualcam': 'streamout.virtualcam'
        }

        # 初始化 Output 模块
        if opt.transport in _output_modules:
            try:
                importlib.import_module(_output_modules[opt.transport])
                self.output = registry.create("streamout", opt.transport, opt=opt, parent=self)
            except ModuleNotFoundError:
                logger.error(f"Output transport module {_output_modules[opt.transport]} not found.")
        else:
            logger.error(f"Output transport {opt.transport} not found in map.")

    # 如果系统没有使用 pipeline，或者为了向后兼容原来的 ttsreal.py
    def put_msg_txt(self, msg, datainfo:dict={}):
        if hasattr(self, 'tts'):
            self.tts.put_msg_txt(msg, datainfo)
    
    def put_audio_frame(self, audio_chunk:NDArray[np.float32], datainfo:dict={}): # 16khz 20ms pcm
        if hasattr(self, 'asr'):
            self.asr.put_audio_frame(audio_chunk, datainfo)

    def put_audio_file(self, filebyte, datainfo=None):
        self._enqueue_audio_stream(BytesIO(filebyte), datainfo)

    def put_audio_filepath(self, filepath, datainfo=None):
        self._enqueue_audio_stream(filepath, datainfo)

    def _enqueue_audio_stream(self, source, datainfo):
        stream = self.__create_bytes_stream(source)
        if stream.size == 0:
            return
        for index in range(0, stream.size, self.chunk):
            frame = stream[index:index + self.chunk]
            eventpoint = dict(datainfo or {})
            if index == 0:
                eventpoint["status"] = "start"
            elif index + self.chunk >= stream.size:
                eventpoint["status"] = "end"
            if frame.size < self.chunk:
                frame = np.pad(frame, (0, self.chunk - frame.size))
            self.put_audio_frame(frame, eventpoint)
        if stream.size <= self.chunk:
            self.put_audio_frame(np.zeros(self.chunk, dtype=np.float32),
                                 {**(datainfo or {}), "status": "end"})
    
    def __create_bytes_stream(self, byte_stream):
        stream, sample_rate = sf.read(byte_stream) # [T*sample_rate,] float64
        logger.info(f'[INFO]put audio stream {sample_rate}: {stream.shape}')
        stream = stream.astype(np.float32)

        if stream.ndim > 1:
            logger.info(f'[WARN] audio has {stream.shape[1]} channels, only use the first.')
            stream = stream[:, 0]
    
        if sample_rate != self.sample_rate and stream.shape[0] > 0:
            logger.info(f'[WARN] audio sample rate is {sample_rate}, resampling into {self.sample_rate}.')
            stream = resampy.resample(x=stream, sr_orig=sample_rate, sr_new=self.sample_rate)

        return stream

    def flush_talk(self):
        if hasattr(self, 'tts') and hasattr(self.tts, 'flush_talk'):
            self.tts.flush_talk()
        if hasattr(self, 'asr') and hasattr(self.asr, 'flush_talk'):
            self.asr.flush_talk()
        self.custom_audiotype = 0  

    # def flush(self):
    #     self.flush_talk()

    def is_speaking(self) -> bool:
        return self.speaking
    
    def __loadcustom(self):
        if not hasattr(self.opt, 'customopt') or not self.opt.customopt:
            return
        for item in self.opt.customopt:
            logger.info(item)
            input_img_list = glob.glob(os.path.join(item['imgpath'], '*.[jpJP][pnPN]*[gG]'))
            input_img_list = sorted(input_img_list, key=lambda x: int(os.path.splitext(os.path.basename(x))[0]))
            self.custom_img_cycle[item['audiotype']] = read_imgs(input_img_list)
            if item.get('audiopath'):
                self.custom_audio_cycle[item['audiotype']], sample_rate = sf.read(item['audiopath'], dtype='float32')
                self.custom_audio_index[item['audiotype']] = 0
            self.custom_index[item['audiotype']] = 0
            # self.custom_opt[item['audiotype']] = item

    def init_customindex(self):
        self.custom_audiotype = 0
        for key in self.custom_audio_index:
            self.custom_audio_index[key] = 0
        for key in self.custom_index:
            self.custom_index[key] = 0

    def add_msgqueue(self, msgqueue):
        self.msgqueues.append(msgqueue)

    def send_msg(self, msg):
        for q in self.msgqueues:
            q.put(msg)

    def notify(self, eventpoint:dict):
        if eventpoint and eventpoint.get('status'):
            logger.info("notify:%s", eventpoint)
            self.send_msg(json.dumps(eventpoint))

    def start_recording(self):
        with self._record_lock:
            self._start_recording()

    def _start_recording(self):
        if self._record_closed:
            raise RecordingError("数字人会话已关闭，无法录制")
        if self.recording:
            return
        if not self.width or not self.height:
            # 录制容器要先知道画面尺寸才能开 rawvideo 管道；此时点录制只能让操作员等一下。
            raise RecordingError("数字人画面还没出帧，请等画面出现后再开始录制")
        recording = recording_workspace(self.opt.sessionid)
        command = ['ffmpeg',
                    '-y', '-an',
                    '-f', 'rawvideo',
                    '-vcodec','rawvideo',
                    '-pix_fmt', 'bgr24',
                    '-s', "{}x{}".format(self.width, self.height),
                    '-r', str(record_fps()),
                    '-i', '-',
                    '-pix_fmt', 'yuv420p', 
                    '-vcodec', "h264",
                    os.path.join(recording.name, "video.mp4")]

        acommand = ['ffmpeg',
                    '-y', '-vn',
                    '-f', 's16le',
                    '-ac', '1',
                    '-ar', '16000',
                    '-i', '-',
                    '-acodec', 'aac',
                    os.path.join(recording.name, "audio.aac")]
        try:
            self._record_video_pipe = subprocess.Popen(command, stdin=subprocess.PIPE)
            self._record_audio_pipe = subprocess.Popen(acommand, stdin=subprocess.PIPE)
        except Exception as exc:
            if self._record_video_pipe is not None:
                self._record_video_pipe.kill()
                self._finish_encoder(self._record_video_pipe)
                self._record_video_pipe = None
            recording.cleanup()
            if isinstance(exc, OSError):
                raise RecordingError("无法启动录像编码器，请检查 ffmpeg") from exc
            raise
        self._record_write_failed = False
        self._record_started_at = time.perf_counter()
        self._record_stop_at = None
        self._record_audio_samples = 0
        # 1080p x264 可能慢于实时，视频帧必须由独立有界队列 worker 编码，
        # 不能同步 write 在播控/渲染循环里（会卡住主媒体链路）。
        self._record_video_queue = queue.Queue(maxsize=16)
        self._record_worker = Thread(
            target=self._record_video_worker,
            args=(self._record_video_pipe, self._record_video_queue, record_fps()),
            name="record-video", daemon=True)
        last = getattr(self, "_record_last_frame", None)
        if last is not None and hasattr(last, "tobytes"):
            try:
                self._record_video_queue.put_nowait((0.0, last.tobytes()))
            except Exception:
                pass
        self._record_tmp = recording
        self.recording = True
        self._record_worker.start()

    def record_video_data(self, image):
        if not getattr(self, "width", 0):
            self.height, self.width, _ = image.shape
        self._record_last_frame = image
        if not self.recording:
            return
        frames = getattr(self, "_record_video_queue", None)
        if frames is None:
            return
        data = image.tobytes() if hasattr(image, "tobytes") else image
        started = getattr(self, "_record_started_at", None)
        elapsed = max(0.0, time.perf_counter() - started) if started else 0.0
        try:
            frames.put_nowait((elapsed, data))
        except queue.Full:
            if not self._record_write_failed:
                logger.error("Recording video queue full; aborting segment")
            self._record_write_failed = True

    def _record_video_worker(self, encoder, frames, fps):
        """Encode queued frames on the container's clock without stalling callers.

        Frames are stamped with their send time; missing slots (25fps stall
        frames in a 30fps container, or idle gaps) reuse the last picture so
        the video duration follows wall time instead of source cadence.
        """
        written = 0
        last_data = None
        started = getattr(self, "_record_started_at", None) or time.perf_counter()
        try:
            while True:
                item = frames.get()
                if item is None:
                    break
                elapsed, data = item
                slot = max(0, int(round(elapsed * fps)))
                if written == 0:
                    for _ in range(slot + 1):
                        if not self._write_record_encoder(data, encoder):
                            return
                    written = slot + 1
                    last_data = data
                    continue
                if slot < written:
                    continue
                while written < slot:
                    if not self._write_record_encoder(last_data, encoder):
                        return
                    written += 1
                if not self._write_record_encoder(data, encoder):
                    return
                written += 1
                last_data = data
            if last_data is not None:
                stop_at = getattr(self, "_record_stop_at", None) or time.perf_counter()
                target = max(written, int(round((stop_at - started) * fps)))
                while written < target:
                    if not self._write_record_encoder(last_data, encoder):
                        return
                    written += 1
        except Exception:
            self._record_write_failed = True
            logger.exception("Recording video worker failed")

    def _write_record_encoder(self, data, encoder):
        if encoder is None:
            return False
        if getattr(encoder.stdin, "closed", False) is True:
            return False
        try:
            encoder.stdin.write(data)
            return True
        except (OSError, ValueError):
            self._record_write_failed = True
            logger.exception("Recording encoder stopped accepting frames")
            try:
                encoder.stdin.close()
            except OSError:
                pass
            return False

    def _write_record_audio_silence_locked(self, samples, encoder):
        remaining = int(samples)
        while remaining > 0:
            n = min(3200, remaining)
            data = np.zeros(n, dtype=np.int16).tobytes()
            if not self._write_record_encoder(data, encoder):
                return
            self._record_audio_samples += n
            remaining -= n

    def _pad_record_audio_locked(self, now, encoder):
        started = getattr(self, "_record_started_at", None)
        if started is None or encoder is None:
            return
        target = int(max(0.0, now - started) * 16000)
        deficit = target - getattr(self, "_record_audio_samples", 0)
        chunk = getattr(self, "chunk", 320) or 320
        if deficit >= chunk:
            self._write_record_audio_silence_locked(deficit, encoder)

    def record_audio_data(self, frame):
        if not self.recording:
            return
        with self._record_lock:
            encoder = self._record_audio_pipe
            if not self.recording or encoder is None:
                return
            self._pad_record_audio_locked(time.perf_counter(), encoder)
            size = getattr(frame, "size", None)
            if size is None:
                try:
                    size = len(frame)
                except TypeError:
                    size = 0
            data = frame.tobytes() if hasattr(frame, "tobytes") else frame
            if self._write_record_encoder(data, encoder):
                self._record_audio_samples = (
                    getattr(self, "_record_audio_samples", 0) + int(size))

    def _record_frame(self, frame, encoder_attr):
        if not self.recording:
            return
        with self._record_lock:
            encoder = getattr(self, encoder_attr)
            if not self.recording or encoder is None:
                return
            data = frame.tobytes() if hasattr(frame, "tobytes") else frame
            self._write_record_encoder(data, encoder)

    def _stop_record_worker(self, video_pipe):
        worker = getattr(self, "_record_worker", None)
        frames = getattr(self, "_record_video_queue", None)
        if worker is not None:
            if frames is not None:
                deadline = time.monotonic() + 5.0
                while worker.is_alive() and time.monotonic() < deadline:
                    try:
                        frames.put(None, timeout=0.05)
                        break
                    except queue.Full:
                        if self._record_write_failed:
                            break
            worker.join(timeout=5.0)
            if worker.is_alive():
                self._record_write_failed = True
                logger.error("Recording video worker timed out; aborting segment")
                try:
                    if video_pipe is not None:
                        video_pipe.kill()
                except OSError:
                    pass
                worker.join(timeout=2.0)
        if frames is not None:
            while True:
                try:
                    frames.get_nowait()
                except queue.Empty:
                    break
        self._record_worker = None
        self._record_video_queue = None

    def _pad_record_audio_tail_locked(self):
        started = getattr(self, "_record_started_at", None)
        if started is None or not getattr(self, "_record_audio_samples", 0):
            return
        encoder = getattr(self, "_record_audio_pipe", None)
        if encoder is None:
            return
        stop_at = getattr(self, "_record_stop_at", None) or time.perf_counter()
        target = int(max(0.0, stop_at - started) * 16000)
        deficit = target - self._record_audio_samples
        if deficit > 0:
            self._write_record_audio_silence_locked(deficit, encoder)

    @staticmethod
    def _finish_encoder(encoder):
        try:
            encoder.stdin.close()
        except OSError:
            pass
        try:
            return encoder.wait(timeout=10)
        except subprocess.TimeoutExpired:
            encoder.kill()
            return encoder.wait()

    def stop_recording(self):
        with self._record_lock:
            if not self.recording:
                return
            self.recording = False
            self._record_stop_at = time.perf_counter()
            recording, self._record_tmp = self._record_tmp, None
            audio_pipe, video_pipe = self._record_audio_pipe, self._record_video_pipe
            try:
                self._stop_record_worker(video_pipe)
                self._pad_record_audio_tail_locked()
                audio_status = self._finish_encoder(audio_pipe)
                video_status = self._finish_encoder(video_pipe)
                if self._record_write_failed:
                    raise RecordingError("录制写入中断，本段录像未保存，请检查录像盘和编码器")
                if audio_status or video_status:
                    raise RecordingError(
                        "录制编码器异常退出（ffmpeg %s），本段录像未保存"
                        % (audio_status or video_status))
                audio = os.path.join(recording.name, "audio.aac")
                video = os.path.join(recording.name, "video.mp4")
                # Pin the destination to the workspace's original volume,
                # even if the configured symlink changes during recording.
                target = Path(recording.name).parent / recording_name(self.opt.sessionid)
                if not self._has_stream(video):
                    raise RecordingError("录制期间没有采到画面（开始录制时画面还没出帧），本段录像未保存")
                if not self._has_stream(audio):
                    # 只有画面时退化成无声录像：整段丢掉不如留一份素材给操作员。
                    os.replace(video, target)
                    logger.warning("录制只有画面没有声音，已保存无声录像 %s", target)
                    return
                # Both input streams still exist while ffmpeg writes the mux.
                check_recording_space(recording.name, os.path.getsize(audio) + os.path.getsize(video))
                combined = os.path.join(recording.name, "combined.mp4")
                try:
                    subprocess.run([
                        "ffmpeg", "-y", "-i", audio,
                        "-i", video,
                        "-c:v", "copy", "-c:a", "copy", combined,
                    ], check=True, timeout=30, capture_output=True, text=True)
                except subprocess.CalledProcessError as exc:
                    # ffmpeg stderr may contain absolute storage paths.
                    raise RecordingError("音视频合流失败，本段录像未保存，请检查录像盘和编码器") from exc
                except subprocess.TimeoutExpired as exc:
                    raise RecordingError("音频视频合流超时，本段录像未保存") from exc
                if not self._has_stream(combined):
                    raise RecordingError("合流未生成有效文件，本段录像未保存")
                os.replace(combined, target)
            except OSError as exc:
                # No cross-volume copy fallback: a previous MP4 must stay whole.
                raise recording_io_error(exc) from exc
            finally:
                self._record_audio_pipe = self._record_video_pipe = None
                try:
                    recording.cleanup()
                except OSError:
                    logger.exception("Recording workspace cleanup failed")

    @staticmethod
    def _has_stream(path: str) -> bool:
        try:
            return os.path.getsize(path) > 0
        except FileNotFoundError:
            return False

    def close_recording(self):
        with self._record_lock:
            self._record_closed = True
            try:
                self.stop_recording()
            except RecordingError as exc:
                # 会话收尾时没有操作员可回答，只记一条警告，不让清理流程抛异常。
                logger.warning("录制在会话收尾时未能保存：%s", exc)

    # def mirror_index(self, size, index):
    #     turn = index // size
    #     res = index % size
    #     if turn % 2 == 0:
    #         return res
    #     else:
    #         return size - res - 1 
    
    def get_custom_audio_stream(self, audiotype):
        idx = self.custom_audio_index[audiotype]
        stream = self.custom_audio_cycle[audiotype][idx:idx+self.chunk]
        self.custom_audio_index[audiotype] += self.chunk
        if self.custom_audio_index[audiotype] >= self.custom_audio_cycle[audiotype].shape[0]:
            self.custom_audiotype = 1
        return stream
    
    def set_custom_state(self, audiotype, reinit=True):
        print('set_custom_state:', audiotype)
        if self.custom_audio_index.get(audiotype) is None:
            return
        self.custom_audiotype = audiotype
        if reinit:
            self.custom_audio_index[audiotype] = 0
            self.custom_index[audiotype] = 0

    # ========================== 核心渲染及 Pipeline 桥接 ==========================
    def get_avatar_length(self):
        if hasattr(self, 'frame_list_cycle'):
            return len(self.frame_list_cycle)
        return 1
        
    def inference(self, quit_event):
        length = self.get_avatar_length()
        index = 0
        count = 0
        counttime = 0
        last_speaking = False

        # syncnet_T = 12  # 时间步
        # weight_dtype = torch.float16  # 数据类型
        # infernum = 0
        logger.info('start inference')
        while not quit_event.is_set():
            starttime = time.perf_counter()
            audiofeat_batch = []
            try:
                audiofeat_batch = self.asr.feat_queue.get(block=True, timeout=1)
            except queue.Empty:
                continue
                
            is_all_silence = True
            audio_frames: list[AudioFrameData] = []
            for _ in range(self.batch_size * 2):
                audioframe:AudioFrameData = self.asr.output_queue.get()
                if audioframe.type == 0:
                    is_all_silence = False               
                audio_frames.append(audioframe)

             # 检测状态变化
            current_speaking = not is_all_silence

            if is_all_silence: #全为静音数据，只需要取fullimg，不需要推理
                for i in range(self.batch_size):
                    idx = mirror_index(length, index)
                    self.res_frame_queue.put((None, audio_frames[i*2:i*2+2], idx))
                    index = index + 1
            else:
                if current_speaking and not last_speaking and self.custom_index.get(1) is not None: #从静音到说话切换,并且有自定义静态视频
                    index = 0
                t = time.perf_counter()

                pred = self.inference_batch(index, audiofeat_batch)

                counttime += (time.perf_counter() - t)
                count += self.batch_size
                if count >= 100:
                    logger.info(f"------actual avg infer fps:{count/counttime:.4f}")
                    count = 0
                    counttime = 0
                for i, res_frame in enumerate(pred):
                    self.res_frame_queue.put((res_frame, audio_frames[i*2:i*2+2], mirror_index(length, index)))
                    index = index + 1
                    
            if current_speaking != last_speaking:
                logger.info(f"inference 状态切换：{'说话' if last_speaking else '静音'} → {'说话' if current_speaking else '静音'}")
                last_speaking = current_speaking         
        logger.info('baseavatar inference thread stop')

    def process_frames(self,quit_event):
        enable_transition = False  # 设置为False禁用过渡效果，True启用
        
        _last_speaking = False
        _transition_start = time.time()
        if enable_transition:
            _transition_duration = 0.1  # 过渡时间
            _last_silent_frame = None  # 静音帧缓存
            _last_speaking_frame = None  # 说话帧缓存

        self.output.start()
        
        while not quit_event.is_set():
            try:
                audio_frames: list[AudioFrameData]
                res_frame,audio_frames,idx = self.res_frame_queue.get(block=True, timeout=1)
            except queue.Empty:
                continue
            
            # 检测状态变化
            current_speaking = not (audio_frames[0].type!=0 and audio_frames[1].type!=0)
            if current_speaking != _last_speaking:
                logger.info(f"状态切换：{'说话' if _last_speaking else '静音'} → {'说话' if current_speaking else '静音'}")
                _transition_start = time.time()
            _last_speaking = current_speaking

            if audio_frames[0].type!=0 and audio_frames[1].type!=0: #全为静音数据，只需要取fullimg
                self.speaking = False
                audiotype = audio_frames[0].type
                if self.custom_index.get(audiotype) is not None: #有自定义视频
                    mirindex = mirror_index(len(self.custom_img_cycle[audiotype]),self.custom_index[audiotype])
                    target_frame = self.custom_img_cycle[audiotype][mirindex]
                    self.custom_index[audiotype] += 1
                else:
                    target_frame = self.frame_list_cycle[idx]
                
                if enable_transition:
                    # 说话→静音过渡
                    if time.time() - _transition_start < _transition_duration and _last_speaking_frame is not None:
                        alpha = min(1.0, (time.time() - _transition_start) / _transition_duration)
                        combine_frame = cv2.addWeighted(_last_speaking_frame, 1-alpha, target_frame, alpha, 0)
                    else:
                        combine_frame = target_frame
                    # 缓存静音帧
                    _last_silent_frame = combine_frame.copy()
                else:
                    combine_frame = target_frame
            else:
                self.speaking = True
                try:
                    current_frame = self.paste_back_frame(res_frame,idx)
                except Exception as e:
                    logger.warning(f"paste_back_frame error: {e}")
                    continue
                if enable_transition:
                    # 静音→说话过渡
                    if time.time() - _transition_start < _transition_duration and _last_silent_frame is not None:
                        alpha = min(1.0, (time.time() - _transition_start) / _transition_duration)
                        combine_frame = cv2.addWeighted(_last_silent_frame, 1-alpha, current_frame, alpha, 0)
                    else:
                        combine_frame = current_frame
                    # 缓存说话帧
                    _last_speaking_frame = combine_frame.copy()
                else:
                    combine_frame = current_frame

            # 上游 LiveTalking 角标默认关闭，避免对外演示带第三方项目名；需要时设 LIVETALKING_WATERMARK=1。
            if os.environ.get("LIVETALKING_WATERMARK", "0") == "1":
                cv2.putText(combine_frame, "LiveTalking", (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.3, (128,128,128), 1)
            
            # 使用统一输出接口推送视频帧
            self.output.push_video_frame(combine_frame)
            self.record_video_data(combine_frame)

            for audio_frame in audio_frames:
                #frame,type,eventpoint = audio_frame
                frame = (audio_frame.data * 32767).astype(np.int16)

                # 使用统一输出接口推送音频帧
                self.output.push_audio_frame(frame, audio_frame.userdata)
                self.record_audio_data(frame)
                
            # if self.opt.transport == 'virtualcam' and hasattr(self.output, '_cam') and self.output._cam:
            #     self.output._cam.sleep_until_next_frame()

        self.output.stop()
        logger.info('baseavatar process_frames thread stop') 

    def render(self,quit_event):
        self.quit_event = quit_event
        
        self.init_customindex()
        self.tts.render(quit_event)

        infer_quit_event = mp.Event()
        infer_thread = Thread(target=self.inference, args=(infer_quit_event,))
        infer_thread.start()
        
        process_quit_event = Event()
        process_thread = Thread(target=self.process_frames, args=(process_quit_event,))
        process_thread.start()

        count=0
        totaltime=0
        _starttime=time.perf_counter()
        _totalframe=0
        while not quit_event.is_set(): 
            t = time.perf_counter()
            self.asr.run_step()

            buffer_size = self.output.get_buffer_size() if hasattr(self.output, 'get_buffer_size') else 0
            if buffer_size >= 5:
                logger.debug('sleep qsize=%d', buffer_size)
                time.sleep(0.04 * buffer_size * 0.8)
        logger.info('baseavatar render thread stop')

        infer_quit_event.set()
        infer_thread.join()

        process_quit_event.set()
        process_thread.join()

