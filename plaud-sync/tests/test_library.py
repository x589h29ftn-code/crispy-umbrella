import os

import pytest

from plaud_sync.library import Library
from plaud_sync.protocol import PlaudError


@pytest.fixture
def library(tmp_path):
    return Library(tmp_path / "opnames")


def add(library, text=None, when=1790000000):
    path = library.add(b"OggS", when)
    if text:
        path.with_suffix(".txt").write_text(text, "utf-8-sig")
    return library.relative(path)


def test_folders_are_real_folders(library):
    client = library.create_folder("", "Bakkerij Jansen")
    year = library.create_folder(client, "2026")
    assert (library.root / "Bakkerij Jansen" / "2026").is_dir()
    one = add(library, "btw-aangifte")
    [moved] = library.move([one], year)
    assert moved.startswith("Bakkerij Jansen/2026/")
    assert library.transcript(moved) == "btw-aangifte"
    assert library.rename_folder(client, "Jansen BV") == "Jansen BV"
    snapshot = library.snapshot()
    assert snapshot["folders"] == ["Nieuw", "Jansen BV", "Jansen BV/2026"]
    assert snapshot["recordings"][0]["folder"] == "Jansen BV/2026"
    with pytest.raises(PlaudError, match="lege map"):
        library.delete_folder("Jansen BV")


def test_same_name_never_overwrites(library):
    first, second = add(library, "een"), add(library, "twee")
    assert first != second
    folder = library.create_folder("", "A")
    [a] = library.move([first], folder)
    renamed = library.rename(second, os.path.basename(a)[:-4])
    [b] = library.move([renamed], folder)
    assert a != b
    assert {library.transcript(a), library.transcript(b)} == {"een", "twee"}


def test_rename_and_transcript_follow_while_transcribing(library):
    one = add(library)
    library.transcribing = library.path(one)
    renamed = library.rename(one, "Gesprek: Jansen / 2026?")
    assert renamed == "Nieuw/Gesprek Jansen 2026.ogg"
    folder = library.create_folder("", "Klant")
    [moved] = library.move([renamed], folder)
    library.rename_folder(folder, "Klant B")
    library.finish_transcript([{"at": "00:00:00", "speaker": "Spreker 1", "text": "hallo"}])
    moved = moved.replace("Klant", "Klant B")
    assert library.transcript(moved) == "[00:00:00] Spreker 1: hallo\n"
    assert library.lines(moved) == [{"at": "00:00:00", "speaker": "Spreker 1", "text": "hallo"}]
    assert library.pending(set()) is None


def test_paths_stay_inside_root(library, tmp_path):
    (tmp_path / "geheim.ogg").write_bytes(b"x")
    for bad in ("../geheim.ogg", str(tmp_path / "geheim.ogg")):
        with pytest.raises(PlaudError):
            library.audio(bad)
    for bad in ("", "..", "CON", "///"):
        with pytest.raises(PlaudError):
            library.create_folder("", bad)
    for action in (lambda: library.delete_folder(""), lambda: library.rename_folder("Nieuw", "x")):
        with pytest.raises(PlaudError):
            action()


def test_search_and_pending(library):
    old, new = add(library, "Loonheffing besproken"), add(library, when=1790009999)
    assert library.search("LOON besproken") == [old]
    assert library.relative(library.pending(set())) == new
    assert library.pending({library.path(new)}) is None


def test_speakers_words_and_manual_edits(library):
    one = add(library)
    library.transcribing = library.path(one)
    library.finish_transcript(
        [
            {"at": "00:00:00", "speaker": "Spreker 1", "text": "Let op: Jansen komt."},
            {"at": "00:00:05", "speaker": "Spreker 2", "text": "Goed, jansen en Jansens."},
        ]
    )
    library.rename_speaker(one, "Spreker 1", "Mevr. De Vries")
    library.replace_word(one, "Jansen", "Janssen")
    library.edit_line(one, 1, "Goed, Janssen en Jansens.", "Prima.", "Mevr. De Vries")
    assert library.transcript(one) == (
        "[00:00:00] Mevr. De Vries: Let op: Janssen komt.\n[00:00:05] Mevr. De Vries: Prima.\n"
    )
    assert library.details(one)["speakers"] == ["Mevr. De Vries"]
    with pytest.raises(PlaudError, match="intussen gewijzigd"):
        library.edit_line(one, 1, "Goed, Janssen en Jansens.", "x", None)


