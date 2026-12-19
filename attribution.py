#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
paasi / attribution.py — pourquoi WPEA, PAASI et Label Equilibre montent ou
baissent.

Le script ne calcule aucune fenetre : il livre ~3 mois de cours bruts alignes
sur un calendrier commun. La page choisit sa periode et recalcule tout.

Un agregat est defini par une combinaison lineaire d'instruments :

    ("libelle", poids, [(ticker, coefficient, ticker_de_change), ...])

Les coefficients somment toujours a 1. Une liste vide = agregat fige (poids
connu, evolution inconnue), qui tombe dans le residu.

Cela permet deux choses qu'un simple ticker ne permettait pas :
  - convertir un titre asiatique en euros (2330.TW via EURTWD=X) ;
  - reconstruire un "reste de pays" en retranchant les megacaps de l'ETF
    pays, dont les indices sont plafonnes 20/35 et sous-ponderent
    massivement TSMC, Samsung et SK Hynix.

POIDS : saisis a la main, aucun acces iShares (leurs pages bloquent les
        serveurs GitHub). Mise a jour du 19/12/2026 :
          - indices : fiches MSCI au 30/11/2026 (MSCI World USD et
            MSCI Emerging Markets Asia USD), poids pays, secteurs et
            premieres lignes pris directement sur l'indice ;
          - megacaps dans les ETF pays : justETF au 30/10/2026.
        A refaire vers debut mars 2027 (fiches MSCI fin fevrier).

LABEL EQUILIBRE ESR (PEG, QS0009080746) : la reference n'est pas un ticker
Yahoo mais la valeur liquidative du fonds, deja relevee par le depot
mes-actions (history.json). Poids = indice de reference officiel du fonds,
fixe : 25 % MSCI World + 25 % MSCI EMU + 50 % Bloomberg Euro Aggregate.
Le residu mesure donc l'ecart de gestion (allocation tactique 35-65 %
d'actions, selection ISR, frais), et non une erreur de reconstruction.

Un ticker peut s'ecrire "A|B" : B est un secours si A ne repond pas.

EFFET DE CHANGE (page World seulement) : les ETF sectoriels sont cotes en
euros, donc leur cours melange le marche et la monnaie. Si un fonds porte
une cle "change", le script construit un panier de devises pondere comme
l'indice, ramene chaque secteur en monnaie locale (cours en euros divise
par le panier) et ajoute une ligne "Effet de change" marquee change=True.
Son poids est la part de l'indice cotee dans ces devises ; sa courbe est
la variation du panier face a l'euro depuis le debut de la fenetre. Les
devises non retenues (euro, dollar australien, couronnes...) sont
considerees comme fixes : leur effet, faible, tombe dans le residu.

