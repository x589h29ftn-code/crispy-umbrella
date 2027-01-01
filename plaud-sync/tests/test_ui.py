"""Bedient de echte interface in een browser, met de echte App en een nep-recorder erachter."""

import asyncio
import json
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from fake_device import encrypt_recording, speech_file  # noqa: E402
from test_recorder import linked  # noqa: E402, F401

UI = Path(__file__).parent.parent / "plaud_sync" / "ui.html"


@pytest.fixture
def recordings(keys):
    audio = speech_file(20)
    return {1790000000 + i * 86400: encrypt_recording(audio, keys[1]) for i in range(4)}


@pytest.fixture
def page(linked):  # noqa: F811
    with sync_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch()
        except sync_api.Error:
            browser = play.chromium.launch(executable_path="/opt/pw-browsers/chromium")
        page = browser.new_page(viewport={"width": 1180, "height": 720}, locale="nl-NL")
        page.set_default_timeout(8000)
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.expose_function("pyCall", lambda action, args: linked[0].call(action, args))
        page.add_init_script("window.pywebview = {api: {call: (a, b) => window.pyCall(a, b)}}")
        page.goto("about:blank")
        yield page
        browser.close()
        assert page.errors == []


def show(page):
    page.evaluate("window.pywebview = {api: {call: (a, b) => window.pyCall(a, b)}}")
    page.set_content(UI.read_text("utf-8"))


LINES = [
    {"at": "00:00:00", "speaker": "Spreker 1", "text": "Goedemiddag, we bespreken de btw van Jansen."},
    {"at": "00:00:12", "speaker": "Spreker 2", "text": "<b>Akkoord</b>"},
]


@pytest.fixture
def filled(page, linked):  # noqa: F811
    """De interface met vier opgehaalde en getranscribeerde opnames."""
    app, _ = linked

    class Whisper:
        def transcribe(self, *args):
            self.count = args[-1]
            return [dict(line) for line in LINES]

    app.transcriber = Whisper()
    show(page)
    page.click("#sync:enabled")
    page.wait_for_selector(".item >> nth=3")
    page.wait_for_function("document.querySelector('#job-sync span').textContent.startsWith('4 nieuwe opnames')")
    while app.transcribe_next():
        pass
    page.wait_for_function("!document.querySelector('#tree').textContent.includes('transcript')")
    return app


def test_organise_recordings(page, filled):
    root = filled.library.root
    # Map maken en een opname erheen slepen; het geluid speelt door
    page.click("#new-folder")
    page.fill("dialog[open] input", "Bakkerij Jansen")
    page.keyboard.press("Enter")
    page.wait_for_selector(".folder.on >> text=Bakkerij Jansen")
    first = page.locator(".item").first
    name = first.locator(".cut").first.text_content()
    first.click()
    page.wait_for_function("document.querySelector('#audio').duration > 19")
    page.evaluate("window.src = document.querySelector('#audio').src")
    first.drag_to(page.locator(".folder", has_text="Bakkerij Jansen"))
    page.wait_for_function("document.querySelector('#move').value === 'Bakkerij Jansen'")
    assert (root / "Bakkerij Jansen" / f"{name}.ogg").exists() and (root / "Bakkerij Jansen" / f"{name}.txt").exists()
    page.fill("#title", "Jaargesprek")
    page.keyboard.press("Enter")
    page.wait_for_selector(".item.on >> text=Jaargesprek")
    assert (root / "Bakkerij Jansen" / "Jaargesprek.txt").exists()
    assert page.evaluate("document.querySelector('#audio').src === window.src")

    # Klikken op een regel speelt af; tekst uit een opname wordt nooit als HTML uitgevoerd
    page.click(".line >> text=<b>Akkoord</b>")
    page.wait_for_function("document.querySelector('#audio').currentTime >= 12")
    page.wait_for_selector(".line.now >> text=Akkoord")

    # Labels
    page.fill("#new-tag", "btw")
    page.keyboard.press("Enter")
    page.wait_for_selector("#chips >> text=btw")
    page.click("#tags >> text=btw")
    page.wait_for_selector("text=Gevonden (1)")
    page.click("#tags >> text=btw")

    # Meerdere tegelijk via het keuzemenu
    others = page.locator(".item:not(.on)")
    others.nth(0).click()
    others.nth(0).click(modifiers=["Control"])
    page.wait_for_selector("text=Jaargesprek")
    chosen = page.locator(".item.on").count()
    page.select_option("#move", "Bakkerij Jansen")
    page.wait_for_function("document.querySelector('#move').value === 'Bakkerij Jansen'")
    assert chosen == 2 and len(list((root / "Bakkerij Jansen").glob("*.ogg"))) >= 2

    page.fill("#search", "btw jaargesprek")
    page.wait_for_selector("text=Gevonden (1)")
    page.fill("#search", "")
    page.wait_for_selector("text=Alle opnames")

    # Een volle map kan niet weg
    page.hover(".folder >> text=Bakkerij Jansen")
    page.click("[aria-label='Map Bakkerij Jansen aanpassen']")
    page.click("dialog >> text=Verwijderen")
    page.wait_for_selector("dialog >> text=Alleen een lege map kan weg")


