"""Per-guild FIFO playback, independent of database and recommendation internals."""

import asyncio
import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Awaitable, Callable, Literal
from uuid import uuid4

import discord

from bot.queue import MusicQueue, Track
from bot.track_provider import RandomTrackProvider, TrackProvider

LOG = logging.getLogger(__name__)
PlaybackStatus = Literal["finished", "skipped", "stopped", "error"]


@dataclass(frozen=True)
class PlaybackOutcome:
    discord_user_id: int
    track: Track
    status: PlaybackStatus
    listened_seconds: float
    event_id: str = field(default_factory=lambda: uuid4().hex)


class CountingOpusAudio(discord.FFmpegOpusAudio):
    """Count generated Opus frames; this does not prove listener receipt."""

    def __init__(self, path: Path) -> None:
        self.frames_read = 0
        # Do not supply codec='libopus': discord.py 2.7.1 interprets that as copy.
        super().__init__(source=str(path), executable="ffmpeg", bitrate=128,
                         options="-vn -loglevel warning")

    def read(self) -> bytes:
        frame = super().read()
        if frame:
            self.frames_read += 1
        return frame

    def cleanup(self) -> None:
        # discord.py 2.7.1 can leave stdout open if FFmpeg has already exited.
        stdout = getattr(getattr(self, "_process", None), "stdout", None)
        try:
            super().cleanup()
        finally:
            if stdout is not None:
                stdout.close()


