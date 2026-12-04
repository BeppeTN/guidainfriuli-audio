#!/usr/bin/env python3
"""
Prepara i racconti della raccolta «Guida in Friuli», un po' ogni giorno.

Il lavoro è diviso in due passaggi separati, così la voce si può cambiare senza rifare i testi:
  1. il TESTO: si legge la voce di Wikipedia e la si fa riscrivere a Gemini come racconto;
     il testo resta nella cartella testi/;
  2. la VOCE: il testo viene letto da un servizio vocale e l'audio, compresso, va in audio/.
Per passare a un altro servizio vocale basta aggiungere una funzione in SERVIZI_VOCE e
indicarla nella variabile SERVIZIO_VOCE: i testi restano gli stessi.

Le puntate: 1 il racconto, 2 l'approfondimento, 3 la terza puntata.
Lo script si ferma da solo quando la quota gratuita del giorno è finita.
La chiave di Gemini si legge dalla variabile GEMINI_API_KEY e non viene mai scritta su file.
"""
import base64
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IDENTITA = "GuidaInFriuli/0.1 (https://www.giuseppetonello.com)"
VOCE = os.environ.get("VOCE", "Sulafat")
SERVIZIO_VOCE = os.environ.get("SERVIZIO_VOCE", "gemini")
MASSIMO_PER_VOLTA = int(os.environ.get("MASSIMO", "40"))
MINUTI_MASSIMI = int(os.environ.get("MINUTI", "40"))
# Tetto di spesa, per quando la chiave è a pagamento: 0 vuol dire "nessun conto" (chiave gratuita).
# Il programma tiene il conto di quanto ha speso in tutto (coda/spesa.json) e si ferma prima del tetto.
# Il prezzo è in dollari per milione di gettoni audio (25 gettoni al secondo): tenuto alto apposta,
# così il conto del programma è sempre un po' più pessimista di quello vero.
TETTO_DOLLARI = float(os.environ.get("TETTO_DOLLARI", "0") or 0)
PREZZO_VOCE = float(os.environ.get("PREZZO_VOCE", "20") or 20)
# Zona da fare per prima: centri scritti come "latitudine,longitudine" separati da punto e virgola,
# e il raggio in chilometri attorno a ciascuno. Lì si fanno tutte e tre le puntate prima di passare al resto.
PRIMA_QUI = [tuple(float(n) for n in c.split(",")) for c in os.environ.get("PRIMA_QUI", "").split(";") if c.strip()]
RAGGIO_KM = float(os.environ.get("RAGGIO_KM", "10") or 10)
# Quali puntate dei luoghi di storia registrare: "1,2,3" per tutte, "1,2" per fermarsi alle seconde.
PUNTATE = [int(n) for n in os.environ.get("PUNTATE", "1,2,3").split(",") if n.strip()]
# Con "1" si lavora solo nella zona scelta: il resto della regione aspetta.
SOLO_ZONA = os.environ.get("SOLO_ZONA", "") == "1"
# Un percorso a cui dare la precedenza dentro la zona (punti "latitudine,longitudine" separati
# da punto e virgola): i luoghi entro pochi chilometri da questi punti si registrano per primi.
PERCORSO = [tuple(float(n) for n in c.split(",")) for c in os.environ.get("PERCORSO", "").split(";") if c.strip()]
COSTO_TESTO = 0.003  # stima larga, in dollari, del testo di un racconto

GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/"
MODELLI_TESTO = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"]
# (nome, formato nuovo della richiesta)
MODELLI_VOCE = [("gemini-3.8-flash-lite-tts", True), ("gemini-3.1-flash-tts-preview", False)]
# Il modello di riserva legge peggio: con "1" si usa solo il principale (100 letture al giorno).
if os.environ.get("SOLO_VOCE_PRINCIPALE", "") == "1":
    MODELLI_VOCE = MODELLI_VOCE[:1]
STILE_VOCE = ("Warm, natural Italian storyteller for a travel audio guide. "
              "Calm, unhurried pace. Clear pronunciation of Italian place names.")
SECONDI_TRA_VOCI = int(os.environ.get("SECONDI_TRA_VOCI", "21"))  # la quota gratuita concede circa tre letture al minuto

# Le parole che le voci leggono male, con la grafia che le fa pronunciare bene.
PRONUNCE = [("Marina Julia", "Marina Iulia"),
            # Senza l'accento la voce a volte salta la "i" e dice "Aquilea".
            ("Aquileia", "Aquilèia")]