def test_everything_moves_together_and_own_edits_survive(library):
    one = add(library, "tekst")

    def summary(name, text):
        return lambda d: d.update(summaries=[*d["summaries"], {"id": name, "text": text}], chosen=name)

    library.change(one, lambda d: d.update(tags=["btw"]))
    library.change(one, summary("a", "# Eerste"))
    folder = library.create_folder("", "Klant")
    [moved] = library.move([one], folder)
    path = library.path(moved)
    assert sorted(p.suffix for p in path.parent.iterdir()) == [".json", ".md", ".ogg", ".txt"]
    assert not list((library.root / "Nieuw").iterdir())
    library.change(moved, summary("b", "# Tweede"))
    assert path.with_suffix(".md").read_text("utf-8-sig") == "# Tweede"
    path.with_suffix(".md").write_text("zelf verbeterd", "utf-8")
    library.change(moved, lambda d: d.update(chosen="a"))
    assert path.with_suffix(".md").read_text("utf-8-sig") == "# Eerste"
    kept = [p for p in path.parent.glob("*eigen versie*")]
    assert [p.read_text("utf-8") for p in kept] == ["zelf verbeterd"]
    assert library.search("btw tweede") == [moved]
    path.with_suffix(".json").write_text("[kapot", "utf-8")
    assert library.snapshot()["recordings"][0]["tags"] == []  # geen vastloper
    assert library.transcript(moved) == "tekst"


def test_speaker_assignment():
    from plaud_sync.speakers import assign, to_cards

    turns = [(0.0, 4.0, 3), (4.0, 9.0, 0), (9.5, 12.0, 3)]
    segments = [
        {"start": 0.2, "end": 3.8, "text": " Goedemorgen.", "words": []},
        {
            "start": 4.0,
            "end": 11.5,
            "text": " Dag samen. Ga zitten.",
            "words": [(4.1, 5.0, " Dag"), (5.0, 6.5, " samen."), (9.6, 10.2, " Ga"), (10.2, 11.4, " zitten.")],
        },
    ]
    assert [(c["speaker"], c["text"]) for c in to_cards(assign(segments, turns))] == [
        ("Spreker 1", "Goedemorgen."),
        ("Spreker 2", "Dag samen."),
        ("Spreker 1", "Ga zitten."),
    ]
    alone = to_cards(assign(segments, []))
    assert [(c["speaker"], c["text"]) for c in alone] == [(None, "Goedemorgen. Dag samen. Ga zitten.")]


def test_whisper_can_read_our_audio(tmp_path):
    """Bewaakt dat de versies van faster-whisper en av bij elkaar passen."""
    from fake_device import speech_file
    from faster_whisper.audio import decode_audio

    path = tmp_path / "opname.ogg"
    path.write_bytes(speech_file(3))
    assert 2.9 < len(decode_audio(str(path))) / 16000 < 3.1


def test_move_folder(library):
    for parent, name in (("", "A"), ("A", "2026"), ("", "B"), ("B", "2026"), ("B", "leeg")):
        library.create_folder(parent, name)
    path = library.add(b"geluid", 1700000000, "gesprek", "A/2026")
    path.with_suffix(".txt").write_text("tekst", "utf-8")
    library.transcribing = path
    for source, target in (("A/2026", "B"), ("A", "A"), ("A", "A/2026"), ("A", "Nieuw"), ("Nieuw", "A"), ("A", "../weg")):
        with pytest.raises(PlaudError):
            library.move_folder(source, target)
    assert library.move_folder("A", "B/leeg") == "B/leeg/A"
    moved = library.path("B/leeg/A/2026/gesprek.ogg")
    assert moved.exists() and moved.with_suffix(".txt").exists() and library.transcribing == moved
    assert library.move_folder("B/leeg/A", "") == "A"
