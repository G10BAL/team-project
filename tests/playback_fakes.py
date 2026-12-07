"""Deterministic voice/audio doubles; these do not connect to Discord."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock


async def eventually(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.001)


class FakeSource:
    def __init__(self, path):
        self.path = path
        self.frames_read = 50
        self.cleaned = 0

    def cleanup(self):
        self.cleaned += 1


class FakeVoice:
    def __init__(self, channel=None):
        self.channel = channel
        self.guild = SimpleNamespace(me=None)
        self.connected = True
        self.playing = False
        self.paused = False
        self.source = None
        self.after = None
        self.played = []
        self.disconnect = AsyncMock(side_effect=self._disconnect)

    async def _disconnect(self, **kwargs):
        self.connected = False
        self.stop()

    def is_connected(self):
        return self.connected

    def is_playing(self):
        return self.playing

    def is_paused(self):
        return self.paused

    def play(self, source, *, after):
        if self.playing or self.paused:
            raise AssertionError("Overlapping voice playback")
        self.source = source
        self.after = after
        self.played.append(source.path)
        self.playing = True

    def finish(self, error=None, threaded=False):
        self.playing = self.paused = False
        callback, self.after = self.after, None
        source, self.source = self.source, None
        if callback is not None:
            def complete():
                callback(error)
                source.cleanup()
            if threaded:
                thread = threading.Thread(target=complete)
                thread.start()
                thread.join()
            else:
                complete()

    def stop(self):
        self.finish()

    def pause(self):
        self.playing = False
        self.paused = True

    def resume(self):
        self.paused = False
        self.playing = True
