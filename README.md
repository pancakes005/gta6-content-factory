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
| 10 | Music + sound effects | `video_editor.py` | Mood-matched music ducked under voice, whoosh on cuts, impact, riser, glitch |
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
- *(optional)* **espeak-ng**: offline test voice when no ElevenLabs key (`apt install espeak-ng` / `brew install espeak-ng` / Windows: the `.msi` from [espeak-ng releases](https://github.com/espeak-ng/espeak-ng/releases), found automatically in `C:\Program Files\eSpeak NG`, or set `ESPEAK_NG_PATH`)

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

---

## Your assets

**Use only footage you recorded yourself or have permission to use.** The system never
generates or fakes gameplay; it only cuts clips you place in `assets/gameplay/`.

```
assets/
  gameplay/        your clips (.mp4 .mov .mkv .webm), any resolution, 16:9 is fine
    night/         ← folder names become tags
    beach_sunset_drive.mp4   ← filename words become tags
    tags.json      ← optional explicit tags (see tags.example.json)
  music/           background tracks; mood picked from filename words:
                   dark / ominous · mysterious / ambient / eerie · tense / suspense · hype / trap / epic
  sound_effects/   filename decides use: whoosh/swoosh/transition · impact/boom/hit ·
                   riser/build · glitch/static
  fonts/           Montserrat Black/ExtraBold, Bebas Neue (SIL OFL, bundled)
```

Footage tags Claude can request: `night city beach car chase boat swamp police prison
club sunset rain interior highway keys aerial money heist nature crowd`.
Synonyms are understood (e.g. `cops`→police, `everglades`→swamp, `drone`→aerial).

Each shot is center-cropped to 9:16. Clips need to be at least ~3 s long; longer clips
(20 s+) give more variety. As a rough guide, ≥10 minutes of footage covers a 10-video
batch without visible repeats.

---

## Testing without keys or footage

Everything works offline in **mock mode**, which kicks in automatically when keys are
missing (or force it with `--mock`):

| Missing | Fallback |
|---|---|
| Claude credentials | 12 hand-written, speculation-framed theory scripts (`src/mock_data.py`) |
| ElevenLabs key | espeak-ng robotic voice. Useful for checking timing only. Without espeak-ng: a **silent** placeholder track, flagged as `⚠ NO VOICEOVER` in the log, summary and `manifest.json` (`FACTORY_ALLOW_SILENT_VOICE=false` makes it an error instead) |
| Whisper model / backend | Estimated word timing from syllables + punctuation pauses |
| Gameplay footage | Auto-generated abstract placeholders stamped **"SAMPLE PLACEHOLDER - NOT GAMEPLAY"** |
| Music / SFX | Procedurally synthesized, royalty-free samples |

Placeholders live in `_samples/` sub-folders and are **ignored automatically as soon as
you add real files**. Create them manually with `python main.py --make-samples`.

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
  captions/<batch_id>/01_….txt / .srt     ← TikTok caption + hashtags, subtitle file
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
