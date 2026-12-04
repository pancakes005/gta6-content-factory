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
  python main.py --make-samples      # create placeholder footage/sfx (TEST runs only)
  python main.py --assets            # every asset with its rights/permission flag
  python main.py --ingest FILE --source gtatown_graphics --url https://gtatown.com/...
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
    p.add_argument("--make-samples", action="store_true", help="generate placeholder TEST assets")
    p.add_argument("--assets", action="store_true", help="list every asset with its rights/permission flag")
    p.add_argument("--quarantine-legacy", action="store_true",
                   help="list old test/mock renders inside output/videos (add --confirm to move them to output/test/legacy)")
    p.add_argument("--confirm", action="store_true", help="with --quarantine-legacy: actually move (never deletes)")
    p.add_argument("--ingest", metavar="FILE", help="add a local licensed file to the rights registry")
    p.add_argument("--source", metavar="ID", help="with --ingest: source id from assets/licenses/sources.json")
    p.add_argument("--url", metavar="URL", help="with --ingest: individual asset page (required for GTA Town graphics)")
    p.add_argument("--title", metavar="TITLE", help="with --ingest: asset title")
    p.add_argument("--list-voices", nargs="?", const="account", choices=["account", "library"],
                   help="list ElevenLabs voices ranked for 'young American male, conversational'")
    p.add_argument("--voice-sample", nargs="?", const="", metavar="TEXT",
                   help="render a short voice sample to output/voice_samples/ (optional custom text)")
    p.add_argument("--mock", action="store_true",
                   help="offline TEST mode: mock scripts + offline voice, output isolated in output/test/")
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
        filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        for name, present in (("libass (ass)", " ass " in filters), ("zoompan", "zoompan" in filters),
                              ("libx264", "libx264" in encoders)):
            print(f"  {name:<17} {'ok' if present else 'MISSING'}")
            ok &= present
    from src.voice_generator import find_espeak, offline_voice_name, piper_files, piper_problem, piper_speaker
    piper_issue = piper_problem()
    if piper_issue:
        print(f"  Piper             not available: {piper_issue}")
    else:
        print(f"  Piper             ok ({piper_files()[0].name}, speaker {piper_speaker()})")
    print(f"  espeak-ng         {find_espeak() or 'not found'}")
    print(f"  Offline voice     {offline_voice_name()}   (FACTORY_OFFLINE_VOICE={config.OFFLINE_VOICE})")
    for mod in ("anthropic", "faster_whisper", "pydantic", "tqdm"):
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
    print(f"  Voice engine      {config.VOICE_ENGINE}")
    if config.VOICE_ENGINE == "piper":
        ok &= not bool(piper_issue)
        print("  Voice cost        FREE / local (no ElevenLabs API calls)")
    elif not config.has_elevenlabs_key() or not config.VOICE_ID:
        ok = False
        print("  Voice setup       ElevenLabs selected but API key or voice ID is missing")
    print(f"  Fonts             {', '.join(p.name for p in config.FONTS_DIR.glob('*.otf')) or 'none'}")
    rights_report()
    return ok


