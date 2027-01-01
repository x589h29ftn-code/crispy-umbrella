import numpy as np

from plaud_sync import sound, vaktermen
from plaud_sync.library import replace_words
from plaud_sync.transcribe import HINTS, downloaded, hint_text, model_folder


def test_terms_are_corrected_without_breaking_sentences():
    text = "Prognose en resultaten rekening in Visie planner. De BTW aangifte; jaar rekeningen niet."
    assert replace_words(text, vaktermen.starter()) == (
        "Prognose en resultatenrekening in Visionplanner. De btw-aangifte; jaar rekeningen niet."
    )


def test_own_names_come_first_and_the_hint_fits():
    words = {**vaktermen.starter(), "Jansen": "Janssen", "Bakkerij De Vries": "Bakkerij De Vries"}
    text = hint_text(vaktermen.hints(words))
    assert text.startswith("Janssen, Bakkerij De Vries, Visionplanner, Exact Online")
    assert "resultatenrekening, prognose" in text and len(text) <= HINTS


def test_quiet_voice_becomes_louder_and_loud_voice_stays():
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 0.0005, 16000 * 12).astype("float32")
    tone = np.sin(np.arange(16000 * 3) / 5).astype("float32")
    sample = noise.copy()
    sample[16000 * 1 : 16000 * 4] += 0.3 * tone  # dichtbij
    sample[16000 * 6 : 16000 * 9] += 0.01 * tone  # ver weg
    result = sound.level(sample)
    assert len(result) == len(sample) and np.abs(result).max() <= 1
    np.testing.assert_allclose(result[16000 : 16000 * 4], sample[16000 : 16000 * 4], rtol=0.01, atol=0.002)
    assert np.abs(result[16000 * 7 : 16000 * 8]).max() > 8 * np.abs(sample[16000 * 7 : 16000 * 8]).max()
    assert np.abs(result[16000 * 10 : 16000 * 12]).max() < 0.01  # stilte blijft stil


def test_downloaded_models_are_remembered():
    assert downloaded() == []
    folder = model_folder("large-v3-turbo")
    folder.mkdir(parents=True)
    (folder / "compleet").touch()
    assert downloaded() == ["best"]