Sortie : attribution.json
"""

import json
import sys
import time
import datetime as dt

try:
    from curl_cffi import requests as creq
    HAVE_CFFI = True
except ImportError:
    import requests as creq
    HAVE_CFFI = False

RANGE = "2y"           # assez long pour l'historique complet de Label Equilibre
GARDE_JOURS = 68       # ~3 mois ; un fonds peut demander "garde": None = tout
OUT_FILE = "attribution.json"
POIDS_DATE = "2026-11-30"

TWD, KRW = "EURTWD=X", "EURKRW=X"

# ----------------------------------------------------------------------
# Poids des megacaps DANS L'ETF pays (releve justETF au 30/10/2026).
# Ce sont eux qui comptent, pas les plafonds theoriques : entre deux
# reequilibrages le poids derive sous le plafond.
# ----------------------------------------------------------------------
ETF_TSMC = 0.3141                    # TSMC dans iShares MSCI Taiwan
ETF_SS, ETF_SK = 0.3190, 0.1717      # Samsung (ord 28.16 + pref 3.74) et SK Hynix dans Amundi Korea

kTW = 1.0 / (1.0 - ETF_TSMC)                 # 1.4579
kKR = 1.0 / (1.0 - ETF_SS - ETF_SK)          # 1.9635

# Poids relatifs dans la memoire coreenne (indice au 30/11/2026) :
# Samsung 7.50 + pref 1.05 = 8.55, SK Hynix 5.72
MEM_SS = (7.50 + 1.05) / (7.50 + 1.05 + 5.72)
MEM_SK = 1.0 - MEM_SS

PAASI = {
    "cle": "paasi",
    "nom": "PAASI — MSCI Emerging Asia",
    "ref_ticker": "PAASI.PA",
    "controles": ["CEBL.DE"],
    "agregats": [
        # TSMC seul : premier moteur de l'indice a lui tout seul
        ("TSMC — fonderie", 18.90,
         [("2330.TW", 1.0, TWD)]),

        # Chaine IA taiwanaise = ETF Taiwan moins TSMC (Taiwan 33.12 - 18.90)
        ("Chaine IA taiwanaise", 14.22,
         [("ITWN.AS", kTW, None), ("2330.TW", -ETF_TSMC * kTW, TWD)]),

        # Memoire coreenne : Samsung (ord + pref) et SK Hynix
        ("Memoire coreenne", 14.27,
         [("005930.KS", MEM_SS, KRW), ("000660.KS", MEM_SK, KRW)]),

        # Coree hors memoire = ETF Coree moins les deux megacaps (22.09 - 14.27)
        ("Coree hors memoire", 7.82,
         [("KRW.PA", kKR, None),
          ("005930.KS", -ETF_SS * kKR, KRW),
          ("000660.KS", -ETF_SK * kKR, KRW)]),

        # Chine 24.69 (actions A comprises dans l'indice) : ICGA couvre le tout
        ("Chine — plateformes et banques", 24.69,
         [("ICGA.DE", 1.0, None)]),

        ("Inde — banques et consommation", 16.89,
         [("PINR.PA", 1.0, None)]),

        # Thailande 1.17 + autres pays (Malaisie, Indonesie, Philippines) 2.05
        ("Reste (ASEAN, divers)", 3.22, []),
    ],
}

WORLD = {
    "cle": "world",
    "nom": "WPEA — MSCI World",
    "ref_ticker": "WPEA.PA",
    "controles": ["EUNL.DE"],
    "agregats": [
        # Fiche MSCI World (USD) au 30/11/2026
        ("Technologie",                  27.78, [("XDWT.DE", 1.0, None)]),
        ("Finance",                      16.48, [("XDWF.DE", 1.0, None)]),
        ("Industrie",                    10.92, [("XDWI.DE", 1.0, None)]),
        ("Sante",                        10.43, [("XDWH.DE", 1.0, None)]),
        ("Consommation discretionnaire",  9.35, [("XDWC.DE", 1.0, None)]),
        ("Telecoms et medias",            7.75, [("XDWS.DE", 1.0, None)]),
        ("Consommation de base",          5.61, [("XDWY.DE", 1.0, None)]),
        ("Energie",                       4.19, [("XDW0.DE", 1.0, None)]),
        ("Materiaux",                     3.20, [("XDWM.DE", 1.0, None)]),
        ("Services publics",              2.61, [("XDWU.DE", 1.0, None)]),
        ("Autres (immobilier, divers)",   1.66, []),
    ],
    # Poids pays de la fiche MSCI World au 30/11/2026. Ticker EURxxx=X :
    # unites de devise pour 1 euro.
    "change": [("EURUSD=X", 72.85), ("EURJPY=X", 5.67), ("EURGBP=X", 3.52),
               ("EURCAD=X", 3.42), ("EURCHF=X", 2.37)],
}

EQUILIBRE = {
    "cle": "equilibre",
    "nom": "Amundi Label Equilibre ESR",
    "ref_ticker": "Label Équilibre",
    "ref_url": "https://raw.githubusercontent.com/guermeurdaniel-cpu/"
               "mes-actions/main/history.json",
    "ref_cle": "QS0009080746",
    "poids_date": "indice de reference du fonds (fixe)",
    "garde": None,          # tout l'historique de VL (depuis le 18/06/2026)
    "controles": [],
    "agregats": [
        ("Actions monde — MSCI World",       25.0, [("EUNL.DE", 1.0, None)]),
        ("Actions zone euro — MSCI EMU",     25.0, [("SXR7.DE", 1.0, None)]),
        ("Obligations euro — Euro Aggregate", 50.0,
         [("SYBA.DE|EUN4.DE", 1.0, None)]),
    ],
}

FONDS = [WORLD, PAASI, EQUILIBRE]


# ----------------------------------------------------------------------
def http_get(url, **kw):
    kw.setdefault("timeout", 20)
    if HAVE_CFFI:
        kw.setdefault("impersonate", "chrome")
    else:
        kw.setdefault("headers", {"User-Agent": "Mozilla/5.0"})
    return creq.get(url, **kw)


_cache = {}


def yahoo(symbol):
    """Cours ajustes des dividendes : {date iso: cours}."""
    if symbol in _cache:
        return _cache[symbol]
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?range={RANGE}&interval=1d&events=div%2Csplit")
    print(f"  [yahoo] {symbol}", flush=True)
    serie = {}
    try:
        r = http_get(url)
        if r.status_code != 200:
            print(f"    [!] HTTP {r.status_code}", flush=True)
            _cache[symbol] = serie
            return serie
        res = r.json()["chart"]["result"][0]
        stamps = res.get("timestamp") or []
        ind = res.get("indicators", {})
        adj = ind["adjclose"][0].get("adjclose") if ind.get("adjclose") else None
        vals = adj if adj and any(v is not None for v in adj) \
            else (ind.get("quote") or [{}])[0].get("close") or []
        for t, v in zip(stamps, vals):
            if v is not None:
                serie[dt.datetime.utcfromtimestamp(t).date().isoformat()] = float(v)
    except Exception as exc:
        print(f"    [!] {exc.__class__.__name__}", flush=True)
    _cache[symbol] = serie
    time.sleep(0.4)
    return serie


def serie_url(url, cle):
    """Valeurs liquidatives publiees en JSON : {cle: [{date, value}, ...]}."""
    print(f"  [vl] {cle}", flush=True)
    r = creq.get(url, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"VL {cle} : HTTP {r.status_code}")
    return {p["date"]: float(p["value"]) for p in r.json().get(cle, [])
            if p.get("value") is not None}


def premier_dispo(ticker):
    """Premiere serie non vide parmi "A|B|..." ; renvoie (symbole, serie)."""
    for sym in ticker.split("|"):
        s = yahoo(sym)
        if s:
            return sym, s
    return ticker, {}


def aligner(serie, calendrier):
    """Projette sur le calendrier commun en reportant la derniere cloture."""
    out, dernier = [], None
    for d in calendrier:
        if d in serie:
            dernier = serie[d]
        out.append(dernier)
    prem = next((v for v in out if v is not None), None)
    if prem is None:
        return None
    return [prem if v is None else v for v in out]


def cours_en_euros(ticker, fx, calendrier):
    """Cours alignes, convertis en euros si un ticker de change est donne."""
    c = aligner(premier_dispo(ticker)[1], calendrier)
    if c is None:
        return None
    if fx:
        t = aligner(yahoo(fx), calendrier)
        if t is None:
            return None
        c = [p / x for p, x in zip(c, t)]      # fx = unites locales par euro
    return c


def synthetique(termes, calendrier):
    """Serie de cours reconstituee a partir d'une combinaison de rendements."""
    parts = []
    for ticker, coef, fx in termes:
        c = cours_en_euros(ticker, fx, calendrier)
        if c is None:
            return None, f"{ticker} indisponible"
        parts.append((coef, c))
    n = len(calendrier)
    cours, niveau = [100.0], 100.0
    for i in range(1, n):
        r = sum(coef * (c[i] / c[i - 1] - 1) for coef, c in parts)
        niveau *= (1 + r)
        cours.append(niveau)
    return cours, None