def test_correct_transcript(page, filled):
    page.locator(".item").first.click()
    page.click(".tag >> text=Spreker 1")
    page.fill("dialog[open] input", "Mevr. De Vries")
    page.click("dialog[open] >> text=Opslaan")
    page.wait_for_selector(".tag >> text=Mevr. De Vries")
    page.hover(".line >> nth=0")
    page.click(".line >> nth=0 >> .edit")
    page.fill("dialog[open] textarea", "Goedemiddag, we bespreken de btw van Janssen.")
    page.click("dialog[open] >> text=Opslaan")
    page.click("dialog[open] >> text=Onthouden")
    page.wait_for_selector(".line >> text=btw van Janssen.")
    page.click("#again")
    page.select_option("dialog[open] select", "3")
    page.click("dialog[open] button.primary")
    page.wait_for_selector("text=Het transcript volgt automatisch.")
    assert filled.transcribe_next() and filled.transcriber.count == 3
    page.wait_for_selector(".line >> text=btw van Janssen.")
    page.click("#options")
    words = page.input_value("#words").splitlines()
    assert words[0] == "Visionplanner" and words[-1] == "Jansen = Janssen"
    page.fill("#words", "Jansen = Janssen\nVisionplanner")
    page.select_option("[data-option=theme]", "light")
    page.click("#settings >> text=Sluiten")
    page.wait_for_function("document.documentElement.dataset.theme === 'light'")
    page.wait_for_function("state.words.Visionplanner")


def test_claude(page, filled, fake_claude):
    filled.check_claude()
    page.locator(".item").first.click()
    page.click("#tabs >> text=Samenvatting")
    page.select_option("#controls select", "klant")
    page.click("#controls >> text=Samenvatten")
    page.click("dialog[open] >> text=Annuleren")
    assert fake_claude() == []  # eerst toestemming
    page.click("#controls >> text=Samenvatten")
    page.click("dialog[open] >> text=Versturen")
    page.wait_for_selector("#content h3 >> text=Kwartaalgesprek bakkerij")
    page.wait_for_selector("#content li >> text=<img src=x")
    page.wait_for_function("document.querySelector('#audio').duration > 19")
    page.click("#content .at")
    page.wait_for_function("document.querySelector('#audio').currentTime >= 12")
    page.click("text=Gebruik deze titel als naam")
    page.wait_for_selector(".item.on >> text=Kwartaalgesprek bakkerij")
    page.click("#tabs >> text=Mindmap")
    page.click("text=Mindmap maken")
    page.wait_for_selector(".map .label >> text=Nieuwe oven")
    page.click("#tabs >> text=Vragen")
    page.fill("#composer textarea", "Wanneer komen de facturen?")
    page.keyboard.press("Enter")
    page.wait_for_selector(".turn strong >> text=vrijdag")
    page.click("#sensitive")
    page.wait_for_selector("text=Gevoelige opname")
    assert page.is_hidden("#composer")
    page.click(".folder >> text=Alle opnames")
    page.click("#tabs >> text=Vragen")
    page.click("text=Welke acties staan er nog open?")
    page.wait_for_selector("dialog[open] >> text=3 opnames")
    page.click("dialog[open] >> text=Versturen")
    page.wait_for_selector("text=3 gebruikt, 1 niet meegenomen")


