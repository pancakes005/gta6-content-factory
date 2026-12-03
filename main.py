#!/usr/bin/env python3
"""GTA6 CONTENT FACTORY - automated TikTok theory-video production.

Examples
--------
  python main.py --count 10          # produce a batch of 10 videos
  python main.py --count 5           # produce a batch of 5 videos
  python main.py --resume            # continue the most recent unfinished batch
  python main.py --resume batch_20261203_101500
  python main.py --list              # show batches and their status
  python main.py --check             # check tools, keys and assets
  python main.py --make-samples      # create placeholder footage/music/sfx for testing
  python main.py --count 3 --mock    # force offline mock mode (no API calls)
  python main.py --list-voices       # find a young American male voice in your account
  python main.py --list-voices library   # ...or in the public ElevenLabs Voice Library
  python main.py --voice-sample      # render a short sample with FACTORY_VOICE_ID
  python main.py --voice-sample "Okay, but hear me out..."   # sample with your own text
"""
from __future__ import annotations

import argparse
import datetime as dt
import random
import sys

import config
from src.utils import FactoryError, FatalError, check_binary, log, setup_logging


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="main.py", description="GTA6 CONTENT FACTORY",
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--count", type=int, help="number of videos to produce (recommended 5-10)")
    p.add_argument("--resume", nargs="?", const="latest", metavar="BATCH_ID",
                   help="resume an interrupted batch (default: most recent unfinished)")
    p.add_argument("--list", action="store_true", help="list batches")
    p.add_argument("--check", action="store_true", help="check environment and exit")
    p.add_argument("--make-samples", action="store_true", help="generate placeholder test assets")
    p.add_argument("--list-voices", nargs="?", const="account", choices=["account", "library"],
                   help="list ElevenLabs voices ranked for 'young American male, conversational'")
    p.add_argument("--voice-sample", nargs="?", const="", metavar="TEXT",
                   help="render a short voice sample to output/voice_samples/ (optional custom text)")
    p.add_argument("--mock", action="store_true", help="offline mode: mock scripts + offline voice")
    p.add_argument("--mock-voice", action="store_true", help="use the offline voice even if ElevenLabs is configured")
    p.add_argument("--no-whisper", action="store_true", help="skip Whisper, estimate subtitle timing")
    p.add_argument("--seed", type=int, help="random seed (footage/music choice)")
    p.add_argument("--keep-work", action="store_true", help="keep intermediate files in output/.work")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return p.parse_args(argv)


def environment_report() -> bool:
    from src.footage_selector import FootageLibrary

    ok = True
    print("GTA6 CONTENT FACTORY - environment check")
    print(f"  Python            {sys.version.split()[0]}")
    for b in ("ffmpeg", "ffprobe"):
        path = check_binary(b)
        print(f"  {b:<17} {path or 'MISSING'}")
        ok &= bool(path)
    import subprocess
    if check_binary("ffmpeg"):
        filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
        encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
        for name, present in (("libass (ass)", " ass " in filters), ("zoompan", "zoompan" in filters),
                              ("libx264", "libx264" in encoders)):
            print(f"  {name:<17} {'ok' if present else 'MISSING'}")
            ok &= present
    from src.voice_generator import find_espeak
    print(f"  espeak-ng         {find_espeak() or 'not found -> offline test videos get a SILENT voice track (install it, see README)'}")
    for mod in ("anthropic", "elevenlabs", "faster_whisper", "pydantic", "tqdm"):
        try:
            __import__(mod)
            print(f"  {mod:<17} ok")
        except ModuleNotFoundError as exc:
            if exc.name != mod:   # the package is there, one of ITS dependencies is not
                print(f"  {mod:<17} BROKEN ({exc}) -> pip install --force-reinstall {mod.replace('_', '-')}")
            else:
                print(f"  {mod:<17} MISSING (pip install -r requirements.txt)")
            ok &= mod not in ("faster_whisper",)
        except Exception as exc:  # noqa: BLE001 - e.g. "DLL load failed" on Windows
            if mod == "faster_whisper":
                from src.subtitle_generator import whisper_import_hint
                print(f"  {mod:<17} BROKEN ({whisper_import_hint(exc)}) -> subtitles use estimated timing")
            else:
                print(f"  {mod:<17} BROKEN ({type(exc).__name__}: {exc})")
                ok = False
    print(f"  Claude            {'credentials found' if config.has_anthropic_credentials() else 'no credentials -> MOCK scripts'}"
          f" (model {config.CLAUDE_MODEL})")
    print(f"  ElevenLabs        {'key found' if config.has_elevenlabs_key() else 'no key -> offline test voice'}")
    if config.has_elevenlabs_key():
        print(f"  Voice ID          {config.VOICE_ID or 'NOT SET - add FACTORY_VOICE_ID to .env (see --list-voices)'}")
        ok &= bool(config.VOICE_ID)
    print(f"  Voice settings    model={config.ELEVENLABS_MODEL_ID} stability={config.ELEVENLABS_STABILITY} "
          f"similarity={config.ELEVENLABS_SIMILARITY} style={config.ELEVENLABS_STYLE} speed={config.ELEVENLABS_SPEED}")
    lib = FootageLibrary().scan()
    kind = "PLACEHOLDER samples" if lib.using_samples else "your clips"
    print(f"  Gameplay          {len(lib.clips)} clips ({kind}), {lib.total_seconds:.0f}s")
    from src.video_editor import _audio_files
    print(f"  Music             {len(_audio_files(config.MUSIC_DIR))} tracks")
    print(f"  Sound effects     {len(_audio_files(config.SFX_DIR))} files")
    print(f"  Fonts             {', '.join(p.name for p in config.FONTS_DIR.glob('*.otf')) or 'none'}")
    return ok