class MusicPlayer:
    TARGET_SIZE = MusicQueue.AUTOMATIC_LIMIT
    REFILL_THRESHOLD = 1
    PROVIDER_TIMEOUT = 15.0
    CONNECTION_POLL = 0.25

    def __init__(self, voice: discord.VoiceClient,
                 text_channel: discord.abc.Messageable, owner_id: int,
                 provider: TrackProvider | None = None, *,
                 on_outcome: Callable[[PlaybackOutcome], Awaitable[None]] | None = None,
                 mode: Literal["random", "recommendation"] = "random") -> None:
        self.voice = voice
        self.voice_channel = voice.channel
        self.text_channel = text_channel
        self.owner_id = owner_id
        self.provider = provider if provider is not None else RandomTrackProvider()
        self.mode = mode
        self.on_outcome = on_outcome
        self._feedback_task: asyncio.Task[None] | None = None
        self.queue = MusicQueue()
        self.current: Track | None = None
        self.source: CountingOpusAudio | None = None
        self.last_error: str | None = None
        self.last_outcome: PlaybackOutcome | None = None
        self.active = False
        self.autoplay = False
        self.task: asyncio.Task[None] | None = None
        self._fill_task: asyncio.Task[None] | None = None
        self._removed_track_ids: set[str] = set()
        self._generation = 0
        self._wake = asyncio.Event()
        self._finished: asyncio.Future[Exception | None] | None = None
        self._interruption: PlaybackStatus | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self, *, autoplay: bool = True) -> None:
        if self.running:
            raise RuntimeError("Player already running")
        self.active = True
        self.autoplay = autoplay
        self._removed_track_ids.clear()
        self.task = asyncio.create_task(self._run())

    def _invalidate_fill(self) -> None:
        self._generation += 1
        if self._fill_task is not None:
            self._fill_task.cancel()
            self._fill_task = None
        self._wake.set()

    def clear_queue(self) -> int:
        self.autoplay = False
        self._invalidate_fill()
        return self.queue.clear()

    def enable_autoplay(self) -> None:
        self.autoplay = True
        self._wake.set()
        if not self.running:
            self.start()
        elif self.active and self.queue.automatic_count <= self.REFILL_THRESHOLD:
            self._request_fill()

    def enqueue_manual(self, track: Track) -> int:
        """Atomically append/promote a manual request without interrupting current audio."""
        if self.running and not self.active:
            raise ValueError("Playback is ending. Use /play again.")
        if self.queue.manual_count >= self.queue.MANUAL_LIMIT:
            raise ValueError(f"Manual queue is full ({self.queue.MANUAL_LIMIT} upcoming tracks).")
        self.queue.add(replace(track, source="manual"))
        self._removed_track_ids.discard(track.track_id)
        self._wake.set()
        if self.active and self.autoplay and self.queue.automatic_count <= self.REFILL_THRESHOLD:
            self._request_fill()
        return self.queue.manual_count

    def remove(self, position: int) -> Track | None:
        track = self.queue.remove(position)
        if track is not None:
            # A pending/future automatic fill must not undo an explicit removal.
            self._removed_track_ids.add(track.track_id)
            self._wake.set()
            if self.active and self.autoplay and self.queue.automatic_count <= self.REFILL_THRESHOLD:
                self._request_fill()
        return track

    async def stop(self) -> None:
        self.active = False
        self.clear_queue()
        self._interruption = "stopped"
        if self.voice.is_playing() or self.voice.is_paused():
            self.voice.stop()
        if self.running and self.task is not asyncio.current_task():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self._feedback_task is not None:
            await asyncio.shield(self._feedback_task)

    def skip(self) -> bool:
        if (not self.active or self._interruption is not None
                or self._finished is None or self._finished.done()
                or not (self.voice.is_playing() or self.voice.is_paused())):
            return False
        self._interruption = "skipped"
        self.voice.stop()
        return True

    def pause(self) -> bool:
        if not self.active or self._interruption or not self.voice.is_playing():
            return False
        self.voice.pause()
        return True

    def resume(self) -> bool:
        if not self.active or self._interruption or not self.voice.is_paused():
            return False
        self.voice.resume()
        return True

    async def _announce(self, message: str) -> None:
        try:
            await self.text_channel.send(message, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            LOG.warning("Unable to send playback message", exc_info=True)

    @property
    def excluded_track_ids(self) -> set[str]:
        return self._excluded()

    def _excluded(self) -> set[str]:
        return (self.queue.ids() | self._removed_track_ids
                | ({self.current.track_id} if self.current else set()))

    def _request_fill(self) -> asyncio.Task[None]:
        if self._fill_task is None:
            self._fill_task = asyncio.create_task(self._fill(self._generation))
        return self._fill_task

    async def _fill(self, generation: int) -> None:
        try:
            limit = self.TARGET_SIZE - self.queue.automatic_count
            if limit <= 0:
                return
            async with asyncio.timeout(self.PROVIDER_TIMEOUT):
                tracks = await self.provider.get_tracks(self.owner_id, limit, self._excluded())
            if generation != self._generation or not self.active or not self.autoplay:
                return
            # Recheck at commit time: current/queue may have changed during the await.
            for track in tracks[:limit]:
                if self.queue.automatic_count >= self.TARGET_SIZE:
                    break
                if track.source != "manual" and track.track_id not in self._excluded():
                    self.queue.add(track)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if generation == self._generation:
                self.last_error = f"Track provider failed: {exc}"
                # Drain already queued tracks; the owner can explicitly retry.
                self.autoplay = False
                LOG.exception("Track provider failed")
                await self._announce("⚠️ Track selection failed. Autoplay disabled; use /playrandom to retry.")
        finally:
            if self._fill_task is asyncio.current_task():
                self._fill_task = None
            self._wake.set()

    async def _next_track(self) -> Track | None:
        track = self.queue.pop()
        if track is not None or not self.autoplay:
            return track
        while self.active and self.autoplay:
            generation = self._generation
            fill = self._request_fill()
            while self.active and self._fill_task is fill:
                track = self.queue.pop()
                if track is not None:
                    return track
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), self.CONNECTION_POLL)
                except TimeoutError:
                    if not self.voice.is_connected():
                        self.active = False
                        return None
            track = self.queue.pop()
            if track is not None:
                return track
            if generation != self._generation:
                continue
            return None
        return self.queue.pop() if self.active else None

    async def _create_source(self, path: Path) -> CountingOpusAudio:
        # Keep the executor Future separate from tasks cancelled at loop shutdown,
        # so its eventual result can still be cleaned up after worker cancellation.
        creation = asyncio.get_running_loop().run_in_executor(None, CountingOpusAudio, path)
        try:
            return await asyncio.shield(creation)
        except asyncio.CancelledError:
            # A subprocess created after cancellation still needs an owner to reap it.
            def cleanup(done: asyncio.Future[CountingOpusAudio]) -> None:
                try:
                    done.result().cleanup()
                except Exception:
                    LOG.exception("Unable to create/clean up cancelled audio source")
            creation.add_done_callback(cleanup)
            raise

    async def _play_track(self, track: Track) -> PlaybackStatus:
        source = None
        handed_to_voice = False
        status: PlaybackStatus = "error"
        self._interruption = None
        loop = asyncio.get_running_loop()
        finished: asyncio.Future[Exception | None] = loop.create_future()
        self._finished = finished

        def resolve(error: Exception | None) -> None:
            if not finished.done():
                finished.set_result(error)

        def after(error: Exception | None) -> None:
            # The audio thread must never mutate asyncio objects directly.
            if not loop.is_closed():
                loop.call_soon_threadsafe(resolve, error)

        try:
            if not await asyncio.to_thread(track.path.is_file):
                raise OSError("Audio file no longer exists")
            source = await self._create_source(track.path)
            self.source = source
            self.voice.play(source, after=after)
            handed_to_voice = True
            name = discord.utils.escape_markdown(track.title)[:200]
            details = ""
            if track.requested_algorithm:
                details = f" Requested: {track.requested_algorithm}; actual: {track.algorithm}."
                if track.fallback_reason:
                    details += f" Fallback: {track.fallback_reason[:220]}"
            await self._announce(f"🎵 Now playing: **{name}**{details}")
            while not finished.done():
                if not self.voice.is_connected():
                    self._interruption = "stopped"
                    self.voice.stop()
                    break
                await asyncio.wait({finished}, timeout=self.CONNECTION_POLL)
            if self._interruption is None and not self.voice.is_connected():
                self._interruption = "stopped"
            if self._interruption is not None:
                status = self._interruption
            elif finished.result() is not None:
                raise discord.ClientException(str(finished.result()))
            elif source.frames_read == 0:
                raise discord.ClientException("FFmpeg produced no Opus frames")
            else:
                status = "finished"
            if status != "error":
                self.last_error = None
        except asyncio.CancelledError:
            status = "stopped"
            self.voice.stop()
            raise
        except Exception as exc:
            if handed_to_voice:
                self.voice.stop()
            self.last_error = str(exc)
            LOG.exception("Unable to play track %s", track.track_id)
        finally:
            if source is not None and not handed_to_voice:
                source.cleanup()
            # After voice.play succeeds, discord.py's audio thread owns cleanup.
            finished.cancel()
            self._finished = None
            self.source = None
            self.last_outcome = PlaybackOutcome(
                self.owner_id, track, status,
                source.frames_read * 0.02 if source is not None else 0.0,
            )
            LOG.info("Playback outcome: %s", self.last_outcome)
            if self.on_outcome is not None:
                self._feedback_task = asyncio.create_task(self._emit_outcome(self.last_outcome))
                await asyncio.shield(self._feedback_task)
        return status

    async def _emit_outcome(self, outcome: PlaybackOutcome) -> None:
        try:
            async with asyncio.timeout(5):
                await self.on_outcome(outcome)
        except Exception:
            LOG.exception("Unable to deliver playback feedback for event %s", outcome.event_id)

    async def _run(self) -> None:
        failures = 0
        try:
            while self.active and self.voice.is_connected():
                track = await self._next_track()
                if track is None or not self.active or not self.voice.is_connected():
                    notify_empty = self.active and self.autoplay and self.voice.is_connected()
                    self.active = False
                    if notify_empty:
                        await self._announce("⚠️ No playable tracks are available for this session.")
                    break
                self.current = track
                if self.autoplay and self.queue.automatic_count <= self.REFILL_THRESHOLD:
                    self._request_fill()
                status = await self._play_track(track)
                self.current = None
                if status == "error":
                    failures += 1
                    if failures >= 3:
                        self.active = False
                        await self._announce("⚠️ Playback stopped after 3 consecutive errors.")
                        break
                    await asyncio.sleep(0.25)
                else:
                    failures = 0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            LOG.exception("Player failed")
        finally:
            self.active = False
            self.clear_queue()
            self.current = None
            self.source = None
            LOG.info("Music player stopped")
