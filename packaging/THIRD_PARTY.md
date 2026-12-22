JARVIS: WHAT IT USES, AND ON WHAT TERMS
========================================

Jarvis is a personal project shared with you by a friend. It is free, it comes with no
warranty, and it is for your own personal, non-commercial use: some of the parts below
don't allow anything else.

The installer itself carries only Jarvis's own Python code, the desktop tile, and the uv
tool. Everything else is downloaded from its official source onto your PC during setup
(Python packages from PyPI, models from GitHub or Hugging Face), under the licences below.


PARTS WITH CONDITIONS THAT MATTER
---------------------------------

Wake word ("hey Jarvis"): openWakeWord pre-trained models
  Licence: Creative Commons BY-NC-SA 4.0 (non-commercial, share-alike, credit the author).
  By David Scripka, https://github.com/dscripka/openWakeWord
  Jarvis's extra detector for plain "Jarvis" is built on top of these models (trained on
  synthetic voices only) and is shared on the same terms.

Speech recognition: NVIDIA Parakeet TDT 0.6B v2 (converted by the sherpa-onnx project)
  Licence: Creative Commons BY 4.0 (credit NVIDIA). https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2

Free voice: Piper text-to-speech and the "en_GB-alan-medium" voice
  Piper (piper-tts) and the espeak-ng it uses: GNU GPL 3.0 or later.
  Source: https://github.com/OHF-Voice/piper1-gpl
  The voice's model card points to its training data rather than naming a licence:
  https://huggingface.co/rhasspy/piper-voices (en/en_GB/alan/medium/MODEL_CARD).

Optional voice: Kokoro-82M (Apache 2.0) run by kokoro-onnx (MIT); its phonemizer is GPL 3.0.

Online voices (ElevenLabs, Cartesia), Claude (Anthropic), Spotify, Discord and Todoist are
services you sign up for yourself, under their own terms. Jarvis uses your own keys and
accounts; nothing is shared with the person who gave you Jarvis.

Voicemeeter (VB-Audio) is not included. If you use it, it is their donationware.


EVERYTHING ELSE (PERMISSIVE LICENCES)
-------------------------------------

openWakeWord code (Apache 2.0), Silero VAD (MIT), sherpa-onnx (Apache 2.0),
faster-whisper and CTranslate2 (MIT), OpenAI Whisper models (MIT), ONNX Runtime (MIT),
NumPy and SciPy (BSD), sounddevice and PortAudio (MIT), keyring (MIT), httpx (BSD),
Anthropic SDK (Apache 2.0), tomlkit (MIT), psutil (BSD), Pillow (MIT-CMU), pycaw (MIT),
Windows Runtime bindings (MIT), voicemeeter-api (MIT), pystray and pynput (LGPL 3.0),
uv (MIT or Apache 2.0), Tauri and its Rust libraries (MIT or Apache 2.0),
Microsoft Edge WebView2 (part of Windows).

Full licence texts come with each package inside the Jarvis folder after setup
(.venv\Lib\site-packages\<package>.dist-info).