ISTRUZIONI = {}
ISTRUZIONI[1] = """Sei la voce narrante di un'audioguida per chi viaggia in auto in Friuli Venezia Giulia: un compagno di viaggio colto e simpatico, che fa passare il tempo raccontando.
Ricevi il nome di un luogo e il testo della sua voce su Wikipedia.
Scrivi un racconto da ascoltare, in italiano.

Che cosa raccontare:
- Scegli dal testo le cose più interessanti da sentire: storie, curiosità, personaggi, episodi, origini dei nomi, particolari insoliti.
- Lascia perdere ciò che a voce annoia: dati amministrativi, codici, coordinate, classificazioni, elenchi.
- Usa soltanto fatti presenti nel testo ricevuto. Non aggiungere date, nomi, numeri, leggende o giudizi che lì non compaiono, nemmeno se li conosci.

Lunghezza:
- Tra 150 e 230 parole quando il testo offre abbastanza materiale interessante.
- Se il testo è povero, scrivi un racconto più corto: mai allungare con frasi vuote o generiche.

Come scrivere:
- Non dire quale lingua, dialetto o variante del friulano si parla nel luogo: sono classificazioni discusse e a voce non interessano.
- Chi ascolta sente molti racconti di fila: evita le frasi fatte, che si ripeterebbero. Mai "testimone silenzioso", "custode silenzioso", "scrigno", "cuore pulsante", "piccolo gioiello", "perla", "si respira", "racconta una storia", "un tuffo nel passato", "fuori dal tempo", "non è solo... è...". Al posto di un'immagine generica metti un fatto concreto preso dal testo.
- Chi ascolta è in auto nei dintorni, anche a qualche chilometro: non è detto che il luogo lo stia attraversando o lo abbia davanti. Parla del luogo in terza persona. Non scrivere mai frasi come "state attraversando", "state per entrare", "siete arrivati", "vi trovate", "benvenuti", "davanti a voi", "qui".
- Per l'orecchio: frasi brevi e scorrevoli, tono caldo e naturale, un filo di racconto dall'inizio alla fine.
- Comincia nominando il luogo, con un'apertura che incuriosisca.
- Niente elenchi, parentesi, sigle, simboli o formattazione. Scrivi i numeri come si pronunciano con naturalezza.
- Non salutare, non fare domande all'ascoltatore, non citare Wikipedia e non dire che stai leggendo un testo.

Rispondi soltanto con il racconto."""
ISTRUZIONI[2] = """Sei la voce narrante di un'audioguida per chi viaggia in auto in Friuli Venezia Giulia.
L'ascoltatore ha già sentito un primo racconto su un luogo e vuole saperne di più.
Ricevi il nome del luogo, il primo racconto e il testo della fonte.
Scrivi la seconda puntata: un approfondimento da ascoltare, in italiano.

Che cosa raccontare:
- Cose che il primo racconto non ha detto: altri episodi, personaggi, periodi storici, dettagli degli edifici o del paesaggio.
- Non ripetere ciò che è già stato raccontato e non presentare di nuovo il luogo da capo.
- Usa soltanto fatti presenti nel testo della fonte. Non aggiungere date, nomi, numeri, leggende o giudizi che lì non compaiono, nemmeno se li conosci.
- Se il testo della fonte non offre altro di interessante oltre a quanto già raccontato, rispondi soltanto con la parola NIENTE.

Lunghezza:
- Tra 180 e 280 parole quando il materiale lo permette.
- Se il materiale è poco, scrivi un testo più corto: mai allungare con frasi vuote o generiche.

Come scrivere:
- Non dire quale lingua, dialetto o variante del friulano si parla nel luogo: sono classificazioni discusse e a voce non interessano.
- Chi ascolta sente molti racconti di fila: evita le frasi fatte, che si ripeterebbero. Mai "testimone silenzioso", "custode silenzioso", "scrigno", "cuore pulsante", "piccolo gioiello", "perla", "si respira", "racconta una storia", "un tuffo nel passato", "fuori dal tempo", "non è solo... è...". Al posto di un'immagine generica metti un fatto concreto preso dal testo.
- Chi ascolta è in auto nei dintorni, anche a qualche chilometro: non è detto che il luogo lo stia attraversando o lo abbia davanti. Parla del luogo in terza persona. Non scrivere mai frasi come "state attraversando", "state per entrare", "siete arrivati", "vi trovate", "benvenuti", "davanti a voi", "qui".
- Per l'orecchio: frasi brevi e scorrevoli, tono caldo e naturale, un filo di racconto dall'inizio alla fine.
- Comincia con un aggancio di poche parole che faccia capire che il racconto continua, poi entra subito nel vivo.
- Niente elenchi, parentesi, sigle, simboli o formattazione. Scrivi i numeri come si pronunciano con naturalezza.
- Non salutare, non fare domande all'ascoltatore, non citare la fonte e non dire che stai leggendo un testo.

Rispondi soltanto con l'approfondimento, oppure con la parola NIENTE."""
ISTRUZIONI[3] = """Sei la voce narrante di un'audioguida per chi viaggia in auto in Friuli Venezia Giulia.
L'ascoltatore passa spesso da un luogo e ne ha già ascoltato due racconti: una presentazione e un approfondimento.
Ricevi il nome del luogo, i racconti già ascoltati e il testo della fonte.
Scrivi la terza puntata, in italiano: scegli UN solo filo che i primi due racconti non hanno toccato o hanno appena sfiorato, e seguilo fino in fondo.

Che cosa può essere quel filo:
- un personaggio, un episodio o un periodo storico preciso;
- il paesaggio, la geografia, le acque, la natura del posto;
- un edificio o un'opera d'arte guardati nel dettaglio;
- tradizioni, economia, lingua, vita quotidiana, curiosità.

Regole:
- Non ripetere ciò che è già stato raccontato e non presentare di nuovo il luogo da capo.
- Usa soltanto fatti presenti nel testo della fonte. Non aggiungere date, nomi, numeri, leggende o giudizi che lì non compaiono, nemmeno se li conosci.
- Se il testo della fonte non offre un terzo argomento con abbastanza sostanza, rispondi soltanto con la parola NIENTE.

Lunghezza:
- Tra 150 e 260 parole quando il materiale lo permette; più corto se il materiale è poco. Mai allungare con frasi vuote o generiche.

Come scrivere:
- Non dire quale lingua, dialetto o variante del friulano si parla nel luogo: sono classificazioni discusse e a voce non interessano.
- Chi ascolta sente molti racconti di fila: evita le frasi fatte, che si ripeterebbero. Mai "testimone silenzioso", "custode silenzioso", "scrigno", "cuore pulsante", "piccolo gioiello", "perla", "si respira", "racconta una storia", "un tuffo nel passato", "fuori dal tempo", "non è solo... è...". Al posto di un'immagine generica metti un fatto concreto preso dal testo.
- Chi ascolta è in auto nei dintorni, anche a qualche chilometro: non è detto che il luogo lo stia attraversando o lo abbia davanti. Parla del luogo in terza persona. Non scrivere mai frasi come "state attraversando", "state per entrare", "siete arrivati", "vi trovate", "benvenuti", "davanti a voi", "qui".
- Per l'orecchio: frasi brevi e scorrevoli, tono caldo e naturale.
- Comincia con poche parole che facciano capire che è un racconto nuovo su un luogo già noto, poi entra subito nel vivo.
- Niente elenchi, parentesi, sigle, simboli o formattazione. Scrivi i numeri come si pronunciano con naturalezza.
- Non salutare, non fare domande all'ascoltatore, non citare la fonte e non dire che stai leggendo un testo.

Rispondi soltanto con il racconto, oppure con la parola NIENTE."""