def test_write_actions_word_and_import(page, filled, tmp_path):
    import docx

    sound = tmp_path / "Dictaat oud.wav"
    import wave

    with wave.open(str(sound), "wb") as out:
        out.setparams((2, 2, 44100, 0, "NONE", ""))
        out.writeframes(b"\x10\x00" * 2 * 44100 * 3)
    choices = []

    class Window:
        def create_file_dialog(self, *args, **options):
            return choices.pop(0)

    filled.window = Window()
    page.locator(".item").first.click()
    page.click("#tabs >> text=Samenvatting")
    page.click("text=Zelf schrijven")
    page.click("dialog[open] >> text=Opsomming")
    page.keyboard.type("Btw besproken")
    page.keyboard.press("Escape")  # per ongeluk dicht: de tekst blijft bewaard
    page.click("text=Zelf schrijven")
    assert page.input_value("dialog[open] textarea") == "- Btw besproken"
    page.click("dialog[open] >> text=Opslaan")
    page.wait_for_selector("#content li >> text=Btw besproken")

    page.click("#tabs >> text=Acties")
    page.click("text=Actie toevoegen")
    page.fill("dialog[open] textarea", "Aangifte indienen")
    page.fill("dialog[open] input[type=date]", "2020-01-31")
    page.click("dialog[open] >> text=Opslaan")
    page.wait_for_selector(".action .late >> text=31-01-2020")

    target = tmp_path / "uit.docx"
    choices.append(str(target))
    page.click("#word")
    page.check("dialog[open] >> text=Transcript")
    page.click("dialog[open] >> text=Opslaan >> nth=-1")
    page.wait_for_function("!document.querySelector('dialog[open]')")
    page.wait_for_timeout(700)
    document = docx.Document(str(target))
    text = "\n".join(p.text for p in document.paragraphs)
    assert "Btw besproken" in text and "Spreker 2: <b>Akkoord</b>" in text
    assert document.tables[0].rows[1].cells[0].text == "Aangifte indienen"

    page.click(".folder >> text=Alle opnames")
    page.click("#tabs >> text=Acties")
    page.check(".action input")
    page.wait_for_selector("text=Alles is klaar.")
    page.click("text=Toon ook wat klaar is (1)")
    page.wait_for_selector(".action.done >> text=Aangifte indienen")

    choices.append([str(sound)])
    page.click("#import")
    page.wait_for_selector(".item >> text=Dictaat oud")
    page.click(".item >> text=Dictaat oud")
    page.select_option("[data-option=speed]", "1.5")
    page.wait_for_function("document.querySelector('#audio').playbackRate === 1.5")


def test_columns_resize_and_fold(page, filled):
    def width(selector):
        return round(page.locator(selector).bounding_box()["width"])

    def pull(column, to):
        box = page.locator(f"[data-column={column}]").bounding_box()
        page.mouse.move(box["x"] + 4, 300)
        page.mouse.down()
        page.mouse.move(to, 300, steps=6)
        page.mouse.up()

    page.locator(".item").first.click()
    pull("side", 400)
    assert abs(width("aside") - 400) < 6
    pull("tabs", 400 + 230)
    assert abs(width(".rail") - 230) < 6
    page.wait_for_timeout(1200)  # een verversing verandert er niets aan
    assert abs(width("aside") - 400) < 6 and abs(filled.state()["layout"]["side"] - 400) < 6
    pull("tabs", 430)
    assert width(".rail") == 54 and not page.is_visible("#tabs span")
    page.click("#tabs [aria-label=Acties]")
    page.wait_for_selector("text=Actie toevoegen")
    page.click("#tabs-toggle")
    assert page.is_visible("#tabs span >> text=Acties")
    before = width("main")
    page.click("#side-toggle")
    assert not page.is_visible("aside") and width("main") == 1180 > before
    page.goto("about:blank")
    show(page)  # opnieuw openen: alles staat nog zo
    page.wait_for_selector("body.side-closed")
    page.keyboard.press("Control+b")
    page.wait_for_selector("aside")
    page.dblclick("[data-column=side]")
    page.wait_for_function("document.querySelector('aside').offsetWidth === 276")