def rights_report() -> bool:
    """Production readiness from the rights registry. Returns True if production can run."""
    from src.asset_registry import get_registry
    from src.footage_selector import FootageLibrary

    reg = get_registry(reload=True)
    print(f"\nRights registry   {config.SOURCES_FILE.relative_to(config.ROOT)}"
          f"{'' if reg.loaded else '  (MISSING - every asset counts as unregistered)'}")
    for p in reg.problems():
        print(f"  ! {p}")
    for sid, src in reg.sources.items():
        print(f"  source {sid:<20} {src.get('status', '?'):<27} {src.get('license', '')}")
    print(f"  mode              {'MONETIZED' if config.MONETIZED else 'non-monetized'} production "
          f"(FACTORY_MONETIZED)")
    for kind in ("gameplay", "sfx", "music", "graphics"):
        rows = reg.scan(kind)
        okn = sum(r.production_ok for r in rows)
        test = sum(r.status == "test_only" for r in rows)
        print(f"  {kind:<17} {okn} approved for production, {len(rows) - okn - test} not authorized, "
              f"{test} test-only placeholders")
    lib = FootageLibrary(production=True).scan()
    problem = lib.production_problem()
    print(f"  music provider    {config.MUSIC_PROVIDER}"
          f"{' (clean master, no background music)' if config.MUSIC_PROVIDER == 'none' else ''}")
    if config.OVERLAY_GRAPHIC:
        g = config.ROOT / config.OVERLAY_GRAPHIC
        r = reg.rights(g, "graphics")
        print(f"  overlay           {r.rel}: {'approved' if r.production_ok else 'NOT AUTHORIZED - ' + '; '.join(r.reasons)}")
    from src.voice_generator import piper_problem
    voice_ready = not piper_problem() if config.VOICE_ENGINE == "piper" else (
        config.has_elevenlabs_key() and bool(config.VOICE_ID))
    keys = config.has_anthropic_credentials() and voice_ready
    print(f"  PRODUCTION        {'READY' if not problem and keys else 'NOT READY'}")
    if problem:
        print(f"    - {problem}")
    if not keys:
        print("    - production needs Claude credentials and a working configured voice engine "
              "(Piper is free; ElevenLabs is optional and paid)")
    legacy = legacy_test_outputs()
    if legacy:
        print(f"  ! {len(legacy)} old TEST/mock batch(es) are inside output/videos - review with "
              "`python main.py --quarantine-legacy` (nothing is changed without --confirm)")
    from src.sample_assets import obsolete_samples_present
    old_audio = obsolete_samples_present()
    if old_audio:
        print(f"  old beep test audio  {len(old_audio)} file(s) present but DISABLED (never used)")
    print("  Details per file: python main.py --assets")
    return not problem and keys


def assets_command() -> int:
    from src.asset_registry import get_registry

    reg = get_registry(reload=True)
    any_rows = False
    for kind in ("gameplay", "sfx", "music", "graphics"):
        rows = reg.scan(kind)
        if not rows:
            continue
        any_rows = True
        print(f"\n{kind.upper()}")
        for r in rows:
            flag = "OK  " if r.production_ok else ("TEST" if r.status == "test_only" else "NO  ")
            print(f"  {flag} {r.rel}")
            print(f"       source={r.source_id} status={r.status} license={r.license or '-'}"
                  f"{' url=' + r.asset_url if r.asset_url else ''}")
            for why in r.reasons:
                print(f"       - {why}")
    if not any_rows:
        print("No asset files found under assets/.")
    return 0


def legacy_test_outputs() -> list[dict]:
    """Test/mock batches whose files sit in the PRODUCTION folders (made before test output
    was isolated). Detected from batch state files and manifests."""
    from src.batch_generator import BatchState
    from src.utils import read_json

    found: dict[str, dict] = {}
    for f in sorted(config.BATCHES_DIR.glob("batch_*.json")):
        d = read_json(f, {})
        if d and BatchState(dict(d)).mode == "test" and (config.VIDEOS_DIR / d["batch_id"]).is_dir():
            found[d["batch_id"]] = {"batch_id": d["batch_id"], "why": "batch state: test/mock batch"}
    for m in sorted(config.VIDEOS_DIR.glob("*/manifest.json")):
        d = read_json(m, {})
        bid = m.parent.name
        if bid not in found and (d.get("mode") == "test" or d.get("llm_mock") or d.get("voice_mock")):
            found[bid] = {"batch_id": bid, "why": "manifest: mock content"}
    for row in found.values():
        bid = row["batch_id"]
        row["folders"] = [str(d / bid) for d in (config.VIDEOS_DIR, config.SCRIPTS_DIR, config.CAPTIONS_DIR)
                          if (d / bid).is_dir()]
        row["videos"] = len(list((config.VIDEOS_DIR / bid).glob("*.mp4")))
    return list(found.values())


