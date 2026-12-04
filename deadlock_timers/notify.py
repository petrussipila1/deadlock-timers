"""Audio cues: Windows SAPI voice (via pywin32 COM) with a beep fallback.

Runs on its own thread so a slow TTS call can never stall the overlay tick.
Alerts arriving together are merged into one sentence. The SAPI speaker is created
lazily on that thread the first time voice is enabled (so toggling voice on later
works); if that fails, `.voice_error` says why and alerts fall back to the beep.
`click()` plays a short distinct confirmation tone for every successful mark.
Every callout is preceded by the same soft chime (see NOTIFY_POLICY); WHICH events
get a callout at all is decided by the attention budget in rules.py (audio_at).
"""
import io
import math
import queue
import struct
import threading
import wave

CLICK = object()                       # queue sentinel for the confirmation tone
NOTIFY_POLICY = {
    "version": "2026-11-28b",
    "speech_rate": 2,
    # ONE cue sound for every callout (player feedback: cues needn't be distinct, they must be rare
    # and meaningful). Soft sine two-note rise, eased envelope: audible over game audio
    # without startling; no reliance on the Windows sound scheme (may be "No sounds").
    "chime": [(659.25, 0.09), (987.77, 0.16)],   # E5 -> B5
    "chime_gain": 0.35,
    "click": [(1800.0, 0.025)],
    "click_gain": 0.12,
    "sample_rate": 22050,
}


def synth(notes, gain, rate=NOTIFY_POLICY["sample_rate"]):
    """Render (hz, seconds) notes as an in-memory 16-bit mono WAV with a smooth
    attack/release envelope (no clicks). Pure stdlib, deterministic."""
    frames = bytearray()
    for hz, dur in notes:
        n = int(rate * dur)
        a = max(1, int(n * 0.12))
        for i in range(n):
            env = min(1.0, i / a, (n - i) / a)
            env = env * env * (3 - 2 * env)                      # smoothstep
            v = math.sin(2 * math.pi * hz * i / rate) * 0.8 + math.sin(4 * math.pi * hz * i / rate) * 0.2
            frames += struct.pack("<h", int(32767 * gain * env * v))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


CHIME_WAV = synth(NOTIFY_POLICY["chime"], NOTIFY_POLICY["chime_gain"])
CLICK_WAV = synth(NOTIFY_POLICY["click"], NOTIFY_POLICY["click_gain"])


def _is_english_lcid(attr):
    """SAPI 'Language' attribute: hex LCIDs, ';'-separated (409 = en-US, 809 = en-GB...).
    English = primary language id 0x09."""
    for part in str(attr or "").split(";"):
        try:
            if int(part.strip(), 16) & 0x3FF == 0x09:
                return True
        except ValueError:
            continue
    return False


def _prefer_english_voice(sp, log=None):
    """Callouts are English: on a Windows whose default voice is another language
    (Finnish, German...), switch to an installed English voice if there is one."""
    try:
        if _is_english_lcid(sp.Voice.GetAttribute("Language")):
            return
        voices = sp.GetVoices()
        for i in range(voices.Count):
            v = voices.Item(i)
            if _is_english_lcid(v.GetAttribute("Language")):
                sp.Voice = v
                return
        if log:
            log.record("notify", "no_english_voice", default=str(sp.Voice.GetDescription())[:80])
    except Exception as e:
        if log:
            log.record("notify", "voice_pick_failed", error=repr(e)[:200])


class Notifier:
    def __init__(self, voice=True, beep=True, log=None):
        self.voice, self.beep, self.log = voice, beep, log
        self.voice_enabled = voice           # toggled live from the setup window
        self.volume = None                   # cue volume 0-100 (None = SFX default, 35)
        self.voice_error = None              # str when SAPI could not be created
        self.q = queue.Queue()
        self._speaker = None
        self._t = threading.Thread(target=self._run, daemon=True, name="notify")
        self._t.start()

    def say(self, texts, kind="now"):
        """kind: 'soon' (pre-warning) or 'now' (it's up / act). Plays the matching SFX cue;
        speaks the text only if the optional narrator is enabled."""
        if texts:
            self.q.put((kind, list(texts)))

    def _say_legacy(self, texts):
        if texts:
            self.q.put(list(texts))

    def click(self):
        """Non-blocking short confirmation tone (distinct from alerts)."""
        self.q.put(CLICK)

    def _get_speaker(self):
        if self._speaker is None and self.voice_error is None:
            try:
                import pythoncom
                import win32com.client
                pythoncom.CoInitialize()
                sp = win32com.client.Dispatch("SAPI.SpVoice")
                sp.Rate = NOTIFY_POLICY["speech_rate"]
                _prefer_english_voice(sp, self.log)
                self._speaker = sp
            except Exception as e:
                self.voice_error = f"VOICE UNAVAILABLE ({type(e).__name__}) - beeping instead"
                if self.log:
                    self.log.record("notify", "voice_unavailable", error=repr(e)[:200])
        return self._speaker

    def _cue(self, kind):
        import winsound
        try:
            from .sfx import ensure
            if self.volume == 0:
                return
            winsound.PlaySound(str(ensure(kind, self.volume)), winsound.SND_FILENAME)   # sync on this thread
        except Exception as e:                                                  # fall back to the old chime
            if self.log:
                self.log.record("notify", "sfx_failed", error=repr(e)[:200])
            self._beep()

    def _beep(self, click=False):
        import winsound
        if click:
            try:
                from .sfx import ensure
                if self.volume == 0:
                    return
                winsound.PlaySound(str(ensure("click", self.volume)), winsound.SND_FILENAME)
                return
            except Exception:
                pass
        winsound.PlaySound(CLICK_WAV if click else CHIME_WAV, winsound.SND_MEMORY)   # sync on this thread

    def _run(self):
        while True:
            item = self.q.get()
            texts = []
            clicks = 0
            kind = "soon"
            while True:                      # merge bursts ('now' wins over 'soon')
                if item is CLICK:
                    clicks += 1
                elif isinstance(item, tuple):
                    k, tx = item
                    kind = "now" if k == "now" or kind == "now" else "soon"
                    texts += tx
                else:
                    texts += item
                    kind = "now"
                if self.q.empty():
                    break
                item = self.q.get_nowait()
            try:
                if clicks:
                    self._beep(click=True)
                if texts:
                    speaker = self._get_speaker() if self.voice_enabled else None
                    if self.beep or speaker is not None:
                        self._cue(kind)                     # polished SFX: 'soon' or 'now'
                    if speaker is not None:
                        speaker.Speak(". ".join(texts), 0)  # sync on this thread (keeps order)
            except Exception as e:
                if self.log:
                    self.log.record("notify", "speak_failed", error=repr(e)[:200])
