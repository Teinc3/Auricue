import array
import asyncio
import tempfile
import wave
from collections.abc import AsyncIterator
from sounddevice import (
    CallbackFlags,
    CoreAudioSettings,
    RawInputStream,
    RawOutputStream,
    query_devices,
)

from ..logger import logger


class BluetoothAdapter:
    """Mock Bluetooth adapter with device microphone"""

    def __init__(
        self, device_in: int | None = None, device_out: int | None = None,
        sample_rate: int = 16000, chunk_size: int = 1600
    ):
        self.device_in = device_in
        self.device_out = device_out
        self.sample_rate = sample_rate
        self.chunk_size = chunk_size

        self._stream_out: RawOutputStream | None = None

    def select_devices(self) -> None:
        """Prompt CLI user to select audio input and output devices."""

        print(query_devices())
        self.device_in = int(input("Select input device ID: ").strip())
        self.device_out = int(input("Select output device ID: ").strip())

    async def read_stream(self) -> AsyncIterator[bytes]:
        """Read raw 16-bit mono PCM chunks from the host microphone."""

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes] = asyncio.Queue()

        def _callback(
            data: bytes, frames: int, time_info: object, status: CallbackFlags
        ):
            loop.call_soon_threadsafe(queue.put_nowait, bytes(data))

        stream = RawInputStream(
            device=self.device_in, samplerate=self.sample_rate,
            blocksize=self.chunk_size, channels=1, dtype="int16",
            callback=_callback
        )
        with stream:
            while True:
                yield await queue.get()

    async def write_chunk(
        self, data: bytes, right: bool | None = None, vol: float = 1.0
    ) -> None:
        """Send audio bytes back to the earpiece."""

        if vol != 1.0:
            samples = array.array("h", data)
            data = array.array("h", (int(s * vol) for s in samples)).tobytes()

        settings = (
            None if right is None
            else CoreAudioSettings(channel_map=[-1, 0] if right else [0, -1])
        )

        def _play() -> None:
            stream = RawOutputStream(
                device=self.device_out, samplerate=self.sample_rate,
                channels=1, dtype="int16", extra_settings=settings
            )
            self._stream_out = stream
            try:
                with stream:
                    stream.write(data)
            except Exception as e:
                stream.abort()
                logger.exception("Error writing to earpiece output stream", e)
            finally:
                self._stream_out = None

        await asyncio.to_thread(_play)

    async def speak(
        self, text: str, right: bool | None = None, vol: float = 1.0
    ) -> None:
        """Synthesize text via macOS say and play on the output device."""

        with tempfile.NamedTemporaryFile(suffix=".wav") as tmp:
            proc = await asyncio.create_subprocess_exec(
                "say", "-o", tmp.name,
                f"--data-format=LEI16@{self.sample_rate}", text
            )
            await proc.wait()
            with wave.open(tmp.name, "rb") as wf:
                data = wf.readframes(wf.getnframes())
        await self.write_chunk(data, right=right, vol=vol)

    def cancel(self) -> None:
        """Cancel any ongoing TTS playback by sending silence."""

        if self._stream_out is not None:
            self._stream_out.abort()

if __name__ == "__main__":
    import time

    async def main() -> None:
        adapter = BluetoothAdapter()

        # 1. Cancel when idle should be a safe no-op
        adapter.cancel()

        # 2. Start a long TTS utterance in the background
        text = (
            "This is a long test sentence to verify that cancelling "
            "sounddevice playback cuts off audio immediately."
        )
        task = asyncio.create_task(adapter.speak(text))

        # Wait for `say` to finish so `RawOutputStream.write` is active
        while adapter._stream_out is None and not task.done():
            await asyncio.sleep(0.05)

        await asyncio.sleep(0.5)  # let ~0.5s play so you can hear the cut-off
        t_cancel = time.monotonic()
        adapter.cancel()
        await task
        stop_ms = (time.monotonic() - t_cancel) * 1000

        assert adapter._stream_out is None, "Stream reference leaked"
        assert stop_ms < 500, f"Cancel took too long: {stop_ms:.0f}ms"
        print(f"Cancelled cleanly in {stop_ms:.0f}ms")

        # 3. Verify the adapter still works for subsequent playback
        await adapter.speak("Playback recovered.")

    asyncio.run(main())


__all__ = ["BluetoothAdapter"]
