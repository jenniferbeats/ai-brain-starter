#!/usr/bin/env python3
"""ingest-youtube consults a reviewed-video registry before it writes.

A vault that keeps a Markdown table of the YouTube videos it already reviewed
(one row per video: ID, channel, title, destination, usage sheet, date) can
point ingest-youtube at it. Then:

  * a video whose ID is in the registry is NOT written: the run prints the
    destination, the sheet and the date, and exits EXIT_ALREADY_REVIEWED,
    unless --reingest says the user decided to bring it back;
  * a new video from a channel that has a sheet in the registry is written
    with a pending-review callout, and the run says so;
  * a batch prints how many videos were skipped as already reviewed;
  * a configured registry that is missing or unreadable never stops the
    ingest: the run goes on and says so in one line.

No network: every yt-dlp touchpoint is stubbed, and a stub that must not run
raises. Plain script, no pytest.
"""
from __future__ import annotations

import importlib.util
import io
import os
import pathlib
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout

REPO = pathlib.Path(__file__).resolve().parent.parent
INGEST_PATH = REPO / "skills" / "ingest-youtube" / "ingest.py"

FAILURES: list[str] = []


def check(condition: bool, label: str, detail: str = "") -> None:
    if condition:
        print(f"PASS  {label}")
    else:
        FAILURES.append(label)
        print(f"FAIL  {label}" + (f" ({detail})" if detail else ""))