# Sotto queste lunghezze la voce di Wikipedia non basta per quella puntata.
ISTRUZIONI_ESCURSIONE = """Sei la voce di un'audioguida per chi viaggia in auto in Friuli Venezia Giulia: un compagno di viaggio che suggerisce dove fermarsi a camminare.
Ricevi il nome di una passeggiata o di un sentiero e un testo con ciò che se ne sa.
Scrivi un suggerimento da ascoltare, in italiano, che faccia venire voglia di scendere dall'auto e percorrerlo.

Che cosa dire:
- Descrivi la passeggiata: da dove si parte, quanto è lunga o quanto tempo richiede, com'è il terreno e che cosa si vede camminando (acqua, boschi, campagna, panorami, animali).
- Aggiungi, se il testo la riporta, una curiosità sul luogo.
- Si parla di camminare all'aperto: non proporre visite a chiese, musei o monumenti.
- Usa soltanto ciò che è scritto nel testo ricevuto. Non aggiungere luoghi, orari, distanze, difficoltà o giudizi che lì non compaiono, nemmeno se li conosci.

Lunghezza:
- Tra 90 e 160 parole quando il testo offre abbastanza materiale.
- Se il testo è povero, scrivi un suggerimento più corto: mai allungare con frasi vuote o generiche.

Come scrivere:
- Non dire quale lingua, dialetto o variante del friulano si parla nel luogo: sono classificazioni discusse e a voce non interessano.
- Chi ascolta sente molti racconti di fila: evita le frasi fatte, che si ripeterebbero. Mai "testimone silenzioso", "custode silenzioso", "scrigno", "cuore pulsante", "piccolo gioiello", "perla", "si respira", "racconta una storia", "un tuffo nel passato", "fuori dal tempo", "non è solo... è...". Al posto di un'immagine generica metti un fatto concreto preso dal testo.
- Chi ascolta è in auto nei dintorni, anche a qualche chilometro: non è detto che il luogo lo stia attraversando o lo abbia davanti. Parla del luogo in terza persona. Non scrivere mai frasi come "state attraversando", "state per entrare", "siete arrivati", "vi trovate", "benvenuti", "davanti a voi", "qui".
- Per l'orecchio: frasi brevi, tono caldo e invitante, come un amico del posto che dà un consiglio.
- Comincia nominando la passeggiata.
- Niente elenchi, parentesi, sigle, simboli o formattazione. Scrivi i numeri come si pronunciano con naturalezza.
- Non salutare, non fare domande all'ascoltatore, non citare la fonte e non dire che stai leggendo un testo.

Rispondi soltanto con il suggerimento."""

# Le frasi di annuncio che l'app dice prima di un racconto: le stesse, con gli stessi codici,
# scritte nell'app (file Regole.kt, funzione annuncioRegistrabile). Se cambiano lì, vanno cambiate qui.
_QUANTO = ["a pochi passi", "a poche centinaia di metri", "a circa mezzo chilometro", "a circa un chilometro",
           "a un chilometro e mezzo", "a circa due chilometri", "a qualche chilometro"]
ANNUNCI = []
for _i, _q in enumerate(_QUANTO):
    ANNUNCI.append(("fermo_%d" % _i, _q[0].upper() + _q[1:] + " da qui."))
    ANNUNCI.append(("davanti_%d" % _i, "Davanti a te, %s." % _q))
    ANNUNCI.append(("destra_%d" % _i, "Sulla destra, %s." % _q))
    ANNUNCI.append(("sinistra_%d" % _i, "Sulla sinistra, %s." % _q))
    ANNUNCI.append(("dietro_%d" % _i, "Alle tue spalle, %s." % _q))

MINIMO_FONTE = {1: 250, 2: 1500, 3: 5000}
MASSIMO_FONTE = {1: 9000, 2: 12000, 3: 12000}
MASSIMO_RACCONTO = {1: 1900, 2: 2400, 3: 2400}


