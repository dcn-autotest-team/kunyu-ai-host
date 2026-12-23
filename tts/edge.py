import time
import asyncio
import numpy as np
import resampy
import soundfile as sf
import edge_tts
from io import BytesIO

from utils.logger import logger
from .base_tts import BaseTTS, State
from registry import register

@register("tts", "edgetts")
class EdgeTTS(BaseTTS):
    def txt_to_audio(self,msg:tuple[str, dict]):
        text,textevent = msg
        voice = self.opt.REF_FILE or "zh-CN-YunxiaNeural" 
        voicename = textevent.get('tts', {}).get('ref_file',voice) #self.opt.REF_FILE #"zh-CN-YunxiaNeural"
        t = time.time()
        # 每次合成新建的 event loop 必须关闭：否则每句都漏一个 selector/fd，
        # 长时间会议会累积句柄（edge 是最后一级兜底，常被多句连续调用）。
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(asyncio.wait_for(self.__main(voicename, text), timeout=12))
        except asyncio.TimeoutError:
            # Last-level fallback: a hung connection must not silence the rest of
            # the meeting; process_tts is serial, so one stuck sentence blocks all.
            logger.warning('edgetts timed out after 12s; skipping this sentence')
            try:
                self.input_stream.seek(0)
                self.input_stream.truncate(0)
            except Exception:
                pass
        finally:
            try:
                loop.close()
            except Exception:
                logger.debug("edge tts loop close failed", exc_info=True)
        logger.info(f'-------edge tts time:{time.time()-t:.4f}s')
        try:
            if self.input_stream.getbuffer().nbytes<=0: #edgetts err
                logger.error('edgetts err!!!!!')
                return

            self.input_stream.seek(0)
            stream = self.__create_bytes_stream(self.input_stream)
            total = int(stream.shape[0])
            idx = 0
            frames = 0
            while idx < total and self.state == State.RUNNING:
                piece = stream[idx:idx + self.chunk]
                if piece.shape[0] < self.chunk:
                    piece = np.pad(piece, (0, self.chunk - piece.shape[0]))
                idx += self.chunk
                is_first, is_last = frames == 0, idx >= total
                eventpoint = {}
                if is_first:
                    eventpoint = {'status': 'start', 'text': text}
                elif is_last:
                    eventpoint = {'status': 'end', 'text': text}
                eventpoint.update(**textevent)
                self.parent.put_audio_frame(piece, eventpoint)
                frames += 1
            if frames == 1 and self.state == State.RUNNING:
                self.parent.put_audio_frame(
                    np.zeros(self.chunk, dtype=np.float32),
                    {'status': 'end', 'text': text, **textevent})
        finally:
            # 解码/下游异常时也要清空：否则残 audio 会拼进下一句重复播放。
            self.input_stream.seek(0)
            self.input_stream.truncate()

    def __create_bytes_stream(self,byte_stream):
        #byte_stream=BytesIO(buffer)
        stream, sample_rate = sf.read(byte_stream) # [T*sample_rate,] float64
        logger.info(f'[INFO]tts audio stream {sample_rate}: {stream.shape}')
        stream = stream.astype(np.float32)

        if stream.ndim > 1:
            logger.info(f'[WARN] audio has {stream.shape[1]} channels, only use the first.')
            stream = stream[:, 0]
    
        if sample_rate != self.sample_rate and stream.shape[0]>0:
            logger.info(f'[WARN] audio sample rate is {sample_rate}, resampling into {self.sample_rate}.')
            stream = resampy.resample(x=stream, sr_orig=sample_rate, sr_new=self.sample_rate)

        return stream
    
    async def __main(self,voicename: str, text: str):
        try:
            communicate = edge_tts.Communicate(text, voicename)

            #with open(OUTPUT_FILE, "wb") as file:
            first = True
            async for chunk in communicate.stream():
                if first:
                    first = False
                if chunk["type"] == "audio" and self.state==State.RUNNING:
                    #self.push_audio(chunk["data"])
                    self.input_stream.write(chunk["data"])
                    #file.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    pass
        except Exception as e:
            logger.exception('edgetts')
