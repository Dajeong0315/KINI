"""Supervised, reusable local speech process. Audio is carried only in pipes.

The HTTP dispatcher authorizes the account/request before calling this worker.
Native inference remains killable: a deadline retires the entire process. No
HTTP request worker is reused and no user audio/transcript is cached to disk.
"""
import atexit
import logging
import multiprocessing as mp
import threading
import time


def speech_process(pipe):
    logging.disable(logging.CRITICAL)
    try:
        while True:
            operation,data=pipe.recv()
            try:
                if operation=='transcribe':
                    from .local_stt import transcribe_audio_bytes
                    value=transcribe_audio_bytes(data)
                elif operation=='speak':
                    from .local_tts import synthesize_speech_bytes
                    value=synthesize_speech_bytes(data)
                elif operation=='warm':
                    from .local_stt import _load_model
                    from .local_tts import _load_voice
                    _load_model(); _load_voice(); value=True
                else: raise ValueError()
                pipe.send((True,value))
            except Exception:
                pipe.send((False,None))
            finally:
                operation=data=value=None
    except (EOFError,BrokenPipeError,OSError): pass
    finally: pipe.close()


class SpeechWorker:
    def __init__(self):
        self.lock=threading.Lock(); self.process=None; self.pipe=None

    def close(self):
        if self.process:
            if self.process.is_alive(): self.process.terminate()
            self.process.join(timeout=1)
            if self.process.is_alive(): self.process.kill(); self.process.join(timeout=1)
            self.process.close()
        if self.pipe: self.pipe.close()
        self.process=self.pipe=None

    def call(self,operation,data,*,timeout=15):
        if operation not in {'transcribe','speak','warm'}: raise ValueError()
        if operation=='transcribe' and (not isinstance(data,bytes) or not 0<len(data)<=2*1024*1024): raise ValueError()
        if operation=='speak' and (not isinstance(data,str) or not 0<len(data)<=500): raise ValueError()
        if not self.lock.acquire(blocking=False): raise RuntimeError('speech_busy')
        started=time.monotonic()
        try:
            if self.process is None or not self.process.is_alive():
                self.close()
                context=mp.get_context('spawn'); self.pipe,child=context.Pipe()
                self.process=context.Process(target=speech_process,args=(child,),daemon=True)
                self.process.start(); child.close()
            self.pipe.send((operation,data))
            remaining=max(0,min(30,timeout)-(time.monotonic()-started))
            if not self.pipe.poll(remaining):
                self.close(); raise TimeoutError('local_speech_deadline')
            success,value=self.pipe.recv()
            if not success: raise RuntimeError('local_speech_unavailable')
            return value
        except (EOFError,BrokenPipeError,OSError):
            self.close(); raise RuntimeError('local_speech_unavailable') from None
        finally: self.lock.release()


worker=SpeechWorker()
atexit.register(worker.close)
