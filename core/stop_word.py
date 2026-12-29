"""Hear "Mochi, stop" while the assistant is talking.

The microphone is not streamed to the model during a reply, so nothing there can
hear an interruption. macOS has its own speech recogniser; this runs it only while
a reply plays, and requires it to run on this Mac, so no audio leaves it.

It opens the mic a second time, through Apple's voice processing, because that
removes the reply coming back from the speakers. Measured on the plain mic signal,
an echo at 30% of the user's level was already enough to hide the phrase.

Reached through pyobjc-core (already installed for the HUD) rather than another
package. Without the recogniser, permission or macOS, start() returns False and
the INTERRUPT button and ESC work as before.
"""
from __future__ import annotations

import ctypes
import re
import sys
import threading
import time
from typing import Callable

_LINGER = 20.0     # keep the mic open between replies: opening it takes about a second
_PURPOSE_KEY = "NSSpeechRecognitionUsageDescription"
# The recogniser's usual spellings of the name. A bare "stop" is not enough:
# the assistant says that word itself, and the mic hears the speakers.
_STOP = re.compile(r"\bmo+(?:chi\w*|shi\w*|chee|tchi|cchi|cha|\s?chi|\s?she|\s?chee|\s?key)\W+"
                   r"(?:please\W+|ok(?:ay)?\W+)?stop\b", re.I)


def is_stop(text: str) -> bool:
    return bool(_STOP.search(text or ""))