def test_sort_and_drag_folders(page, filled):
    for name in ("Bakker", "10 Zagerij", "2 Aannemer"):
        filled.create_folder("", name)
    filled.create_folder("Bakker", "2025")
    filled.create_folder("Bakker", "2026")
    newest, *_, oldest = filled.state()["recordings"]
    filled.move([newest["id"]], "10 Zagerij")
    filled.move([oldest["id"]], "2 Aannemer")

    def wait_for(names):
        page.wait_for_function(
            "want => JSON.stringify([...document.querySelectorAll('#tree .folder .grow')].map(n => n.textContent)) === want",
            arg=json.dumps(["Alle opnames", "Nieuw", *names], separators=(",", ":")),
        )

    def choose(what, value):
        page.click("#sort")
        page.select_option(f"[data-option={what}]", value)
        page.click("#sorting >> text=Klaar")

    wait_for(["2 Aannemer", "10 Zagerij", "Bakker"])
    choose("sort_folders", "za")
    wait_for(["Bakker", "10 Zagerij", "2 Aannemer"])
    choose("sort_folders", "new")
    wait_for(["10 Zagerij", "2 Aannemer", "Bakker"])
    choose("sort_folders", "old")
    wait_for(["2 Aannemer", "10 Zagerij", "Bakker"])

    def folder(name):
        return page.locator(f".folder >> text=/^{name}$/")

    folder("Bakker").drag_to(folder("2 Aannemer"), target_position={"x": 20, "y": 1})
    wait_for(["Bakker", "2 Aannemer", "10 Zagerij"])
    assert filled.state()["sort_folders"] == "own"
    page.click("[aria-label='Bakker uitklappen']")
    wait_for(["Bakker", "2025", "2026", "2 Aannemer", "10 Zagerij"])
    folder("2026").drag_to(folder("2025"), target_position={"x": 10, "y": 1})
    wait_for(["Bakker", "2026", "2025", "2 Aannemer", "10 Zagerij"])
    filled.rename_folder("Bakker", "Zadelmaker")  # houdt zijn plek
    wait_for(["Zadelmaker", "2 Aannemer", "10 Zagerij"])
    page.hover(".folder >> text=Zadelmaker")
    page.click("[aria-label='Map Zadelmaker aanpassen']")
    page.click("dialog[open] >> text=Omlaag")
    wait_for(["2 Aannemer", "Zadelmaker", "10 Zagerij"])
    page.locator(".item").first.drag_to(folder("Zadelmaker"))  # opnames slepen blijft werken
    page.wait_for_function("document.querySelector('.item.on')")
    assert any(r["folder"] == "Zadelmaker" for r in filled.state()["recordings"])

    page.click(".folder >> text=Alle opnames")
    choose("sort_recordings", "old")
    page.wait_for_function("document.querySelector('.files button').textContent.includes('21 sep')")


def test_drag_folder_into_another(page, filled):
    for parent, name in (("", "Bakker"), ("", "Zagerij"), ("Bakker", "2026")):
        filled.create_folder(parent, name)
    [one] = filled.move([filled.state()["recordings"][0]["id"]], "Bakker/2026")
    page.click("[aria-label='Bakker uitklappen']")
    page.click("[aria-label='2026 uitklappen']")
    page.click("[data-key^='r:Bakker/2026/']")
    page.wait_for_selector(".line")
    page.wait_for_function("document.querySelector('#audio').duration > 10")
    page.evaluate("document.querySelector('#audio').currentTime = 5")

    def folder(name):
        return page.locator(f".folder >> text=/^{name}$/")

    folder("2026").drag_to(folder("Zagerij"))
    page.click("dialog[open] >> text=Annuleren")
    assert filled.library.path(one).exists()
    folder("2026").drag_to(folder("Zagerij"))
    page.wait_for_selector("text=“2026” gaat met alles erin naar “Zagerij”.")
    page.click("dialog[open] >> text=/^Verplaatsen$/")
    page.wait_for_function("document.querySelector('.item.on')?.dataset.key.startsWith('r:Zagerij/2026/')")
    assert page.evaluate("document.querySelector('#audio').currentTime") >= 5  # het geluid blijft staan
    assert page.is_visible(".line >> text=Goedemiddag")
    folder("Zagerij").drag_to(folder("Bakker"))  # midden op een map van hetzelfde niveau: ook erin
    page.click("dialog[open] >> text=/^Verplaatsen$/")
    page.wait_for_function("document.querySelector('.item.on')?.dataset.key.startsWith('r:Bakker/Zagerij/2026/')")
    folder("2026").drag_to(folder("Alle opnames"))
    page.click("dialog[open] >> text=/^Verplaatsen$/")
    page.wait_for_function("document.querySelector('.item.on')?.dataset.key.startsWith('r:2026/')")
    folder("Bakker").drag_to(folder("Nieuw"))
    assert not page.is_visible("dialog[open]")
    page.hover(".folder >> text=/^2026$/")
    page.click("[aria-label='Map 2026 aanpassen']")
    page.click("text=Verplaatsen naar…")
    page.select_option("dialog[open] select", "Bakker")
    page.click("dialog[open] >> text=Verder")
    page.click("dialog[open] >> text=/^Verplaatsen$/")
    page.wait_for_function("document.querySelector('.item.on')?.dataset.key.startsWith('r:Bakker/2026/')")