def panier(devises, calendrier, base):
    """Valeur en euros d'un panier de devises, 1 au premier jour.

    base = 100 : chaque devise compte pour son poids dans l'indice entier
    (le reste est suppose fixe) ; base = None : panier normalise sur les
    seules devises listees."""
    tot = sum(w for _, w in devises)
    den = base if base else tot
    parts = []
    for t, w in devises:
        s = aligner(yahoo(t), calendrier)
        if s is None:
            return None
        parts.append((w / den, [1.0 / x for x in s]))
    niveau, out = 1.0, [1.0]
    for i in range(1, len(calendrier)):
        niveau *= 1 + sum(c * (v[i] / v[i - 1] - 1) for c, v in parts)
        out.append(niveau)
    return out


# ----------------------------------------------------------------------
def traiter(fonds):
    print(f"\n=== {fonds['nom']} ===", flush=True)

    if fonds.get("ref_url"):
        ref = serie_url(fonds["ref_url"], fonds["ref_cle"])
    else:
        ref = yahoo(fonds["ref_ticker"])
    if len(ref) < 30:
        raise RuntimeError(f"Serie {fonds['ref_ticker']} trop courte")
    garde = fonds.get("garde", GARDE_JOURS)
    calendrier = sorted(ref) if garde is None else sorted(ref)[-garde:]
    prix_ref = [round(ref[d], 4) for d in calendrier]
    n = len(calendrier)

    resultats, somme, poids_fige = [], 0.0, 0.0

    devises = fonds.get("change")
    plein = panier(devises, calendrier, 100) if devises else None
    if devises and plein is None:
        print("    [!] panier de devises indisponible : secteurs en euros",
              flush=True)

    for libelle, poids, termes in fonds["agregats"]:
        item = {"libelle": libelle, "poids": poids,
                "instruments": [premier_dispo(t[0])[0] for t in termes]}

        if not termes:
            poids_fige += poids
            item.update({"suivi": False, "cours": None,
                         "perf_pct": None, "contrib": None})
            resultats.append(item)
            continue

        cours, err = synthetique(termes, calendrier)
        if cours is None:
            poids_fige += poids
            item.update({"suivi": False, "cours": None, "perf_pct": None,
                         "contrib": None, "erreur": err})
            print(f"    [!] {libelle} : {err}", flush=True)
            resultats.append(item)
            continue

        if plein:
            cours = [c / b for c, b in zip(cours, plein)]   # monnaie locale

        perf = (cours[-1] / cours[0] - 1) * 100.0
        contrib = poids * perf / 100.0
        somme += contrib
        item.update({"suivi": True, "cours": [round(v, 5) for v in cours],
                     "perf_pct": round(perf, 2), "contrib": round(contrib, 3)})
        resultats.append(item)

    if plein:
        seul = panier(devises, calendrier, None)
        poids = round(sum(w for _, w in devises), 2)
        perf = (seul[-1] - 1) * 100.0
        contrib = poids * perf / 100.0
        somme += contrib
        resultats.append({
            "libelle": "Effet de change — dollar, yen, livre…",
            "poids": poids, "change": True,
            "instruments": [t for t, _ in devises], "suivi": True,
            "cours": [round(100.0 * v, 5) for v in seul],
            "perf_pct": round(perf, 2), "contrib": round(contrib, 3)})

    controles = {}
    for sym in fonds.get("controles", []):
        s = aligner(yahoo(sym), calendrier)
        if s:
            controles[sym] = round((s[-1] / s[0] - 1) * 100.0, 2)

    perf_ref = (prix_ref[-1] / prix_ref[0] - 1) * 100.0
    residu = perf_ref - somme
    print(f"  {calendrier[0]} -> {calendrier[-1]} ({n} cotations)", flush=True)
    print(f"  {fonds['ref_ticker']} {perf_ref:+.2f} % | somme {somme:+.2f} pt "
          f"| residu {residu:+.2f} pt | poids fige {poids_fige:.2f} %", flush=True)
    for r in resultats:
        if r["suivi"]:
            print(f"    {r['libelle'][:32]:34s} {r['poids']:5.2f} % "
                  f"perf {r['perf_pct']:+7.2f} % contrib {r['contrib']:+6.2f} pt",
                  flush=True)
        else:
            print(f"    {r['libelle'][:32]:34s} {r['poids']:5.2f} %  (fige)",
                  flush=True)
    for k, v in controles.items():
        print(f"    [controle] {k} {v:+.2f} %", flush=True)
    print(f"  [verif] somme des poids "
          f"{sum(r['poids'] for r in resultats if not r.get('change')):.2f} %",
          flush=True)

    return {
        "cle": fonds["cle"],
        "nom": fonds["nom"],
        "ref_ticker": fonds["ref_ticker"],
        "poids_date": fonds.get("poids_date", POIDS_DATE),
        "dates": calendrier,
        "prix_ref": prix_ref,
        "perf_ref_pct": round(perf_ref, 2),
        "somme_contrib": round(somme, 3),
        "residu": round(residu, 3),
        "poids_non_suivi": round(poids_fige, 2),
        "controles": controles,
        "agregats": resultats,
    }


def main():
    print(f"coefficients : Taiwan reste = {kTW:.4f} ETF "
          f"{-ETF_TSMC * kTW:+.4f} TSMC | Coree reste = {kKR:.4f} ETF "
          f"{-ETF_SS * kKR:+.4f} Samsung {-ETF_SK * kKR:+.4f} SKHynix",
          flush=True)
    print(f"memoire coreenne : {MEM_SS:.3f} Samsung + {MEM_SK:.3f} SKHynix",
          flush=True)

    fonds = []
    for f in FONDS:
        try:
            fonds.append(traiter(f))
        except Exception as exc:
            print(f"[ECHEC] {f['cle']} : {exc}", flush=True)

    if not fonds:
        print("Aucun fonds traite, fichier non ecrit", flush=True)
        return 1

    with open(OUT_FILE, "w", encoding="utf-8") as fh:
        json.dump({
            "generated": dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "poids_date": POIDS_DATE,
            "fonds": fonds,
        }, fh, ensure_ascii=False, indent=1)
    print(f"\n-> {OUT_FILE} ({len(fonds)} fonds)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