class StopWordListener:
    def __init__(self, on_stop: Callable[[], None], logger: Callable[[str], None] = print):
        self._on_stop, self._log = on_stop, logger
        self._engine = self._request = self._task = None
        self._speaking_at = 0.0    # last time speaking() was called
        self._wake = threading.Event()
        self.running = False

    def start(self) -> bool:
        if sys.platform != "darwin":
            return False
        try:
            import objc
            from Foundation import NSBundle, NSOperationQueue
            # macOS kills a process that asks without stating a purpose.
            if not NSBundle.mainBundle().objectForInfoDictionaryKey_(_PURPOSE_KEY):
                self._log("[Stop word] off: not running as Mochi.app")
                return False
            self._ns: dict = {}
            for name in ("Speech", "AVFAudio"):
                objc.loadBundle(name, self._ns,
                                bundle_path=f"/System/Library/Frameworks/{name}.framework",
                                scan_classes=True)
            objc.registerMetaDataForSelector(
                b"SFSpeechRecognizer", b"requestAuthorization:",
                {"arguments": {2: {"callable": {"retval": {"type": b"v"},
                                                "arguments": {0: {"type": b"^v"}, 1: {"type": b"q"}}}}}})
            objc.registerMetaDataForSelector(
                b"SFSpeechRecognizer", b"recognitionTaskWithRequest:resultHandler:",
                {"arguments": {3: {"callable": {"retval": {"type": b"v"},
                                                "arguments": {0: {"type": b"^v"}, 1: {"type": b"@"},
                                                              2: {"type": b"@"}}}}}})
            objc.registerMetaDataForSelector(
                b"AVAudioNode", b"installTapOnBus:bufferSize:format:block:",
                {"arguments": {5: {"callable": {"retval": {"type": b"v"},
                                                "arguments": {0: {"type": b"^v"}, 1: {"type": b"@"},
                                                              2: {"type": b"@"}}}}}})
            self._ducking = objc.createStructType(
                "Ducking", b"{AVAudioVoiceProcessingOtherAudioDuckingConfiguration=Zq}",
                ["advanced", "level"])
            lib = ctypes.CDLL("/usr/lib/libobjc.dylib")
            lib.sel_registerName.restype = ctypes.c_void_p
            send = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
                ("objc_msgSend", lib))
            channels = lib.sel_registerName(b"floatChannelData")
            # Address of a buffer's first channel; pyobjc-core cannot read it itself.
            self._samples = lambda buf: ctypes.cast(
                send(objc.pyobjc_id(buf), channels), ctypes.POINTER(ctypes.c_void_p))[0]
            from Foundation import NSLocale
            self._rec = self._ns["SFSpeechRecognizer"].alloc().initWithLocale_(
                NSLocale.localeWithLocaleIdentifier_("en-US"))
            if self._rec is None or not self._rec.supportsOnDeviceRecognition():
                self._log("[Stop word] off: no on-device English speech recognition")
                return False
            self._rec.setQueue_(NSOperationQueue.alloc().init())
            self._ns["SFSpeechRecognizer"].requestAuthorization_(self._authorised)
            return True
        except Exception as e:
            self._log(f"[Stop word] off: {e}")
            return False

    def _authorised(self, status) -> None:
        if status != 3:
            self._log("[Stop word] off: allow Mochi under Privacy & Security > Speech Recognition")
            return
        self.running = True
        threading.Thread(target=self._loop, daemon=True, name="StopWord").start()
        self._log("[Stop word] ready: say 'Mochi, stop'")

    def speaking(self) -> None:
        """A reply is playing. Called for every mic block, from a real-time thread."""
        self._speaking_at = time.monotonic()
        if self.running and not self._wake.is_set():
            self._wake.set()

    def _loop(self) -> None:
        import objc
        while True:
            self._wake.wait()
            quiet = time.monotonic() - self._speaking_at
            try:
                with objc.autorelease_pool():
                    if quiet < 0.5:
                        if self._engine is None or not self._engine.isRunning():
                            self._open_mic()       # first reply, or the audio device changed
                        if self._request is None:
                            self._listen()
                    else:
                        self._forget()
                        if quiet > _LINGER:
                            self._wake.clear()
                            self._close_mic()
            except Exception as e:
                self._log(f"[Stop word] {e}")
                self._forget()
                self._close_mic()
                time.sleep(5)
            time.sleep(0.1)

    def _open_mic(self) -> None:
        self._close_mic()
        engine = self._ns["AVAudioEngine"].alloc().init()
        node = engine.inputNode()
        if not node.setVoiceProcessingEnabled_error_(True, None):
            raise RuntimeError("no echo cancellation on this microphone")
        # Voice processing turns other sound down, our own reply included: least amount.
        if node.respondsToSelector_("setVoiceProcessingOtherAudioDuckingConfiguration:"):
            node.setVoiceProcessingOtherAudioDuckingConfiguration_(self._ducking(False, 10))
        rate = node.outputFormatForBus_(0).sampleRate()
        mono = self._ns["AVAudioFormat"].alloc() \
            .initWithCommonFormat_sampleRate_channels_interleaved_(1, rate, 1, False)

        def tap(buf, _when):
            req = self._request
            if req is None:
                return
            n = buf.frameLength()
            out = self._ns["AVAudioPCMBuffer"].alloc().initWithPCMFormat_frameCapacity_(mono, n)
            out.setFrameLength_(n)
            ctypes.memmove(self._samples(out), self._samples(buf), n * 4)
            req.appendAudioPCMBuffer_(out)

        node.installTapOnBus_bufferSize_format_block_(0, 4096, None, tap)
        engine.prepare()
        if not engine.startAndReturnError_(None):
            raise RuntimeError("the microphone did not open")
        self._engine = engine

    def _close_mic(self) -> None:
        engine, self._engine = self._engine, None
        if engine is not None:
            engine.inputNode().removeTapOnBus_(0)
            engine.stop()

    def _listen(self) -> None:
        req = self._ns["SFSpeechAudioBufferRecognitionRequest"].alloc().init()
        req.setShouldReportPartialResults_(True)
        req.setRequiresOnDeviceRecognition_(True)
        req.setContextualStrings_(["Mochi", "Mochi stop"])

        def result(res, err):
            if req is not self._request:
                return                     # a late answer about an earlier reply
            if res is not None and is_stop(str(res.bestTranscription().formattedString())):
                self._request = None
                self._on_stop()
            elif err is not None or res is None or res.isFinal():
                time.sleep(1)              # own queue; keeps a failing recogniser from spinning
                if req is self._request:
                    self._request = None   # the loop starts a new one

        self._request = req
        self._task = self._rec.recognitionTaskWithRequest_resultHandler_(req, result)

    def _forget(self) -> None:
        self._request = None
        if self._task is not None:
            self._task.cancel()
            self._task = None