def test_clean_recorder_and_key_copy(page, filled, linked, tmp_path):  # noqa: F811
    device = linked[1]
    device.recording = None
    count = len(device.files)

    def look():
        page.click("#options")
        page.click("text=Bekijken en opruimen")
        page.wait_for_selector(f"dialog[open] >> text=Op de recorder: {len(device.files)} opname")

    look()
    page.wait_for_selector("dialog[open] >> text=Vrije ruimte: 62 GB van 62 GB")
    boxes = page.locator(".remote input:enabled")
    boxes.nth(0).check()
    boxes.nth(1).check()  # de eerste keer maar één tegelijk
    assert page.locator(".remote input:checked").count() == 1
    page.click("text=Wissen van de recorder…")
    page.click("dialog[open] >> text=Annuleren")
    assert len(device.files) == count
    look()
    boxes.nth(0).check()
    page.click("text=Wissen van de recorder…")
    page.click("text=Definitief wissen")
    page.wait_for_selector(f"dialog[open] >> text=1 opname gewist. Op de recorder: {count - 1}")
    assert len(device.files) == count - 1
    page.select_option("[aria-label=Aanvinken]", "0")
    assert page.locator(".remote input:checked").count() == page.locator(".remote input:enabled").count() > 1
    device.files = {k: v for k, v in device.files.items() if filled.settings.is_fetched(next(iter(filled.keys["signatures"])), k)}
    page.click("text=Wissen van de recorder…")
    page.click("text=Definitief wissen")
    page.wait_for_selector("dialog[open] >> text=De recorder is leeg")
    page.click("dialog[open] >> text=Oké")
    assert device.files == {} and len(filled.state()["recordings"]) == 4

    target = tmp_path / "sleutels.json"

    class Window:
        def create_file_dialog(self, *args, **kwargs):
            return [str(target)]

    filled.window = Window()
    page.click("#options")
    page.click("text=Sleutels bewaren")
    page.click("dialog[open] >> text=Verder")
    page.fill("[aria-label^='Nieuw wachtwoord']", "fietsbel 42")
    page.fill("[aria-label='Nog een keer']", "fietsbel 42")
    page.click("dialog[open] >> text=Verder")
    page.wait_for_selector("text=Schrijf het wachtwoord op")
    page.click("dialog[open] >> text=Oké")
    page.click("#settings >> text=Ontkoppelen")
    page.click("dialog[open] >> text=/^Ontkoppelen$/")
    page.wait_for_selector("#sync:disabled")
    page.click("#options")
    page.click("text=Koppelen met sleutelbestand")
    page.fill("[aria-label='Wachtwoord van het sleutelbestand']", "fout")
    page.click("dialog[open] >> text=/^Koppelen$/")
    page.wait_for_selector("text=Het wachtwoord van het sleutelbestand klopt niet")
    page.fill("[aria-label='Wachtwoord van het sleutelbestand']", "fietsbel 42")
    page.click("dialog[open] >> text=/^Koppelen$/")
    page.wait_for_selector("text=Recorder gekoppeld")
    page.click("dialog[open] >> text=Oké")
    page.wait_for_selector("#sync:enabled", state="attached")


def test_calls_privacy_and_space(page, filled, linked):  # noqa: F811
    device = linked[1]
    page.wait_for_selector("#battery >> text=93% · 62 GB vrij")
    assert not page.is_visible("#leak")
    a, b = sorted(device.files)[:2]
    device.scenes = {a: 2, b: 2}
    device.settings = {4: 0, 26: 1}
    page.click("#sync")
    page.wait_for_selector("#leak >> text=naar de cloud van Plaud")
    page.click("text=Versturen uitzetten")
    page.wait_for_selector("#leak", state="hidden")
    assert device.settings[26] == 0
    page.click("#options")
    page.wait_for_selector("#settings >> text=Zelf naar Plaud sturen: staat uit")
    page.click("#settings >> text=Sluiten")
    page.locator(".item").last.click()
    page.click("text=Telefoongesprek?")
    page.click("dialog[open] >> text=/^Herkennen$/")
    page.wait_for_function("document.querySelectorAll('.item use[href=\"#i-phone\"]').length === 2")
    page.click("#options")
    page.click("text=Herkennen uitzetten")
    page.wait_for_selector("text=Herkennen uitzetten", state="hidden")