def load_ingest():
    spec = importlib.util.spec_from_file_location("_yt_reviewed_registry_test", INGEST_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


yt = load_ingest()

# Example only: fictional channels, titles and sheets.
REGISTRY_TEXT = """---
title: "Reviewed videos"
---

# Reviewed videos

Some prose before the table, with a pipe | that is not a row.

| Video ID | Channel or series | Video | Destination | Sheet | Reviewed |
|---|---|---|---|---|---|
| `AAAAAAAAAAA` | Garden Talks | How to prune | Excerpt | [[Gardening · Usage sheet]] | 2026-01-10 |
| `BBBBBBBBBBB` | Garden Talks | Soil \\| compost basics | Out | [[Gardening · Usage sheet]] | 2026-01-11 |
| `CCCCCCCCC-_` | Cooking Lab | Knife skills | Reference | [[Cooking · Usage sheet]] | 2026-01-12 |
| `DDDDDDDDDDD` |  | A talk with no channel | Out | [[Talks · Usage sheet]] | 2026-01-13 |
| not-an-id | Garden Talks | broken row | Out | [[Gardening · Usage sheet]] | 2026-01-14 |
"""

NEW_ID = "ZZZZZZZZZZZ"


def watch_url(video_id: str) -> str:
    return "https://www.youtube.com/watch?v=" + video_id


def must_not_fetch(url, ytdlp):
    raise AssertionError("fetch_metadata ran for a video the registry already settled")


def stub_network(metadata_by_url: dict) -> None:
    """Install yt-dlp stubs. metadata_by_url maps a URL to its metadata, or to
    an int: the exit code that fetch_metadata dies with for that URL."""

    def fetch_metadata(url, ytdlp):
        outcome = metadata_by_url[url]
        if isinstance(outcome, int):
            sys.exit(outcome)
        return outcome

    def download_subs(url, lang, source, ytdlp, workdir):
        vtt = workdir / "captions.en.vtt"
        vtt.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHello there.\n\n", encoding="utf-8")
        return vtt

    yt.require_bin = lambda name: "/usr/bin/yt-dlp"
    yt.fetch_metadata = fetch_metadata
    yt.list_subs = lambda url, ytdlp: "Available subtitles:\nen\n"
    yt.pick_lang = lambda prefs, manual, auto: ("en", "manual")
    yt.download_subs = download_subs


def meta(video_id: str, channel: str, title: str = "A new video") -> dict:
    return {"id": video_id, "title": title, "channel": channel, "upload_date": "20260301", "duration": 60}


def run_main(argv: list[str], registry_env: str | None = None):
    """Run ingest.main() with argv; return (rc, stdout, stderr)."""
    old_argv = sys.argv
    old_env = os.environ.get(yt.REVIEWED_REGISTRY_ENV)
    if registry_env is None:
        os.environ.pop(yt.REVIEWED_REGISTRY_ENV, None)
    else:
        os.environ[yt.REVIEWED_REGISTRY_ENV] = registry_env
    out, err = io.StringIO(), io.StringIO()
    sys.argv = ["ingest.py", *argv]
    try:
        with redirect_stdout(out), redirect_stderr(err):
            rc = yt.main()
    finally:
        sys.argv = old_argv
        if old_env is None:
            os.environ.pop(yt.REVIEWED_REGISTRY_ENV, None)
        else:
            os.environ[yt.REVIEWED_REGISTRY_ENV] = old_env
    return rc, out.getvalue(), err.getvalue()


def written_notes(vault: pathlib.Path) -> list[pathlib.Path]:
    """Notes in the script's own output folder, <notes dir>/<channel>/:
    listed one level at a time (no recursive walk)."""
    youtube_dir = vault / yt.YOUTUBE_NOTES_DIR
    if not youtube_dir.is_dir():
        return []
    return sorted(
        note
        for channel_dir in youtube_dir.iterdir() if channel_dir.is_dir()
        for note in channel_dir.glob("*.md")
    )


def new_vault(root: str) -> tuple[pathlib.Path, pathlib.Path]:
    vault = pathlib.Path(root) / "vault"
    vault.mkdir()
    registry = vault / "Reviewed videos.md"
    registry.write_text(REGISTRY_TEXT, encoding="utf-8")
    return vault, registry


# ---- 1. Pure parsing ---------------------------------------------------------
parsed = yt.parse_reviewed_registry(REGISTRY_TEXT)
check(sorted(parsed.videos) == ["AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCC-_", "DDDDDDDDDDD"],
      "1a parse: one entry per row with an 11-character ID; header, prose and broken rows skipped",
      repr(sorted(parsed.videos)))
first = parsed.videos.get("AAAAAAAAAAA")
check(first is not None and (first.destination, first.sheet, first.reviewed_on, first.channel)
      == ("Excerpt", "Gardening · Usage sheet", "2026-01-10", "Garden Talks"),
      "1b parse: destination, sheet without [[ ]], date and channel", repr(first))
second = parsed.videos.get("BBBBBBBBBBB")
check(second is not None and second.destination == "Out" and second.sheet == "Gardening · Usage sheet",
      "1c parse: an escaped pipe inside the title does not shift the columns", repr(second))
check(parsed.sheets_for_channel("garden talks") == ("Gardening · Usage sheet",),
      "1d channel lookup ignores case and punctuation, one sheet listed once",
      repr(parsed.sheets_for_channel("garden talks")))
check(parsed.sheets_for_channel("", "Unknown") == (),
      "1e an empty or unknown channel has no sheet (the blank channel cell indexes nothing)")
check(yt.parse_reviewed_registry("no table here\n").videos == {},
      "1f a text with no table parses to an empty registry")
suffixed = yt.parse_reviewed_registry(
    "| `EEEEEEEEEEE` | Garden Talks - YouTube Channel | x | Out | [[Pruning sheet]] | 2026-01-15 |\n"
    "| `FFFFFFFFFFF` | Garden Talks | y | Out | [[Gardening · Usage sheet]] | 2026-01-16 |\n"
)
check(suffixed.sheets_for_channel("Garden Talks") == ("Pruning sheet", "Gardening · Usage sheet"),
      "1g a channel written with a « - YouTube Channel» suffix matches the bare channel name",
      repr(suffixed.sheets_for_channel("Garden Talks")))

# ---- 2. Video ID from the URL, before any network call -----------------------
for label, url, expected in [
    ("watch", "https://www.youtube.com/watch?v=AAAAAAAAAAA&t=10s", "AAAAAAAAAAA"),
    ("watch, v not first", "https://www.youtube.com/watch?feature=share&v=CCCCCCCCC-_", "CCCCCCCCC-_"),
    ("short link", "https://youtu.be/AAAAAAAAAAA?si=xyz", "AAAAAAAAAAA"),
    ("short link with a stray ?v=", "https://youtu.be/ZZZZZZZZZZZ?v=AAAAAAAAAAA", "ZZZZZZZZZZZ"),
    ("shorts", "https://www.youtube.com/shorts/AAAAAAAAAAA", "AAAAAAAAAAA"),
    ("embed", "https://www.youtube.com/embed/AAAAAAAAAAA", "AAAAAAAAAAA"),
    ("live", "https://www.youtube.com/live/AAAAAAAAAAA?feature=share", "AAAAAAAAAAA"),
    ("channel handle", "https://www.youtube.com/@gardentalks", None),
    ("too long an ID", "https://www.youtube.com/watch?v=AAAAAAAAAAAA", None),
    ("watch with a video path in the fragment", "https://www.youtube.com/watch?v=ZZZZZZZZZZZ#/shorts/AAAAAAAAAAA", "ZZZZZZZZZZZ"),
    ("short link with a short link in the fragment", "https://youtu.be/ZZZZZZZZZZZ#youtu.be/AAAAAAAAAAA", "ZZZZZZZZZZZ"),
    ("watch with a video path in another parameter", "https://www.youtube.com/watch?v=ZZZZZZZZZZZ&ref=youtu.be/AAAAAAAAAAA", "ZZZZZZZZZZZ"),
    ("only the fragment names a video", "https://www.youtube.com/@gardentalks#watch?v=AAAAAAAAAAA", None),
    ("mobile host", "https://m.youtube.com/watch?v=AAAAAAAAAAA", "AAAAAAAAAAA"),
    ("no scheme", "youtu.be/AAAAAAAAAAA", "AAAAAAAAAAA"),
]:
    got = yt.video_id_from_url(url)
    check(got == expected, f"2 video ID from URL: {label}", f"got {got!r}")

# ---- 3. Path resolution --------------------------------------------------------
vault_example = pathlib.Path("/vault")
check(yt.resolve_registry_path(None, None, vault_example) is None,
      "3a not configured: no registry path")
check(yt.resolve_registry_path(None, "Notes/Reviewed.md", vault_example) == vault_example / "Notes/Reviewed.md",
      "3b a relative path resolves against the vault root")
check(yt.resolve_registry_path("/abs/flag.md", "Notes/Reviewed.md", vault_example) == pathlib.Path("/abs/flag.md"),
      "3c --registry wins over the environment variable")
check(yt.resolve_registry_path(None, "  ", vault_example) is None,
      "3d a blank environment variable counts as not configured")

# ---- 4. An already-reviewed video is not written --------------------------------
with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    stub_network({})
    yt.fetch_metadata = must_not_fetch
    rc, out, err = run_main([watch_url("AAAAAAAAAAA"), "--vault", str(vault), "--registry", str(registry)])
    check(rc == yt.EXIT_ALREADY_REVIEWED and rc != 0, "4a reviewed video: exits EXIT_ALREADY_REVIEWED (non-zero)",
          f"rc={rc} err={err!r}")
    check(written_notes(vault) == [], "4b reviewed video: nothing is written")
    check("2026-01-10" in out and "Excerpt" in out and "Gardening · Usage sheet" in out,
          "4c the notice names the date, the destination and the sheet", repr(out))
    check("--reingest" in out, "4d the notice names the explicit way back", repr(out))

# ---- 5. The ID only shows up in the metadata (URL form not recognised) ------------
with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    odd_url = "https://m.youtube.com/attribution_link?u=/watch%3Fv%3DAAAAAAAAAAA"
    stub_network({odd_url: meta("AAAAAAAAAAA", "Garden Talks")})
    rc, out, err = run_main([odd_url, "--vault", str(vault), "--registry", str(registry)])
    check(rc == yt.EXIT_ALREADY_REVIEWED and written_notes(vault) == [],
          "5 the metadata ID is checked too: still skipped, nothing written", f"rc={rc} out={out!r}")

# ---- 6. --reingest: written, pending review, with the earlier verdict --------------
with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    url = watch_url("BBBBBBBBBBB")
    stub_network({url: meta("BBBBBBBBBBB", "Garden Talks", "Soil basics")})
    rc, out, err = run_main([url, "--vault", str(vault), "--registry", str(registry), "--reingest"])
    notes = written_notes(vault)
    check(rc == 0 and len(notes) == 1, "6a --reingest writes the note and exits 0", f"rc={rc} notes={notes}")
    body = notes[0].read_text(encoding="utf-8") if notes else ""
    check("Pending review" in body and "2026-01-11" in body and "Out" in body
          and "[[Gardening · Usage sheet]]" in body,
          "6b the note carries a pending-review callout with the earlier verdict", body[:600])
    check("re-ingested" in out.lower() or "reingest" in out.lower(),
          "6c the run says the video came back by explicit decision", repr(out))

# ---- 7. New video from a channel that has a sheet ---------------------------------
with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    url = watch_url(NEW_ID)
    stub_network({url: meta(NEW_ID, "Garden Talks")})
    rc, out, err = run_main([url, "--vault", str(vault)], registry_env=str(registry))
    notes = written_notes(vault)
    check(rc == 0 and len(notes) == 1, "7a known channel, new video: written, exit 0", f"rc={rc} err={err!r}")
    body = notes[0].read_text(encoding="utf-8") if notes else ""
    check("Pending review" in body and "[[Gardening · Usage sheet]]" in body,
          "7b the note is marked pending review against the channel's sheet", body[:600])
    check("Gardening · Usage sheet" in out, "7c the run names the channel's sheet", repr(out))
    check(body.startswith("---\n") and body.count("\n---\n") >= 1,
          "7d the frontmatter still opens the file (the callout goes in the body)")

# ---- 8. New video, channel not in the registry: plain write --------------------------
with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    url = watch_url(NEW_ID)
    stub_network({url: meta(NEW_ID, "Somebody Else")})
    rc, out, err = run_main([url, "--vault", str(vault), "--registry", str(registry)])
    notes = written_notes(vault)
    body = notes[0].read_text(encoding="utf-8") if notes else ""
    check(rc == 0 and len(notes) == 1 and "Pending review" not in body,
          "8 unknown channel and ID: written with no callout", f"rc={rc}")

# ---- 9. Registry configured but missing or unreadable: go on, one line --------------
for label, make_path in [
    ("missing file", lambda vault: vault / "No such registry.md"),
    ("a directory, not a file", lambda vault: vault),
    ("a ~user that does not exist", lambda vault: "~no-such-user-ab3216/Reviewed videos.md"),
]:
    with tempfile.TemporaryDirectory() as tmp:
        vault, _ = new_vault(tmp)
        url = watch_url("AAAAAAAAAAA")
        stub_network({url: meta("AAAAAAAAAAA", "Garden Talks")})
        rc, out, err = run_main([url, "--vault", str(vault), "--registry", str(make_path(vault))])
        registry_lines = [ln for ln in (out + err).splitlines() if "registry" in ln.lower()]
        check(rc == 0 and len(written_notes(vault)) == 1,
              f"9a {label}: the ingest goes on and writes", f"rc={rc} err={err!r}")
        check(len(registry_lines) == 1, f"9b {label}: exactly one line says the registry was not read",
              repr(registry_lines))

with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    registry.write_bytes(b"| `AAAAAAAAAAA` | \xff\xfe broken bytes |\n")
    url = watch_url(NEW_ID)
    stub_network({url: meta(NEW_ID, "Garden Talks")})
    rc, out, err = run_main([url, "--vault", str(vault), "--registry", str(registry)])
    registry_lines = [ln for ln in (out + err).splitlines() if "registry" in ln.lower()]
    check(rc == 0 and len(written_notes(vault)) == 1 and len(registry_lines) == 1,
          "9c a registry that is not valid UTF-8: goes on, one line", f"rc={rc} lines={registry_lines!r}")

# ---- 10. Not configured: no registry chatter at all ----------------------------------
with tempfile.TemporaryDirectory() as tmp:
    vault, _ = new_vault(tmp)
    url = watch_url("AAAAAAAAAAA")
    stub_network({url: meta("AAAAAAAAAAA", "Garden Talks")})
    rc, out, err = run_main([url, "--vault", str(vault)])
    check(rc == 0 and len(written_notes(vault)) == 1 and "registry" not in (out + err).lower(),
          "10 no registry configured: behaves as before, silently", f"rc={rc} out={out!r} err={err!r}")

# ---- 11. A batch counts the videos skipped as already reviewed -------------------------
with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    urls = [watch_url("AAAAAAAAAAA"), watch_url(NEW_ID), watch_url("YYYYYYYYYYY"), watch_url("CCCCCCCCC-_")]
    stub_network({
        urls[1]: meta(NEW_ID, "Somebody Else", "First new"),
        urls[2]: meta("YYYYYYYYYYY", "Somebody Else", "Second new"),
    })
    rc, out, err = run_main([*urls, "--vault", str(vault), "--registry", str(registry)])
    summary = [ln for ln in out.splitlines() if ln.lower().startswith("batch")]
    check(len(written_notes(vault)) == 2, "11a batch: the two new videos are written")
    check(len(summary) == 1 and "2 written" in summary[0] and "2 skipped as already reviewed" in summary[0],
          "11b batch: the summary counts written and skipped", repr(summary))
    check(rc == yt.EXIT_ALREADY_REVIEWED, "11c batch with skips and no failures: EXIT_ALREADY_REVIEWED",
          f"rc={rc}")

# ---- 12. A failing video does not stop the batch ----------------------------------------
with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    urls = [watch_url("XXXXXXXXXXX"), watch_url(NEW_ID)]
    stub_network({urls[0]: 3, urls[1]: meta(NEW_ID, "Somebody Else")})
    rc, out, err = run_main([*urls, "--vault", str(vault), "--registry", str(registry)])
    summary = [ln for ln in out.splitlines() if ln.lower().startswith("batch")]
    check(len(written_notes(vault)) == 1 and len(summary) == 1 and "1 failed" in summary[0],
          "12a batch: the next video still runs after a failure, and the failure is counted", repr(summary))
    check(rc == 3, "12b batch with a failure: exits with that failure's code", f"rc={rc}")

with tempfile.TemporaryDirectory() as tmp:
    vault, registry = new_vault(tmp)
    urls = [watch_url("XXXXXXXXXXX"), watch_url(NEW_ID)]
    stub_network({urls[0]: meta("XXXXXXXXXXX", "Somebody Else", "Disk full"),
                  urls[1]: meta(NEW_ID, "Somebody Else", "Still written")})
    real_write_vault_file = yt.write_vault_file

    def write_or_fail(*args, **kwargs):
        if "XXXXXXXXXXX" in repr(args) + repr(kwargs):
            raise OSError(28, "No space left on device")
        return real_write_vault_file(*args, **kwargs)

    yt.write_vault_file = write_or_fail
    try:
        rc, out, err = run_main([*urls, "--vault", str(vault), "--registry", str(registry)])
    finally:
        yt.write_vault_file = real_write_vault_file
    summary = [ln for ln in out.splitlines() if ln.lower().startswith("batch")]
    check(len(written_notes(vault)) == 1 and len(summary) == 1 and "1 failed" in summary[0],
          "12c batch: a note that cannot be written is that video's failure; the rest runs and the summary prints",
          f"summary={summary!r} err={err!r}")
    check(rc == 1 and "OSError" in err, "12d batch with a write error: exits 1 and names the error",
          f"rc={rc} err={err!r}")

# ---- 13. A single failing video keeps its old exit code ------------------------------
with tempfile.TemporaryDirectory() as tmp:
    vault, _ = new_vault(tmp)
    url = watch_url(NEW_ID)
    stub_network({url: 3})
    try:
        rc, out, err = run_main([url, "--vault", str(vault)])
    except SystemExit as stop:
        rc, out = stop.code, ""
    check(rc == 3 and not any(ln.lower().startswith("batch") for ln in out.splitlines()),
          "13 single video failure: exit code 3 as before, no batch summary", f"rc={rc}")

# ---- 14. Channel names: non-Latin scripts and punctuation (AB#3226) ------------------
# Scenario 1: a channel written without Latin letters matches its sheet.
# Scenario 2: punctuation does not split two spellings of one channel.
for label, registry_channel, video_channel in [
    ("14a a channel written without Latin letters (園芸)", "園芸", "園芸"),
    ("14b punctuation does not split Garden.Talks from GardenTalks", "Garden.Talks", "GardenTalks"),
]:
    with tempfile.TemporaryDirectory() as tmp:
        vault = pathlib.Path(tmp) / "vault"
        vault.mkdir()
        registry = vault / "Reviewed videos.md"
        registry.write_text(
            f"| `AAAAAAAAAAA` | {registry_channel} | Old video | Out | [[Channel sheet]] | 2026-01-10 |\n",
            encoding="utf-8",
        )
        url = watch_url(NEW_ID)
        stub_network({url: meta(NEW_ID, video_channel)})
        rc, out, err = run_main([url, "--vault", str(vault), "--registry", str(registry)])
        notes = written_notes(vault)
        body = notes[0].read_text(encoding="utf-8") if notes else ""
        check(rc == 0 and len(notes) == 1 and "Pending review" in body and "[[Channel sheet]]" in body
              and "Channel sheet" in out,
              label + ": the new video's note carries the pending-review callout naming that sheet",
              f"rc={rc} out={out!r} err={err!r}")

# The same key, pure: the forms one channel name takes between a page title,
# yt-dlp and a hand-typed registry row.
names = yt.parse_reviewed_registry(
    "| `GGGGGGGGGGG` | Garden Talks | x | Out | [[Garden sheet]] | 2026-01-10 |\n"
    "| `HHHHHHHHHHH` | 園芸 - YouTube Channel | x | Out | [[Engei sheet]] | 2026-01-10 |\n"
    "| `IIIIIIIIIII` | Jardín Café | x | Out | [[Jardin sheet]] | 2026-01-10 |\n"
    "| `JJJJJJJJJJJ` | 🌱🌱 | x | Out | [[Sprout sheet]] | 2026-01-10 |\n"
    "| `KKKKKKKKKKK` | YouTube | x | Out | [[Bare sheet]] | 2026-01-10 |\n"
    "| `LLLLLLLLLLL` | Комнатные растения | x | Out | [[Plants sheet]] | 2026-01-10 |\n"
    "| `MMMMMMMMMMM` | ❤️ | x | Out | [[Heart sheet]] | 2026-01-10 |\n"
)
for label, lookup, expected in [
    ("14c case, spaces, hyphens, underscores and dots do not split a name", "garden_talks", ("Garden sheet",)),
    ("14d the same name with no spaces at all", "GARDEN-TALKS", ("Garden sheet",)),
    ("14e full-width letters match their plain form", "Ｇａｒｄｅｎ Ｔａｌｋｓ", ("Garden sheet",)),
    ("14f a « - YouTube Channel» suffix is dropped after a non-Latin name", "園芸", ("Engei sheet",)),
    ("14g a decomposed accent (NFD) matches the composed one", "Jardín Café", ("Jardin sheet",)),
    ("14h a name made only of symbols still has a key", "🌱🌱", ("Sprout sheet",)),
    ("14i a channel named just «YouTube» keeps its name", "youtube", ("Bare sheet",)),
    ("14j a Cyrillic name matches regardless of case", "КОМНАТНЫЕ РАСТЕНИЯ", ("Plants sheet",)),
    ("14k a different non-Latin name does not match", "盆栽", ()),
    ("14m two emoji names do not meet on their variation selector", "⭐️", ()),
    ("14n an emoji name with a variation selector matches itself", "❤️", ("Heart sheet",)),
    ("14o an emoji name matches with or without its variation selector", "🌱️🌱️", ("Sprout sheet",)),
    ("14l a blank name still matches nothing", "  ", ()),
]:
    found = names.sheets_for_channel(lookup)
    check(found == expected, label, repr(found))

if FAILURES:
    print(f"{len(FAILURES)} failure(s)")
    sys.exit(1)
print("test_ingest_youtube_reviewed_registry: all passed")