def list_voices_command(source: str) -> int:
    from src.voice_generator import list_voices

    try:
        rows = list_voices(source)
    except FactoryError as exc:
        log.error("ERROR: %s", exc)
        return 1
    where = "your ElevenLabs account" if source == "account" else "the ElevenLabs Voice Library"
    print(f"Voices in {where}, best match for 'young American male, conversational' first:\n")
    print(f"  {'score':>5}  {'voice_id':<22} {'name':<22} {'gender':<7} {'age':<12} {'accent':<12} style / use case")
    for r in rows:
        print(f"  {r['score']:>5}  {r['voice_id']:<22} {r['name'][:22]:<22} {r['gender'][:7]:<7} "
              f"{r['age'][:12]:<12} {r['accent'][:12]:<12} {r['style']} {('/ ' + r['use_case']) if r['use_case'] else ''}")
    print("\nPut your choice in .env:  FACTORY_VOICE_ID=<voice_id>")
    if source == "library":
        print("Library voices must be added to 'My Voices' on elevenlabs.io before the API can use them.")
    print("Then listen to it with:   python main.py --voice-sample")
    return 0


def voice_sample_command(text: str | None, mock: bool) -> int:
    from src.voice_generator import generate_sample

    if not mock and config.has_elevenlabs_key() and not config.VOICE_ID:
        log.error("Set FACTORY_VOICE_ID in .env first (find one with `python main.py --list-voices`).")
        return 2
    if not mock and not config.has_elevenlabs_key():
        log.warning("No ELEVENLABS_API_KEY - the sample uses the robotic OFFLINE test voice, which only "
                    "checks pacing. Add your key to .env to hear the real voice.")
        mock = True
    try:
        res = generate_sample(text, mock=mock)
    except FactoryError as exc:
        log.error("ERROR: %s", exc)
        return 1
    print(f"\nVoice sample: {res['path']}")
    print(f"  engine {res['engine']}, {res['duration']:.1f}s, {res['words']} words "
          f"= {res['words_per_minute']} words/min (medium conversational pace is ~150-175)")
    if res["settings"]:
        print("  settings " + ", ".join(f"{k}={v}" for k, v in res["settings"].items()))
    print("  Tweak ELEVENLABS_STABILITY / STYLE / SPEED in .env and run again - samples are never overwritten.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config.ensure_dirs()
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    setup_logging(config.LOGS_DIR / f"run_{stamp}.log", verbose=args.verbose)

    if args.check:
        return 0 if environment_report() else 1

    if not (check_binary("ffmpeg") and check_binary("ffprobe")):
        log.error("FFmpeg/FFprobe not found. Install FFmpeg 6+ (apt install ffmpeg / brew install ffmpeg).")
        return 1

    from src.batch_generator import BatchRunner, BatchState
    from src.footage_selector import FootageLibrary
    from src.sample_assets import ensure_samples

    if args.list:
        rows = BatchState.list_all()
        if not rows:
            print("No batches yet.")
        for r in rows:
            print(f"{r['id']:<28} {r['status']:<9} {r['done']}/{r['count']} done, {r['failed']} failed"
                  f"{'  [mock]' if r['mock'] else ''}  (updated {r['updated']})")
        return 0

    if args.make_samples:
        ensure_samples(force=False)
        return 0

    if args.list_voices:
        return list_voices_command(args.list_voices)

    if args.voice_sample is not None:
        return voice_sample_command(args.voice_sample or None,
                                    mock=args.mock or args.mock_voice or config.FORCE_MOCK)

    if not args.resume and not args.count:
        log.error("Specify --count N (e.g. --count 10) or --resume. See --help.")
        return 2
    if args.count is not None and not 1 <= args.count <= 20:
        log.error("--count must be between 1 and 20 (recommended 5-10).")
        return 2

    # Footage: if the library is completely empty, create labelled placeholders so the
    # pipeline can still be tested end-to-end.
    if not FootageLibrary().scan().clips:
        log.warning("No gameplay footage in %s - generating labelled PLACEHOLDER clips for testing.",
                    config.GAMEPLAY_DIR)
        ensure_samples()
    else:
        from src.video_editor import _audio_files
        if not _audio_files(config.MUSIC_DIR) or not _audio_files(config.SFX_DIR):
            log.info("Music or SFX library empty - generating royalty-free synthesized samples.")
            from src.sample_assets import make_sample_audio
            make_sample_audio()

    try:
        if args.resume:
            batch_id = BatchState.latest_unfinished() if args.resume == "latest" else args.resume
            if not batch_id:
                log.info("Nothing to resume - all batches are complete.")
                return 0
            state = BatchState.load(batch_id)
            if state.data["status"] == "complete":
                log.info("Batch %s is already complete.", batch_id)
                return 0
            log.info("Resuming batch %s", batch_id)
        else:
            llm_mock = args.mock or config.FORCE_MOCK or not config.has_anthropic_credentials()
            voice_mock = args.mock or args.mock_voice or config.FORCE_MOCK or not config.has_elevenlabs_key()
            if llm_mock and not (args.mock or config.FORCE_MOCK):
                log.warning("No Claude credentials found - using the offline MOCK script bank. "
                            "Set ANTHROPIC_API_KEY (or run `ant auth login`) for original AI scripts.")
            if voice_mock and not (args.mock or args.mock_voice or config.FORCE_MOCK):
                log.warning("No ELEVENLABS_API_KEY - using the offline test voice (espeak-ng).")
            if voice_mock:
                from src.voice_generator import ESPEAK_HELP, find_espeak
                if not find_espeak():
                    log.warning("espeak-ng not found: offline videos will have a SILENT placeholder voice track"
                                "%s. %s", "" if config.ALLOW_SILENT_VOICE else " - not allowed "
                                "(FACTORY_ALLOW_SILENT_VOICE=false), videos will fail", ESPEAK_HELP)
            if not voice_mock and not config.VOICE_ID:
                log.error("ELEVENLABS_API_KEY is set but no voice is selected. Add FACTORY_VOICE_ID=<id> "
                          "to .env (find one with `python main.py --list-voices`), or use --mock-voice.")
                return 2
            seed = args.seed if args.seed is not None else random.randrange(1_000_000)
            state = BatchState.create(args.count, llm_mock, voice_mock, seed)

        runner = BatchRunner(state, keep_work=args.keep_work or config.KEEP_WORK_FILES,
                             use_whisper=not args.no_whisper)
        result = runner.run()
    except KeyboardInterrupt:
        log.warning("\nInterrupted. Progress is saved - run `python main.py --resume` to continue.")
        return 130
    except FatalError as exc:
        log.error("FATAL: %s\nProgress is saved - fix the problem and run `python main.py --resume`.", exc)
        return 1
    except FactoryError as exc:
        log.error("ERROR: %s", exc)
        return 1

    vids = result["videos"]
    done = [v for v in vids if v["status"] == "done"]
    failed = [v for v in vids if v["status"] != "done"]
    print()
    print(f"━━ Batch {result['batch_id']}: {len(done)}/{len(vids)} videos complete ━━")
    silent = 0
    for v in done:
        no_voice = (v["stages"].get("voice") or {}).get("engine") == "silent"
        silent += no_voice
        print(f"  ✓ {v['outputs']['video']}{'   ⚠ NO VOICEOVER (silent test track)' if no_voice else ''}")
    for v in failed:
        print(f"  ✗ {v['idea']['title']}: {v['error']}")
    print(f"  Videos:   {config.VIDEOS_DIR / result['batch_id']}")
    print(f"  Scripts:  {config.SCRIPTS_DIR / result['batch_id']}")
    print(f"  Captions: {config.CAPTIONS_DIR / result['batch_id']}")
    if silent:
        print(f"  ⚠ {silent} video(s) have no voiceover: espeak-ng was not found and no ElevenLabs voice was used.")
    if failed:
        print("  Some videos failed - run `python main.py --resume` to retry them.")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