def legacy_command(confirm: bool) -> int:
    """List (default) or, with --confirm, MOVE legacy test batches out of output/videos into
    output/test/legacy/. Nothing is ever deleted."""
    import shutil
    from pathlib import Path

    rows = legacy_test_outputs()
    if not rows:
        print("No test/mock renders found in the production folders.")
        return 0
    print(f"Test/mock renders inside production folders ({len(rows)} batches):")
    for r in rows:
        print(f"  {r['batch_id']:<28} {r['videos']} video(s)  [{r['why']}]")
    if not confirm:
        print("\nNothing was changed. To move them to output/test/legacy/ (nothing is deleted), run:\n"
              "  python main.py --quarantine-legacy --confirm")
        return 0
    moves: list[tuple[Path, Path]] = []
    for r in rows:
        bid = r["batch_id"]
        for src_root, kind in ((config.VIDEOS_DIR, "videos"), (config.SCRIPTS_DIR, "scripts"),
                               (config.CAPTIONS_DIR, "captions")):
            if (src_root / bid).is_dir():
                moves.append((src_root / bid, config.TEST_OUTPUT_DIR / "legacy" / kind / bid))
    for src, dst in moves:
        if dst.exists():
            log.error("Not moving %s: %s already exists", src, dst)
            return 1
    for src, dst in moves:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        print(f"  moved {src} -> {dst}")
        # keep batch state paths valid (e.g. for --list / manifests)
        state = config.BATCHES_DIR / f"{dst.name}.json"
        if state.is_file():
            text = state.read_text(encoding="utf-8")
            new = text.replace(json_str(src), json_str(dst))
            if new != text:
                state.write_text(new, encoding="utf-8")
    print("Done. Nothing was deleted.")
    return 0


def json_str(p) -> str:
    import json
    return json.dumps(str(p))[1:-1]