def test_password_hides_everything(page, filled):
    page.locator(".item").first.click()
    page.wait_for_selector(".line >> text=Goedemiddag")
    page.click("#options")
    page.click("text=Wachtwoord instellen")
    for first, second, problem in [("kort", "kort", "minstens 10"), ("fietsbel 42", "anders 42", "niet hetzelfde")]:
        page.fill("[aria-label^='Nieuw wachtwoord']", first)
        page.fill("[aria-label='Nog een keer']", second)
        page.click("text=Verder")
        page.wait_for_selector(f"dialog[open] >> text={problem}")
    page.fill("[aria-label^='Nieuw wachtwoord']", "fietsbel 42")
    page.fill("[aria-label='Nog een keer']", "fietsbel 42")
    page.click("text=Verder")
    code = page.inner_text(".code")
    page.fill("[aria-label^='Laatste 4']", "0000")
    page.click("dialog[open] >> text=/^Versleutelen$/")
    page.wait_for_selector("text=Er is nog niets veranderd")
    assert not filled.library.vault.active
    page.fill("[aria-label^='Laatste 4']", code[-4:].lower())
    page.click("dialog[open] >> text=/^Versleutelen$/")
    page.wait_for_selector("#job-extra >> text=Alles is versleuteld")
    page.wait_for_selector("#settings >> text=Alleen Naslag kan ze openen")
    page.click("#settings >> text=Sluiten")

    page.click("#lock-now")
    page.wait_for_selector("text=Naslag is vergrendeld")
    html = page.content().split("<script>")[0]
    assert "Goedemiddag" not in html and "2026-09" not in html
    page.fill("#password", "fout wachtwoord")
    page.keyboard.press("Enter")
    page.wait_for_selector("text=Het wachtwoord klopt niet.")
    page.click("text=Wachtwoord vergeten?")
    page.fill("[aria-label=Herstelcode]", code)
    page.fill("[aria-label^='Nieuw wachtwoord']", "nieuwe bel 43")
    page.fill("[aria-label='Nog een keer']", "nieuwe bel 43")
    page.click("text=Verder")
    page.locator(".item").first.click()
    page.wait_for_selector(".line >> text=Goedemiddag")
    page.click("#options")
    page.click("text=Alles opnieuw versleutelen")
    page.click("dialog[open] >> text=Verder")
    page.fill("[aria-label='Huidig wachtwoord']", "nieuwe bel 43")
    page.fill("[aria-label^='Nieuw wachtwoord']", "derde bel 44")
    page.fill("[aria-label='Nog een keer']", "derde bel 44")
    page.click("dialog[open] >> text=Verder")
    page.fill("[aria-label^='Laatste 4']", page.inner_text(".code")[-4:])
    page.click("dialog[open] >> text=/^Versleutelen$/")
    page.wait_for_selector("#job-extra >> text=Alles is opnieuw versleuteld")
    page.click("#settings >> text=Sluiten")
    page.evaluate("active = Date.now() - 16 * 60000")  # een kwartier niets gedaan
    page.wait_for_selector("text=Naslag is vergrendeld")
    page.fill("#password", "derde bel 44")
    page.keyboard.press("Enter")
    page.wait_for_selector(".item >> nth=3")


def test_welcome_and_unbound_recorder(page, linked):  # noqa: F811
    app, device = linked
    keys, app.keys = app.keys, None
    show(page)
    page.wait_for_selector("text=Koppel je Note Pro")
    assert page.is_disabled("#sync")
    app.keys, device.public_pem = keys, None
    page.click("#sync:enabled")
    page.wait_for_selector("dialog >> text=Recorder nu koppelen?")
    assert device.public_pem is None
    page.click("dialog[open] button.primary")
    page.wait_for_selector(".item >> nth=3")
    assert device.public_pem == keys["public_key"]
