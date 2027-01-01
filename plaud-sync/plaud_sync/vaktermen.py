"""Eerste aanzet voor de woordenlijst: termen van een accountantskantoor.

Ze komen één keer in de woordenlijst van de gebruiker, die ze daar kan aanpassen of weghalen.
De volgorde telt: het spraakmodel kan maar een beperkt aantal woorden vooraf meekrijgen.
"""

TERMS = """
Visionplanner, Exact Online, Twinfield, AFAS, SnelStart, Moneybird, Basecone, Nmbrs, CaseWare, resultatenrekening,
prognose, jaarrekening, samenstellingsverklaring, managementletter, btw-aangifte, suppletie, Wwft, UBO, EBITDA, dga,
rekening-courant, gebruikelijk loon, fiscale eenheid, investeringsaftrek, liquiditeitsprognose, werkkostenregeling,
vennootschapsbelasting, kolommenbalans, brutomarge, overlopende posten, dividendbelasting, loonheffing, grootboek,
debiteuren, crediteuren, deponeren, KvK, inkomstenbelasting, Belastingdienst, holding, balans, afschrijving,
voorziening, werkkapitaal, eigen vermogen
"""

# Zo schrijft spraakherkenning het vaak verkeerd of los.
FIXES = {
    "vision planner": "Visionplanner",
    "visie planner": "Visionplanner",
    "visplanner": "Visionplanner",
    "resultaten rekening": "resultatenrekening",
    "jaar rekening": "jaarrekening",
    "samenstellings verklaring": "samenstellingsverklaring",
    "btw aangifte": "btw-aangifte",
    "vennootschaps belasting": "vennootschapsbelasting",
    "inkomsten belasting": "inkomstenbelasting",
    "rekening courant": "rekening-courant",
    "investerings aftrek": "investeringsaftrek",
    "liquiditeits prognose": "liquiditeitsprognose",
    "kolommen balans": "kolommenbalans",
    "bruto marge": "brutomarge",
    "groot boek": "grootboek",
    "twin field": "Twinfield",
    "snel start": "SnelStart",
    "money bird": "Moneybird",
    "base cone": "Basecone",
    "case ware": "CaseWare",
}


def starter() -> dict[str, str]:
    terms = [" ".join(term.split()) for term in TERMS.split(",")]
    return {**{term: term for term in terms}, **FIXES}


def hints(words: dict[str, str]) -> list[str]:
    """Woorden voor het spraakmodel: wat de gebruiker zelf toevoegde eerst, want er past maar een deel in."""
    known = starter()
    mine = [right for wrong, right in words.items() if known.get(wrong) != right]
    return list(dict.fromkeys([*mine, *words.values()]))
