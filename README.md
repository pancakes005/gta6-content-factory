# GTA6 CONTENT FACTORY

Automated production of vertical TikTok videos about **GTA 6 mysteries, dark theories,
hidden details and story speculation**: from idea to a finished MP4 with captions.

```bash
python main.py --count 10     # one batch of 10 finished videos
python main.py --count 5      # one batch of 5
```

| Output spec | |
|---|---|
| Format | MP4 (H.264 High + AAC 192k), `+faststart` |
| Resolution | 1080 × 1920 (9:16), 30 FPS |
| Duration | 30–45 s (enforced) |
| Loudness | −14 LUFS integrated, −1.5 dBTP |
| Subtitles | Burned-in, Whisper-synced, word-by-word animated, keyword highlights |
| Voice | ElevenLabs: young (20–25) American male, friendly and conversational, voice chosen in `.env` |

---

## Pipeline

| # | Step | Module | How |
|---|---|---|---|
| 1 | Generate theory ideas (≥10) | `script_generator.py` | Claude, structured JSON output |
| 2 | Score viral potential | `script_generator.py` | Claude scores hook / curiosity gap / originality / shareability |
| 3 | Select the best concepts | `script_generator.py` | Weighted score, duplicate filter against all past videos |
| 4 | Write unique voiceover scripts | `script_generator.py` | 85–115 words, validated, auto-revised if a rule is broken |
| 5 | Strong hooks (first 2 s) | `script_generator.py` + `subtitle_generator.py` | Hook sentence ≤14 words starts at ~0.05 s; title card + impact SFX at 0 s |
| 6 | AI voiceover | `voice_generator.py` | ElevenLabs → leading silence trimmed → auto-speed if >45 s |
| 7 | Pick gameplay from local library | `footage_selector.py` | Tag matching (folders / filenames / `tags.json`), no repeats |
| 8 | Sync gameplay to narration | `footage_selector.py` | Fast cuts during the hook (1.4–2.2 s), 2.2–3.8 s after, covers full voice length |
| 9 | Animated subtitles | `subtitle_generator.py` | Whisper word timestamps aligned to the script text → ASS karaoke |
| 10 | Sound design | `video_editor.py`, `music_provider.py` | Clean master by default (no background music); rights-approved SFX: whoosh on cuts (capped), impact, riser |
| 11 | Render vertical MP4 | `video_editor.py` | Eased zoom/pan per shot, mood colour grade, progress bar, spec verification |
| 12 | TikTok caption + hashtags | `script_generator.py` | Caption, disclaimer line, 6–9 hashtags, plus `.srt` |

**Honesty guard:** every script must contain speculation framing ("here's the theory",
"this isn't confirmed"…). Scripts that state a theory as fact ("Rockstar confirmed…")
are rejected and sent back to Claude for revision. Every video shows a
`FAN THEORY • NOT CONFIRMED` banner and every caption includes a disclaimer line.

---

## Setup

### 1. System tools