def ingest_command(file: str, source_id: str, url: str | None, title: str | None) -> int:
    """Copy a LOCAL file into its source's folder and record it (sha256, link) in the registry."""
    import datetime as _dt
    import shutil
    from pathlib import Path

    from src.asset_registry import KIND_DIRS, file_sha256, get_registry, rel_key
    from src.utils import unique_path

    reg = get_registry(reload=True)
    src = reg.sources.get(source_id)
    if not src:
        log.error("Unknown source %r. Sources: %s", source_id, ", ".join(reg.sources))
        return 2
    f = Path(file).expanduser()
    if not f.is_file():
        log.error("File not found: %s", f)
        return 2
    kind = (src.get("kinds") or ["gameplay"])[0]
    if f.suffix.lower() not in KIND_DIRS[kind][1]:
        log.error("%s is not a supported %s file type (%s)", f.name, kind, ", ".join(sorted(KIND_DIRS[kind][1])))
        return 2
    folder = config.ROOT / src["folders"][0]
    folder.mkdir(parents=True, exist_ok=True)
    if f.resolve().is_relative_to(folder.resolve()):
        dest = f.resolve()
    else:
        dest = unique_path(folder / f.name)
        shutil.copy2(f, dest)
    entry = {"source": source_id, "sha256": file_sha256(dest), "added": _dt.date.today().isoformat()}
    if url:
        entry["url"] = url
    if title:
        entry["title"] = title
    reg.add_asset(rel_key(dest), entry)
    r = get_registry(reload=True).rights(dest, kind)
    print(f"Ingested {rel_key(dest)} -> source {source_id}")
    print(f"  production: {'APPROVED' if r.production_ok else 'NOT AUTHORIZED'}")
    for why in r.reasons:
        print(f"  - {why}")
    if src.get("per_asset_review"):
        print("  This source needs a per-file licence review: edit the file's entry in "
              "assets/licenses/sources.json (status, license, license_url, commercial_use, monetization).")
    return 0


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
        from src.voice_generator import offline_voice_name
        log.warning("No ELEVENLABS_API_KEY - the sample uses the OFFLINE test voice (%s). Add your key to "
                    ".env to hear the ElevenLabs voice.", offline_voice_name())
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
    from src.utils import install_safe_console
    install_safe_console()   # Windows: piped/redirected output is cp1252 - never crash on symbols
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
            print(f"{r['id']:<28} {r['mode']:<10} {r['status']:<9} {r['done']}/{r['count']} done, "
                  f"{r['failed']} failed  (updated {r['updated']})")
        return 0

    if args.make_samples:
        ensure_samples(force=False)
        return 0

    if args.assets:
        return assets_command()

    if args.quarantine_legacy:
        return legacy_command(args.confirm)

    if args.ingest:
        if not args.source:
            log.error("--ingest needs --source ID (see assets/licenses/sources.json)")
            return 2
        return ingest_command(args.ingest, args.source, args.url, args.title)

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
            voice_mock = args.mock or args.mock_voice or config.FORCE_MOCK
            if llm_mock and not (args.mock or config.FORCE_MOCK):
                log.warning("No Claude credentials found - using the offline MOCK script bank. "
                            "Set ANTHROPIC_API_KEY (or run `ant auth login`) for original AI scripts.")
            if voice_mock and not (args.mock or args.mock_voice or config.FORCE_MOCK):
                log.warning("Using the offline test voice.")
            if config.VOICE_ENGINE == "piper" and not voice_mock:
                from src.voice_generator import piper_problem
                problem = piper_problem()
                if problem:
                    log.error("Piper is selected but unavailable: %s", problem)
                    return 2
            if voice_mock:
                from src.voice_generator import PIPER_HELP, offline_voice_name
                name = offline_voice_name()
                log.info("Offline test voice: %s", name)
                if name.startswith("NONE"):
                    log.warning("Offline videos will have a SILENT placeholder voice track%s. %s",
                                "" if config.ALLOW_SILENT_VOICE else " - not allowed "
                                "(FACTORY_ALLOW_SILENT_VOICE=false), videos will fail", PIPER_HELP)
            if not voice_mock and config.VOICE_ENGINE == "elevenlabs" and not config.VOICE_ID:
                log.error("ElevenLabs is selected but no voice is selected. Set FACTORY_VOICE_ID or switch "
                          "FACTORY_VOICE_ENGINE=piper in .env.")
                return 2
            seed = args.seed if args.seed is not None else random.randrange(1_000_000)
            state = BatchState.create(args.count, llm_mock, voice_mock, seed)
            if state.production:
                log.info("PRODUCTION batch: Claude %s + %s voice + rights-approved assets only.",
                         config.CLAUDE_MODEL, config.VOICE_ENGINE)
            else:
                log.warning("TEST batch (%s): output goes to %s, never to output/videos.",
                            "--mock" if (args.mock or config.FORCE_MOCK) else "no Claude credentials",
                            config.TEST_OUTPUT_DIR)

        if not state.production:
            # Test runs only: labelled placeholders so the pipeline can be tested end-to-end.
            if not FootageLibrary().scan().clips:
                log.warning("No gameplay footage in %s - generating labelled PLACEHOLDER clips (test only).",
                            config.GAMEPLAY_DIR)
                ensure_samples()
            else:
                from src.sample_assets import make_sample_audio
                make_sample_audio()   # noise-based test SFX; also removes the old beep files

        runner = BatchRunner(state, keep_work=args.keep_work or config.KEEP_WORK_FILES,
                             use_whisper=not args.no_whisper)
        result = runner.run()
    except KeyboardInterrupt:
        log.warning("\nInterrupted. Progress is saved - run `python main.py --resume` to continue.")
        return 130
    except FatalError as exc:
        log.error("FATAL: %s\nNothing unauthorized was exported. Fix the problem, then run again "
                  "(`python main.py --resume` continues a batch that had started).", exc)
        return 1
    except FactoryError as exc:
        log.error("ERROR: %s", exc)
        return 1

    vids = result["videos"]
    done = [v for v in vids if v["status"] == "done"]
    failed = [v for v in vids if v["status"] != "done"]
    print()
    vdir, sdir, cdir = state.output_dirs()
    print(f"━━ {'PRODUCTION' if state.production else 'TEST'} batch {result['batch_id']}: "
          f"{len(done)}/{len(vids)} videos complete ━━")
    silent = 0
    for v in done:
        no_voice = (v["stages"].get("voice") or {}).get("engine") == "silent"
        silent += no_voice
        print(f"  ✓ {v['outputs']['video']}{'   ⚠ NO VOICEOVER (silent test track)' if no_voice else ''}")
    for v in failed:
        print(f"  ✗ {v['idea']['title']}: {v['error']}")
    print(f"  Videos:   {vdir}")
    print(f"  Scripts:  {sdir}")
    print(f"  Captions: {cdir}   (captions include the required credits; *_credits.txt lists every asset)")
    if not state.production:
        print("  ⚠ TEST renders - stamped 'TEST RENDER', not for publishing.")
    if silent:
        why = ("FACTORY_OFFLINE_VOICE=silent" if config.OFFLINE_VOICE == "silent"
               else "neither Piper nor espeak-ng was available")
        print(f"  ⚠ {silent} video(s) have NO VOICEOVER (silent test track): {why} and no ElevenLabs voice "
              f"was used. Set up Piper (see README) for an offline test voice.")
    if failed:
        print("  Some videos failed - run `python main.py --resume` to retry them.")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