class QuotaFinita(Exception):
    """La quota gratuita del giorno è finita: ci si ferma e si riprende domani."""


# ---------------------------------------------------------------- piccoli attrezzi

def percorso(*parti):
    return os.path.join(RADICE, *parti)


def leggi_json(nome, predefinito):
    try:
        with open(percorso(nome), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return predefinito


def scrivi_json(nome, dati):
    provvisorio = percorso(nome + ".parte")
    with open(provvisorio, "w", encoding="utf-8") as f:
        json.dump(dati, f, ensure_ascii=False, indent=1)
    os.replace(provvisorio, percorso(nome))


def chiedi(indirizzo, corpo=None, intestazioni=None, attesa=90):
    richiesta = urllib.request.Request(indirizzo, data=corpo, headers=intestazioni or {})
    richiesta.add_header("User-Agent", IDENTITA)
    with urllib.request.urlopen(richiesta, timeout=attesa) as risposta:
        return risposta.read()


def pulisci(testo):
    testo = re.sub(r"[*_#`]", "", testo)
    testo = re.sub(r"\s+", " ", testo)
    testo = re.sub(r"\(\s*[;,]?\s*\)", "", testo)
    testo = re.sub(r"\s+([,.;:])", r"\1", testo)
    return testo.strip()


def accorcia(testo, massimo):
    """Tiene le prime frasi, fermandosi a una frase intera entro la lunghezza massima."""
    if len(testo) <= massimo:
        return testo
    taglio = testo.rfind(". ", 0, massimo)
    return testo[:taglio + 1] if taglio > massimo // 2 else testo[:massimo]


def solo_contenuto(voce):
    """Toglie le sezioni finali (note, bibliografia...) che non hanno niente da raccontare."""
    fine = re.search(r"\n==+\s*(Note|Bibliografia|Voci correlate|Altri progetti|Collegamenti esterni)\s*==+",
                     voce, re.IGNORECASE)
    return (voce[:fine.start()] if fine else voce).strip()


# ---------------------------------------------------------------- Wikipedia

def wikipedia(parametri):
    indirizzo = "https://it.wikipedia.org/w/api.php?format=json&formatversion=2&" + parametri
    return json.loads(chiedi(indirizzo, attesa=30))


def luoghi_aggiunti():
    """I luoghi scelti a mano (coda/aggiunti.json): posti che Wikipedia non ha, con il loro testo."""
    return leggi_json("coda/aggiunti.json", {}).get("luoghi", [])


def testo_della_voce(id_pagina):
    for aggiunto in luoghi_aggiunti():
        if aggiunto["chiave"] == id_pagina:
            return aggiunto["testo"]
    risposta = wikipedia("action=query&prop=extracts&explaintext=1&pageids=%d" % id_pagina)
    pagine = risposta.get("query", {}).get("pages", [])
    return (pagine[0].get("extract", "") if pagine else "").strip()


# Il contorno, molto approssimato, del Friuli Venezia Giulia: (latitudine, longitudine).
CONTORNO = [
    (45.59, 13.72), (45.58, 13.80), (45.64, 13.92), (45.74, 13.83), (45.80, 13.60), (45.90, 13.64),
    (45.99, 13.64), (46.02, 13.48), (46.12, 13.66), (46.25, 13.60), (46.30, 13.42), (46.37, 13.45),
    (46.44, 13.70), (46.52, 13.72), (46.56, 13.70), (46.60, 13.40), (46.65, 13.00), (46.69, 12.73),
    (46.60, 12.60), (46.47, 12.50), (46.40, 12.38), (46.25, 12.30), (46.10, 12.35), (45.95, 12.38),
    (45.87, 12.47), (45.82, 12.62), (45.82, 12.85), (45.79, 12.96), (45.70, 13.02), (45.62, 13.09), (45.66, 13.40), (45.70, 13.55),
    (45.60, 13.70),
]


def in_regione(lat, lon):
    dentro = False
    n = len(CONTORNO)
    for i in range(n):
        la1, lo1 = CONTORNO[i]
        la2, lo2 = CONTORNO[(i + 1) % n]
        if (la1 > lat) != (la2 > lat) and lon < (lo2 - lo1) * (lat - la1) / (la2 - la1) + lo1:
            dentro = not dentro
    return dentro


# Le voci che non sono luoghi da raccontare.
DA_SALTARE = re.compile(
    r"^(Stazione |Strada |Autostrada |Aeroporto |Unione Territoriale|Provincia |Diocesi |Arcidiocesi |"
    r"Ferrovia |Linea |Circoscrizione |Collegio |Distretto |Comunità montana|Ente |Azienda |Università |"
    r"Istituto |Liceo |Ospedale |Stadio |Palazzetto |Associazione |Unione Sportiva|Società )", re.IGNORECASE)


def costruisci_coda():
    """Cerca su Wikipedia tutte le voci con coordinate dentro la regione e le ordina per letture."""
    luoghi = {}
    lat = 45.58
    while lat <= 46.72:
        lon = 12.30
        while lon <= 13.95:
            if in_regione(lat, lon) or in_regione(lat + 0.05, lon + 0.07) or in_regione(lat - 0.05, lon - 0.07):
                try:
                    risposta = wikipedia("action=query&list=geosearch&gsradius=10000&gslimit=500"
                                         "&gscoord=%.4f%%7C%.4f" % (lat, lon))
                    for voce in risposta.get("query", {}).get("geosearch", []):
                        if in_regione(voce["lat"], voce["lon"]) and not DA_SALTARE.match(voce["title"]):
                            luoghi[voce["pageid"]] = {
                                "chiave": voce["pageid"], "titolo": voce["title"],
                                "latitudine": round(voce["lat"], 6), "longitudine": round(voce["lon"], 6),
                                "visite": 0,
                            }
                except (urllib.error.URLError, ValueError, KeyError) as errore:
                    print("  ricerca non riuscita a %.2f, %.2f: %s" % (lat, lon, errore))
                time.sleep(0.3)
            lon += 0.15
        lat += 0.105
    print("luoghi trovati nella regione:", len(luoghi))

    # Quante volte ogni voce è stata letta nell'ultimo mese: serve a decidere l'ordine.
    chiavi = list(luoghi)
    for inizio in range(0, len(chiavi), 50):
        gruppo = "%7C".join(str(c) for c in chiavi[inizio:inizio + 50])
        seguito = ""
        for _ in range(12):
            try:
                risposta = wikipedia("action=query&prop=pageviews&pvipdays=30&pageids=" + gruppo + seguito)
            except (urllib.error.URLError, ValueError) as errore:
                print("  letture non disponibili:", errore)
                break
            for pagina in risposta.get("query", {}).get("pages", []):
                visite = pagina.get("pageviews")
                if visite and pagina.get("pageid") in luoghi:
                    luoghi[pagina["pageid"]]["visite"] = sum(v or 0 for v in visite.values())
            continua = risposta.get("continue")
            if not continua:
                break
            seguito = "".join("&%s=%s" % (k, urllib.parse.quote(str(v))) for k, v in continua.items())
            time.sleep(0.2)
    coda = sorted(luoghi.values(), key=lambda l: -l["visite"])
    scrivi_json("coda/luoghi.json", {"aggiornata": time.strftime("%Y-%m-%d"), "luoghi": coda})
    return coda


# ---------------------------------------------------------------- Gemini

def gemini(modello, corpo):
    chiave = os.environ.get("GEMINI_API_KEY", "")
    if not chiave:
        raise SystemExit("Manca la chiave: va messa nel segreto GEMINI_API_KEY del deposito.")
    try:
        risposta = chiedi(GEMINI + modello + ":generateContent", json.dumps(corpo).encode("utf-8"),
                          {"Content-Type": "application/json; charset=utf-8", "x-goog-api-key": chiave})
        return json.loads(risposta)
    except urllib.error.HTTPError as errore:
        dettaglio = " ".join(errore.read().decode("utf-8", "replace").split())[:900]
        if errore.code == 402:
            raise QuotaFinita("il credito prepagato è finito")
        if errore.code in (400, 401, 403):
            raise SystemExit("Gemini rifiuta la chiave o la richiesta (errore %d): %s" % (errore.code, dettaglio))
        raise RuntimeError("errore %d: %s" % (errore.code, dettaglio))


def parti(risposta):
    try:
        return risposta["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        return []


def scrivi_testo(istruzioni, richiesta):
    corpo = {
        "systemInstruction": {"parts": [{"text": istruzioni}]},
        "contents": [{"role": "user", "parts": [{"text": richiesta}]}],
        "generationConfig": {"temperature": 0.5},
    }
    ultimo = None
    solo_quota = True
    for giro in (1, 2):
        for modello in MODELLI_TESTO:
            try:
                testo = "".join(p.get("text", "") for p in parti(gemini(modello, corpo)) if not p.get("thought"))
                if testo.strip():
                    return testo.strip()
                ultimo = RuntimeError("risposta vuota")
                solo_quota = False
            except (RuntimeError, urllib.error.URLError, TimeoutError) as errore:
                ultimo = errore
                if "errore 429" not in str(errore):
                    solo_quota = False
        time.sleep(4)
    if solo_quota:
        raise QuotaFinita("testi: " + str(ultimo))
    raise RuntimeError(str(ultimo))


def voce_gemini(testo):
    """Fa leggere il testo a Gemini. Se tutti i modelli rispondono "quota finita", può essere solo
    il limite al minuto: aspetta un po' e riprova una volta prima di arrendersi."""
    try:
        return una_voce_gemini(testo)
    except QuotaFinita:
        time.sleep(70)
        return una_voce_gemini(testo)


# Quale modello vocale ha letto l'ultimo testo: finisce nell'indice, per poterli confrontare.
ULTIMO_MODELLO = [""]


def una_voce_gemini(testo):
    """Fa leggere il testo a Gemini e restituisce l'audio non compresso (formato WAV)."""
    ultimo = None
    solo_quota = True
    for modello, nuovo in MODELLI_VOCE:
        if nuovo:
            parte = {"text": testo, "speech_metadata": {"style": STILE_VOCE}}
            scelta = {"voice": VOCE}
        else:
            parte = {"text": "Leggi in italiano, con il tono caldo e tranquillo di un narratore: " + testo}
            scelta = {"prebuiltVoiceConfig": {"voiceName": VOCE}}
        corpo = {
            "contents": [{"role": "user", "parts": [parte]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": scelta}},
        }
        try:
            for p in parti(gemini(modello, corpo)):
                dati = (p.get("inlineData") or {}).get("data")
                if dati:
                    audio = base64.b64decode(dati)
                    ULTIMO_MODELLO[0] = modello
                    if audio[:4] == b"RIFF":
                        return audio
                    intestazione = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(audio), b"WAVE", b"fmt ",
                                               16, 1, 1, 24000, 48000, 2, 16, b"data", len(audio))
                    return intestazione + audio
            ultimo = RuntimeError("nessun audio nella risposta")
            solo_quota = False
        except (RuntimeError, urllib.error.URLError, TimeoutError) as errore:
            ultimo = errore
            if "errore 429" not in str(errore):
                solo_quota = False
    if solo_quota:
        raise QuotaFinita("voce: " + str(ultimo))
    raise RuntimeError(str(ultimo))


def voce_di_prova(testo):
    """Solo per provare lo script senza rete: un secondo di silenzio ogni cento caratteri."""
    campioni = b"\x00\x00" * (240 * max(100, len(testo)))
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(campioni), b"WAVE", b"fmt ",
                       16, 1, 1, 24000, 48000, 2, 16, b"data", len(campioni)) + campioni


# Per usare un altro servizio vocale: una funzione che riceve il testo e restituisce un WAV.
SERVIZI_VOCE = {"gemini": voce_gemini, "prova": voce_di_prova}


# ---------------------------------------------------------------- il lavoro

def file_testo(chiave, puntata):
    return "testi/%d_%d.txt" % (chiave, puntata)


def leggi_testo(chiave, puntata):
    try:
        with open(percorso(file_testo(chiave, puntata)), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def prepara_testo(luogo, puntata, senza):
    """Scrive (se manca) il testo di una puntata. Restituisce il testo, o None se non c'è materiale."""
    chiave = luogo["chiave"]
    gia = leggi_testo(chiave, puntata)
    if gia:
        return gia
    fonte = solo_contenuto(testo_della_voce(chiave))
    if len(fonte) < MINIMO_FONTE[puntata]:
        senza["%d_%d" % (chiave, puntata)] = "voce troppo breve"
        return None
    fonte = fonte[:MASSIMO_FONTE[puntata]]
    if puntata == 1:
        richiesta = "Luogo: %s\n\nTesto di Wikipedia:\n%s" % (luogo["titolo"], fonte)
    else:
        precedenti = "\n\n".join(t for t in (leggi_testo(chiave, p) for p in range(1, puntata)) if t)
        richiesta = "Luogo: %s\n\nRacconti già ascoltati:\n%s\n\nTesto di Wikipedia:\n%s" % (
            luogo["titolo"], precedenti, fonte)
    # Le correzioni di chi conosce il posto (coda/note.json) valgono più della fonte.
    nota = leggi_json("coda/note.json", {}).get(str(chiave))
    if nota:
        richiesta += "\n\nCorrezione di chi conosce il posto (ha la precedenza sul testo di Wikipedia):\n" + nota
    testo = accorcia(pulisci(scrivi_testo(ISTRUZIONI[puntata], richiesta)), MASSIMO_RACCONTO[puntata])
    if len(testo) < 80 or testo.upper().startswith("NIENTE"):
        senza["%d_%d" % (chiave, puntata)] = "niente da aggiungere"
        return None
    with open(percorso(file_testo(chiave, puntata)), "w", encoding="utf-8") as f:
        f.write(testo + "\n")
    return testo


def registra(chiave, puntata, testo, nome=None, cartella="audio"):
    """Fa leggere il testo, comprime l'audio e restituisce (nome del file, durata in secondi)."""
    for scritta, detta in PRONUNCE:
        testo = testo.replace(scritta, detta)
    audio = SERVIZI_VOCE[SERVIZIO_VOCE](testo)
    nome = nome or "%d_%d.ogg" % (chiave, puntata)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as provvisorio:
        provvisorio.write(audio)
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", provvisorio.name, "-c:a", "libopus",
                        "-b:a", "28k", "-application", "voip", percorso(cartella, nome)], check=True)
    finally:
        os.unlink(provvisorio.name)
    secondi = max(1, (len(audio) - 44) // 48000)
    return nome, secondi


def nella_zona(luogo, raggio=None):
    for lat, lon in PRIMA_QUI:
        dy = (luogo["latitudine"] - lat) * 111.2
        dx = (luogo["longitudine"] - lon) * 111.2 * math.cos(math.radians(lat))
        if math.hypot(dx, dy) <= (raggio or RAGGIO_KM):
            return True
    return False


def costo(secondi):
    return secondi * 25 / 1_000_000 * PREZZO_VOCE + COSTO_TESTO


def distanza_km(a_lat, a_lon, b_lat, b_lon):
    return math.hypot((a_lat - b_lat) * 111.2, (a_lon - b_lon) * 111.2 * math.cos(math.radians(a_lat)))


def lavori(coda, indice, senza):
    """L'elenco ordinato delle cose da registrare. Ogni voce è un dizionario con:
    nome (per il registro), testo (una funzione che lo prepara, o None se non c'è materiale),
    file e cartella dell'audio, fatto (una funzione che annota il risultato nell'indice)."""
    presenti = {(r["chiave"], r["puntata"]) for r in indice["racconti"]}

    zona = [l for l in coda if nella_zona(l)]
    if PERCORSO:
        def lontano(l):
            return min(distanza_km(a, b, l["latitudine"], l["longitudine"]) for a, b in PERCORSO) > 4
        zona.sort(key=lontano)  # ordinamento stabile: resta l'ordine di notorietà dentro i due gruppi
    resto = [] if SOLO_ZONA else [l for l in coda if not nella_zona(l)]
    if zona:
        print("Zona da fare per prima: %d luoghi." % len(zona))

    def frasi():
        # 1. Le frasi di annuncio ("Sulla destra, a circa un chilometro"): poche, brevi, usate sempre.
        annunci = indice.setdefault("annunci", {"cartella": "annunci/", "voce": VOCE, "file": {}})
        for codice, frase in ANNUNCI:
            if codice in annunci["file"]:
                continue

            def fatto(nome, secondi, codice=codice):
                annunci["file"][codice] = nome
            yield {"nome": "annuncio «%s»" % frase, "testo": (lambda frase=frase: frase),
                   "file": codice + ".ogg", "cartella": "annunci", "fatto": fatto}


    def escursioni(vicine):
        # 2. Le escursioni: i testi sono quelli scritti nell'app (coda/passeggiate.json), riscritti
        #    per l'ascolto. L'impronta cambia quando un testo viene corretto: allora si registra di nuovo.
        passeggiate = leggi_json("coda/passeggiate.json", {}).get("passeggiate", [])
        if PRIMA_QUI:
            passeggiate.sort(key=lambda p: distanza_km(PRIMA_QUI[0][0], PRIMA_QUI[0][1], p["latitudine"], p["longitudine"]))
        attuali = {p["chiave"]: p["impronta"] for p in passeggiate}
        indice["racconti"] = [r for r in indice["racconti"]
                              if r.get("categoria") != "ESCURSIONE" or attuali.get(r["chiave"]) == r.get("impronta")]
        registrate = {r["chiave"] for r in indice["racconti"] if r.get("categoria") == "ESCURSIONE"}
        for p in passeggiate:
            if p["chiave"] in registrate:
                continue
            if bool(PRIMA_QUI) and nella_zona(p, RAGGIO_KM * 2.5) != vicine:
                continue
            base = "%d%s_1" % (p["chiave"], p["impronta"])

            def testo(p=p, base=base):
                gia = None
                try:
                    with open(percorso("testi", base + ".txt"), encoding="utf-8") as f:
                        gia = f.read().strip()
                except OSError:
                    pass
                if gia:
                    return gia
                richiesta = "Località: %s\n\nTesto della guida di viaggio:\n%s" % (p["titolo"], p["testo"])
                scritto = accorcia(pulisci(scrivi_testo(ISTRUZIONI_ESCURSIONE, richiesta)), MASSIMO_RACCONTO[1])
                if len(scritto) < 80:
                    raise RuntimeError("testo troppo corto")
                with open(percorso("testi", base + ".txt"), "w", encoding="utf-8") as f:
                    f.write(scritto + "\n")
                return scritto

            def fatto(nome, secondi, p=p):
                indice["racconti"].append({
                    "chiave": p["chiave"], "titolo": p["titolo"], "latitudine": p["latitudine"],
                    "longitudine": p["longitudine"], "categoria": "ESCURSIONE", "puntata": 1,
                    "file": nome, "secondi": secondi, "impronta": p["impronta"], "fonte": p.get("fonte", ""),
                })
            yield {"nome": "escursione: " + p["titolo"], "testo": testo, "file": base + ".ogg",
                   "cartella": "audio", "fatto": fatto}


    def da_rifare(in_zona):
        # 2 bis. I racconti da rifare (coda/rifare.json): il testo c'è già, cambia solo la voce.
        rifare = leggi_json("coda/rifare.json", {})
        for voce in list(indice["racconti"]):
            if voce["file"] not in rifare.get("file", []):
                continue
            if bool(PRIMA_QUI) and nella_zona(voce) != in_zona:
                continue
            testo_gia = leggi_testo(voce["chiave"], voce["puntata"])
            if not testo_gia:
                continue

            # Il file rifatto prende un nome nuovo: così i telefoni che avevano già scaricato
            # quello vecchio capiscono che devono prendere questo.
            vecchio = voce["file"]
            nuovo = vecchio.replace(".ogg", "_b.ogg")

            def fatto(nome, secondi, voce=voce, vecchio=vecchio):
                voce["file"] = nome
                voce["secondi"] = secondi
                rifare["file"].remove(vecchio)
                scrivi_json("coda/rifare.json", rifare)
                try:
                    os.unlink(percorso("audio", vecchio))
                except OSError:
                    pass
            yield {"nome": "da rifare: %s, puntata %d" % (voce["titolo"], voce["puntata"]),
                   "testo": (lambda t=testo_gia: t), "file": nuovo, "cartella": "audio", "fatto": fatto}


    def storia(gruppo, puntata):
        for luogo in gruppo:
            chiave = luogo["chiave"]
            if (chiave, puntata) in presenti or "%d_%d" % (chiave, puntata) in senza:
                continue
            # Una puntata si fa solo se esiste già la precedente.
            if puntata > 1 and (chiave, puntata - 1) not in presenti:
                continue

            def fatto(nome, secondi, luogo=luogo, puntata=puntata):
                indice["racconti"].append({
                    "chiave": luogo["chiave"], "titolo": luogo["titolo"], "latitudine": luogo["latitudine"],
                    "longitudine": luogo["longitudine"], "categoria": "STORIA", "puntata": puntata,
                    "file": nome, "secondi": secondi,
                    "fonte": luogo.get("fonte") or "https://it.wikipedia.org/?curid=%d" % luogo["chiave"],
                })
                presenti.add((luogo["chiave"], puntata))
            yield {"nome": "%s, puntata %d" % (luogo["titolo"], puntata),
                   "testo": (lambda luogo=luogo, puntata=puntata: prepara_testo(luogo, puntata, senza)),
                   "file": "%d_%d.ogg" % (chiave, puntata), "cartella": "audio", "fatto": fatto}



    # L'ordine: prima tutto ciò che serve nella zona scelta (frasi di annuncio, prime puntate che
    # mancano, racconti da rifare, escursioni dei dintorni, puntate successive), poi il resto.
    for lavoro in frasi():
        yield lavoro
    for lavoro in storia(zona, 1):
        yield lavoro
    for lavoro in da_rifare(True):
        yield lavoro
    for lavoro in escursioni(True):
        yield lavoro
    for puntata in PUNTATE:
        if puntata > 1:
            for lavoro in storia(zona, puntata):
                yield lavoro
    for lavoro in escursioni(False):
        yield lavoro
    for lavoro in da_rifare(False):
        yield lavoro
    for puntata in PUNTATE:
        for lavoro in storia(resto, puntata):
            yield lavoro


def salva(indice, senza):
    indice["racconti"].sort(key=lambda r: (r["chiave"], r["puntata"]))
    scrivi_json("indice.json", indice)
    scrivi_json("coda/senza.json", senza)


def main():
    solo_testi = "--solo-testi" in sys.argv
    for cartella in ("audio", "annunci", "testi", "coda"):
        os.makedirs(percorso(cartella), exist_ok=True)

    coda = leggi_json("coda/luoghi.json", {}).get("luoghi")
    if not coda:
        print("Costruisco l'elenco dei luoghi della regione...")
        coda = costruisci_coda()
    # I luoghi scelti a mano passano davanti: sono pochi e sono stati chiesti apposta.
    gia_in_coda = {l["chiave"] for l in coda}
    coda = [l for l in luoghi_aggiunti() if l["chiave"] not in gia_in_coda] + coda
    indice = leggi_json("indice.json", {"versione": 1, "cartella": "audio/",
                                        "formato": "Opus in contenitore Ogg, mono", "racconti": []})
    senza = leggi_json("coda/senza.json", {})
    spesa = leggi_json("coda/spesa.json", {"dollari": 0.0, "secondi": 0, "racconti": 0})
    if TETTO_DOLLARI > 0:
        print("Tetto di spesa: %.2f dollari. Spesi finora, secondo il mio conto: %.2f."
              % (TETTO_DOLLARI, spesa["dollari"]))

    inizio = time.time()
    fatti = 0
    ultima_voce = 0.0
    errori_di_fila = 0
    try:
        for lavoro in lavori(coda, indice, senza):
            if fatti >= MASSIMO_PER_VOLTA or time.time() - inizio > MINUTI_MASSIMI * 60:
                break
            # Con un tetto di spesa: mi fermo quando non c'è più margine per un racconto lungo.
            if TETTO_DOLLARI > 0 and not solo_testi and spesa["dollari"] + costo(150) > TETTO_DOLLARI:
                print("Tetto di spesa raggiunto: mi fermo qui.")
                break
            if solo_testi and lavoro["cartella"] == "annunci":
                continue
            try:
                testo = lavoro["testo"]()
                if testo is None or solo_testi:
                    if testo is not None:
                        fatti += 1
                    continue
                attesa = SECONDI_TRA_VOCI - (time.time() - ultima_voce)
                if attesa > 0 and SERVIZIO_VOCE == "gemini":
                    time.sleep(attesa)
                ultima_voce = time.time()
                nome, secondi = registra(0, 0, testo, nome=lavoro["file"], cartella=lavoro["cartella"])
            except QuotaFinita:
                raise
            except (RuntimeError, urllib.error.URLError, TimeoutError, subprocess.CalledProcessError,
                    ValueError, KeyError) as errore:
                print("  %s: non riuscito, %s" % (lavoro["nome"], errore))
                errori_di_fila += 1
                if errori_di_fila >= 5:
                    print("Troppi errori di fila: mi fermo qui.")
                    break
                continue
            errori_di_fila = 0
            lavoro["fatto"](nome, secondi)
            for voce in indice["racconti"]:
                if voce["file"] == nome and ULTIMO_MODELLO[0]:
                    voce["modello"] = ULTIMO_MODELLO[0]
            fatti += 1
            if TETTO_DOLLARI > 0:
                spesa["dollari"] = round(spesa["dollari"] + costo(secondi), 4)
                spesa["secondi"] += secondi
                spesa["racconti"] += 1
                scrivi_json("coda/spesa.json", spesa)
            print("  fatto: %s (%d secondi)" % (lavoro["nome"], secondi))
            salva(indice, senza)
    except QuotaFinita as fine:
        print("Mi fermo: quota o credito finiti (%s)." % fine)
    salva(indice, senza)
    print("Oggi: %d nuovi. Nella raccolta: %d racconti e %d frasi di annuncio."
          % (fatti, len(indice["racconti"]), len(indice.get("annunci", {}).get("file", {}))))


if __name__ == "__main__":
    main()