- **Python 3.10+**
- **FFmpeg 6+** with libx264 and libass (`apt install ffmpeg` / `brew install ffmpeg` / [ffmpeg.org](https://ffmpeg.org))
- *(optional)* **Piper**: natural-sounding offline voice when no ElevenLabs key is used - see [Offline voice: Piper](#offline-voice-piper)
- *(optional)* **espeak-ng**: robotic offline test voice, used when Piper is not set up (`apt install espeak-ng` / `brew install espeak-ng` / Windows: the `.msi` from [espeak-ng releases](https://github.com/espeak-ng/espeak-ng/releases), found automatically in `C:\Program Files\eSpeak NG`, or set `ESPEAK_NG_PATH`)

### 2. Python packages

```bash
cd gta6-content-factory
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

The first run downloads the Whisper model (`base.en`, ~150 MB) from Hugging Face.

### 3. API keys

```bash
cp .env.example .env
```

Fill in `.env`:

- **Claude:** run `ant auth login` once (browser sign-in, no key to paste), **or** set
  `ANTHROPIC_API_KEY`. Default model `claude-opus-5-5` with server-side refusal fallback.
- **ElevenLabs:** `ELEVENLABS_API_KEY`, plus `FACTORY_VOICE_ID` (see *Choosing the voice* below).

Keys are only read from the environment or `.env`; nothing is hardcoded. `.env` is in
`.gitignore`.

### 4. Check everything

```bash
python main.py --check
```

---

## Choosing the voice

The channel voice is a **young American guy (20–25) telling his friends a GTA 6 theory**:
friendly, relaxed, confident, a little energetic, more animated on the shocking details.
It shouldn't sound like a deep documentary narrator, a movie-trailer voice or a shouty YouTuber.

No voice ID is hardcoded. Pick one and put it in `.env`:

```bash
python main.py --list-voices            # voices in your account, best matches first
python main.py --list-voices library    # public Voice Library, filtered to young American males
```

```ini
FACTORY_VOICE_ID=<voice_id from the list>
```

Library voices must be added to **My Voices** on elevenlabs.io before the API can use them.
Then listen before spending credits on a batch:

```bash
python main.py --voice-sample                                  # ~25 s sample in the channel style
python main.py --voice-sample "Okay, but hear me out... what if Lucia knew all along?"
```

Samples are saved to `output/voice_samples/` (never overwritten) with the words-per-minute,
so you can compare takes. Fine-tune the delivery in `.env` without touching code:

| Setting | Default | Lower | Higher |
|---|---|---|---|
| `ELEVENLABS_STABILITY` | 0.40 | more expressive, varied | calmer, more even |
| `ELEVENLABS_STYLE` | 0.35 | subtle | more animated (can overact above ~0.5) |
| `ELEVENLABS_SPEED` | 1.00 | slower | faster (0.95–1.05 sounds most natural) |
| `ELEVENLABS_SIMILARITY` | 0.75 | looser timbre | closer to the original voice |

How the pipeline keeps 30–45 s reads natural:
- Claude writes in the narrator's voice ("Okay, but hear me out...", "I mean, think about it.")
  with 80–105 words, using commas and "..." for pauses.
- Hook, body and outro are sent as paragraphs, so the voice takes a natural beat after the
  hook and before the closing question. Subtitles still show the exact script.
- The whole script is voiced in one request, so the intonation flows across sentences.
- If a read runs past 45 s it is re-voiced at a slightly higher ElevenLabs speed (max 1.10).
  FFmpeg time-stretching (max +8 %) is only a last resort.

### Offline voice: Piper

[Piper](https://github.com/OHF-Voice/piper1-gpl) is a local neural text-to-speech engine. It
runs on your PC with no API and no credits. The factory uses it whenever ElevenLabs is not in
use (`--mock`, `--mock-voice`, or no `ELEVENLABS_API_KEY`).

Voice engine order:

1. **ElevenLabs**, when `ELEVENLABS_API_KEY` and `FACTORY_VOICE_ID` are set (not in `--mock`
   runs). An ElevenLabs error stops that video; it never silently switches engine.
2. **Piper**, when the package, the model and its `.onnx.json` config are all present.
3. **espeak-ng** (robotic).
4. A **silent** test track, always flagged as `NO VOICEOVER` (`"voiceover": false` in
   `manifest.json`). Never presented as a voiceover.

**Production videos still require ElevenLabs.** A batch without ElevenLabs is a TEST batch:
it goes to `output/test/` and is stamped `TEST RENDER`. Piper therefore never replaces the
production voice and doesn't change any rights check.

Setup (Windows PowerShell, inside the project folder):

```bash
.venv\Scripts\activate
pip install piper-tts
```

Put the model **and** its config side by side (download both from the Piper voices page; check
the model card for the voice's licence):

```
assets/voices/piper/en_US-libritts_r-medium.onnx
assets/voices/piper/en_US-libritts_r-medium.onnx.json
```

Test it directly:

```bash
python -m piper -m "assets\voices\piper\en_US-libritts_r-medium.onnx" -s 0 -f output\voice_tests\test.wav
```

Settings in `.env`:

| Setting | Default | Meaning |
|---|---|---|
| `FACTORY_PIPER_MODEL` | `assets/voices/piper/en_US-libritts_r-medium.onnx` | The `.onnx` model. Relative paths start at the project folder; `\` or `/` both work. The config must be `<model>.onnx.json` next to it |
| `FACTORY_PIPER_SPEAKER` | `0` | Speaker ID for multi-speaker models (checked against `num_speakers` in the config) |
| `FACTORY_OFFLINE_VOICE` | `auto` | `auto` = Piper, then espeak-ng, then flagged silent track; `piper` / `espeak` = that engine only (clear error if it is not available); `silent` = flagged silent track |

The factory runs Piper with the same Python as the factory itself
(`<python> -m piper -m <model> -s <speaker> -f <file>`, text on stdin), so Piper must be
installed in the same `.venv`. Piper's output is converted to the usual 48 kHz mono WAV and
trimmed like any other voice. Output with no audible speech is rejected.
`python main.py --check` shows whether Piper is ready and which offline voice will be used.
`python main.py --voice-sample --mock` renders a sample with it.

---

## Your assets and rights

**Every asset has a rights/permission flag.** Production renders use only assets that
`assets/licenses/sources.json` marks as approved for commercial (and, by default, monetized)
use. Everything else is rejected: test placeholders, unregistered files, sources pending
permission, unreviewed music. If there isn't enough authorized footage, production stops with
a clear error and nothing is exported.

```
assets/
  gameplay/
    creators/<handle>/      creator-provided gameplay (written permission required)
    own_recordings/         your own captures (status review_required until you approve them)
    rockstar_trailers/      BLOCKED for production until written permission / a commercial licence
    tags.json               optional explicit tags (see tags.example.json)
  sound_effects/gtatown/    GTA Town CC0 sound effects
  graphics/gtatown/         GTA Town CC BY 4.0 graphics/templates (individual asset link required)
  music/gtatown/            each track needs its own licence review (music is off by default)
  licenses/
    sources.json            the rights registry (sources, licences, credits, per-file links)
    documents/              permission letters / licence PDFs (git-ignored)
    CREATOR_PERMISSION_TEMPLATE.md
  fonts/                    Montserrat Black/ExtraBold, Bebas Neue (SIL OFL, bundled)
```

```bash
python main.py --assets                                   # every file with its rights flag + reasons
python main.py --ingest frame.png --source gtatown_graphics --url https://gtatown.com/<asset page>
python main.py --check                                    # includes "PRODUCTION READY / NOT READY"
```

`--ingest` copies a **local** file into its source's folder and records its sha256, link and
title. The factory never downloads anything: put only files you are entitled to use on disk.

| Source | Status | Credit |
|---|---|---|
| GTA Town graphics/templates (CC BY 4.0) | approved, link per file required | `Credit: GTA Town, via gtatown.com - <asset link> (CC BY 4.0, ...)` |
| GTA Town sound effects (CC0) | approved | `Credit: GTA Town, via gtatown.com` |
| GTA Town music | per-track review | per track |
| Rockstar trailers | **blocked_pending_permission** | - |
| Creator gameplay | approved only with `permission_document` on disk | `Gameplay: @handle` |

**Rockstar footage:** keep `rockstar_trailers` blocked until you have written permission or a
suitable commercial licence. Then store the document in `assets/licenses/documents/`, set
`permission_document`, and change `status`/`commercial_use`/`monetization`.

**Creators:** copy `_creator_template` in `sources.json`, rename it `creator_<handle>`, store the
signed form (see `CREATOR_PERMISSION_TEMPLATE.md`) and point `permission_document` to it. Setting
`status` to `revoked` (or an expired `valid_until`) removes their clips from future renders. Each
`manifest.json` lists which videos used which files.

**Attribution:** captions end with the credit lines (with individual asset links); the last
3.5 s of the video show the short credits; `captions/<batch>/<video>_credits.txt` lists every
asset used with source, licence and link.

**Music:** `FACTORY_MUSIC_PROVIDER=none` (default) exports a **clean master** (voice + licensed
SFX). Add TikTok Commercial Music Library music when publishing. `local` uses only tracks
individually approved in the registry; a licensed music service can be added as a new
provider in `src/music_provider.py`.

**Licensed overlay:** `FACTORY_OVERLAY=assets/graphics/gtatown/<file>.png` (transparent PNG,
scaled to 1080×1920) is composited under the subtitles; it must be approved in the registry.

Footage tags Claude can request: `night city beach car chase boat swamp police prison
club sunset rain interior highway keys aerial money heist nature crowd`. Tags come from folder
names, file names and `tags.json`; synonyms are understood (e.g. `cops`→police).
Each shot is center-cropped to 9:16. As a rough guide, ≥10 minutes of authorized footage covers
a 10-video batch without visible repeats (minimum for production: `FACTORY_MIN_AUTHORIZED_CLIPS`,
`FACTORY_MIN_AUTHORIZED_SECONDS`).

**Placeholder detection is strict.** A file counts as a test placeholder (never allowed in
production) if it is in a `_samples/` folder, its name ends in `_sample` or contains
`placeholder`, it is byte-identical to any placeholder ever generated (sha256 recorded in
`output/.cache/placeholder_hashes.json`, plus everything in `_samples/`), or it carries the
`GTA6_FACTORY_PLACEHOLDER` metadata tag (survives renaming and remuxing). Files registered with
`--ingest` are checksum-verified: if one changes afterwards it is blocked until re-registered.

The registry enforces what you record; it can't verify a licence or recognise footage by its
content. Never put a file in a folder whose source doesn't cover it.

---

## Testing without keys or footage

Everything works offline in **test (mock) mode**: forced with `--mock`, or automatic when
Claude credentials or the ElevenLabs key are missing (`--mock-voice` is a test run too). Test
batches are **isolated**: they go to `output/test/` (never `output/videos/`) and every frame
is stamped `TEST RENDER - NOT FOR PUBLISHING`.

| Missing | Fallback |
|---|---|
| Claude credentials | 12 hand-written, speculation-framed theory scripts (`src/mock_data.py`) |
| ElevenLabs key | `FACTORY_OFFLINE_VOICE=auto` (default): Piper if set up (see [Offline voice: Piper](#offline-voice-piper)), else the espeak-ng robotic voice (timing checks only); without either a **silent** test track, flagged as `NO VOICEOVER` in the log, summary and `manifest.json` (`"voiceover": false, "voice_engine": "silent"`). `=piper` / `=espeak` require that engine (error if unavailable); `=silent` always uses the flagged silent track. `FACTORY_ALLOW_SILENT_VOICE=false` turns a silent track into an error |
| Whisper model / backend | Estimated word timing from syllables + punctuation pauses |
| Gameplay footage | Auto-generated abstract placeholders stamped **"SAMPLE PLACEHOLDER - NOT GAMEPLAY"** |
| SFX | Noise-based test sound effects in `_samples/` (no tones). No music in test or production by default |

Placeholders live in `_samples/` sub-folders, are flagged `test_only` and are **never used in
production**. Test runs create them when needed, or run `python main.py --make-samples`.
Old generated test audio with beep/whistle tones (`*_ambient/_suspense/_trap_beat_sample.mp3`,
`glitch_static_sample.wav`, `riser_tension_sample.wav`) is disabled, never selected, and not deleted.

Test/mock videos made before output was isolated may still sit in `output/videos/`:
`python main.py --quarantine-legacy` lists them (changes nothing); add `--confirm` to move them
to `output/test/legacy/` (never deletes).

```bash
python -m unittest discover -s tests -v                                    # fast unit tests
FACTORY_INTEGRATION_TESTS=1 python -m unittest tests.test_pipeline_integration -v   # ~6 min, end-to-end
```
On Windows PowerShell: `$env:FACTORY_INTEGRATION_TESTS=1; python -m unittest tests.test_pipeline_integration -v`.
Without espeak-ng the voice-dependent end-to-end checks are **skipped with an explicit reason**
(they are not reported as passing); a separate test checks that the silent track is flagged.
The tests run `main.py` with `PYTHONIOENCODING=cp1252` (the encoding Windows uses for piped
output) and fail on any console encoding error. `.github/workflows/windows-tests.yml` runs the
whole suite on a real Windows runner on every push.

Console output: on consoles that cannot show symbols such as `✓ ✗ ━ ⚠` (Windows cp1252, piped or
redirected output) they are written as ASCII (`OK X = !`) instead of crashing.
A voice track with no audible speech (peak below -45 dBFS) stops that video at the voice step
with a clear error instead of failing later in FFmpeg.
The end-to-end tests run in a throwaway copy of the project with local stub servers instead
of Claude/ElevenLabs; your output and assets are not touched.

Mock scripts are for pipeline testing. Review them before posting anything.

---

## Commands

```bash
python main.py --count 10              # new batch
python main.py --resume                # continue most recent unfinished batch
python main.py --resume batch_20261203_101500
python main.py --list                  # batches + status
python main.py --check                 # environment report
python main.py --count 3 --mock        # force offline mode
python main.py --count 5 --mock-voice  # real Claude scripts, offline voice (save ElevenLabs credits)
python main.py --list-voices           # find a voice ID (add `library` for the Voice Library)
python main.py --voice-sample          # hear FACTORY_VOICE_ID before a batch
python main.py --count 5 --no-whisper  # estimated subtitle timing
python main.py --count 5 --seed 42     # reproducible footage/music choice
python main.py --count 5 --keep-work   # keep intermediate files for debugging
python main.py --count 5 -v            # debug logging
```

## Output

```
output/
  videos/<batch_id>/01_lucia-s-release-wasn-t-luck.mp4      ← finished video
                    01_lucia-s-release-wasn-t-luck_cover.jpg ← cover frame
                    manifest.json                            ← batch summary
  scripts/<batch_id>/01_….json / .txt     ← full script, hook, mood, tags, word count
  scripts/<batch_id>/_ideas_ranked.json   ← every brainstormed idea + viral score
  scripts/_history.json                   ← all past scripts (duplicate guard)
  captions/<batch_id>/01_….txt / .srt     ← TikTok caption + hashtags + credits, subtitle file
  captions/<batch_id>/01_…_credits.txt    ← every asset used: source, status, licence, link
  test/{videos,scripts,captions}/<batch_id>/  ← TEST / mock renders (isolated, never published)
  batches/<batch_id>.json                 ← resumable batch state
  logs/run_<timestamp>.log                ← full debug log of each run
```

## Reliability

- **Never overwrites:** every batch gets its own folder; any name collision becomes
  `_v2`, `_v3`…; FFmpeg runs with `-n`.
- **Resumable:** state is saved after every stage of every video (script → voice →
  subtitles → footage → render → caption). Ctrl+C, a crash or an API outage loses at most
  the stage in progress; `--resume` continues from there. Rendered shots are reused too.
- **API errors:** the SDKs retry rate limits / 5xx / network errors with backoff, then the
  pipeline retries the video (up to 3 attempts) and continues with the rest of the batch.
  Bad keys or exhausted quota stop the batch immediately (state saved), so you can fix
  `.env` and `--resume`.
- **No duplicates:** ideas and scripts are compared (title similarity + 3-word-shingle
  overlap) against every previous video; Claude also sees past titles when brainstorming.
- **Spec check:** each render is verified with ffprobe (1080×1920, 30 fps, 30–45 s, audio)
  before it is moved into `output/videos`.
- **Lock file** prevents two processes from rendering the same batch.

## Troubleshooting

- **FFmpeg errors:** when an FFmpeg command fails, the complete command and the full,
  untruncated stderr are saved to `output/logs/ffmpeg/<time>_<step>.log`. The console shows
  that path plus the lines that name the failing filter or option.
- **Whisper:** `python main.py --check` shows the real reason faster-whisper can't load
  (e.g. `DLL load failed` on Windows: install the Microsoft Visual C++ Redistributable x64, then
  `pip install --force-reinstall faster-whisper ctranslate2 onnxruntime av`). Without Whisper,
  subtitles use estimated timing and the batch still completes.
  The factory decodes the voiceover itself with FFmpeg and gives Whisper the audio samples, so
  the `open() got an unexpected keyword argument 'metadata_errors'` error from faster-whisper
  with newer PyAV (`av`) versions no longer occurs; no package downgrade is needed.

## Tuning

All knobs are in `config.py` (most also via `.env`): Claude model/effort, voice settings,
word-count window, shot lengths, zoom strength, subtitle font/size/colours/position,
music and SFX levels, CRF/preset/bitrate cap.

Performance: on a 4-core CPU a 40 s video renders in roughly 1.5–2 minutes. Set
`ZOOM_SUPERSAMPLE=1.0` to render faster with slightly less smooth zooms.

## Legal and platform notes

- GTA, Grand Theft Auto and Rockstar Games are trademarks of Take-Two Interactive. This
  tool makes commentary/speculation content; it isn't affiliated with or endorsed by them.
- You're responsible for having rights to all footage and music you add. Placeholder
  and synthesized assets shipped by the tool are free to use.
- Consider TikTok's AI-generated content label when posting videos with AI voiceovers.
