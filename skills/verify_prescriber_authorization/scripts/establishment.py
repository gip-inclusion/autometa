"""Faits d'une demande d'habilitation : SIRENE, FINESS, précédents sur La plateforme, data·inclusion, liste nationale."""

import argparse
import csv
import html
import re
import sys
from pathlib import Path

import httpx
import nh3

from lib import finess
from lib.query import CallerType, execute_autometa_tables_query
from lib.sources import get_zendesk
from lib.zendesk import ZendeskError

API = "https://recherche-entreprises.api.gouv.fr/search"

with open(Path(__file__).with_name("legal_forms.csv"), newline="") as legal_forms:
    LEGAL_FORMS = dict(csv.reader(legal_forms, delimiter=";"))

# Why: article Zendesk Guide « Liste des prescripteurs habilités au national », modifié de temps en temps.
NATIONAL_LIST = 14733442624657

INDICATORS = {
    "est_association": "association",
    "est_finess": "FINESS",
    "est_service_public": "service public",
    "est_administration": "administration",
    "collectivite_territoriale": "collectivité territoriale",
    "est_siae": "SIAE",
    "est_ess": "ESS",
}


def search(**params) -> list[dict]:
    response = httpx.get(API, params=params, timeout=5)
    response.raise_for_status()
    return response.json()["results"]


def facts(siret: str) -> str:
    siret = re.sub(r"\s", "", siret)
    if not re.fullmatch(r"\d{14}", siret):
        return "SIRET refusé : 14 chiffres attendus."
    for unite in search(q=siret):
        for etablissement in unite["matching_etablissements"]:
            if etablissement["siret"] == siret:
                return render(unite, etablissement)
    return f"SIRET {siret} introuvable dans Recherche d'entreprises."


def render(unite: dict, etablissement: dict) -> str:
    siret = etablissement["siret"]
    nature = unite["nature_juridique"]
    complements = unite["complements"]
    lines = [
        f"Nom : {unite['nom_complet']}"
        + (f" ({sigle})" if (sigle := unite["sigle"]) and sigle not in unite["nom_complet"] else ""),
        f"Enseignes : {', '.join(etablissement['liste_enseignes'] or []) or 'aucune'}",
        f"SIRET {siret} : {'ouvert' if etablissement['etat_administratif'] == 'A' else 'fermé'}, "
        f"{'siège' if etablissement['est_siege'] else 'établissement secondaire'}, créé le {etablissement['date_creation']}",
        f"Unité légale : créée le {unite['date_creation']}, {unite['nombre_etablissements_ouverts']} établissement(s) ouvert(s)",
        f"Commune : {etablissement['libelle_commune']} ({etablissement['code_postal']}, INSEE {etablissement['commune']})",
        f"Adresse : {etablissement['adresse']}",
        f"Activité (NAF) : établissement {etablissement['activite_principale']}, unité légale {unite['activite_principale']}",
        f"Forme juridique : {nature} {LEGAL_FORMS.get(nature, '(libellé à chercher)')}",
        f"Indicateurs : {', '.join(nom for cle, nom in INDICATORS.items() if complements.get(cle)) or 'aucun'}",
        *finess.describe(siret, finess.lookup(siret)),
    ]
    if nature == "7210":
        ccas = search(nature_juridique="7361,7367", code_commune=etablissement["commune"], etat_administratif="A")
        lines.append(
            "CCAS ou CIAS ouvert dans la commune : "
            + ("; ".join(f"{u['nom_complet']} — SIRET {u['siege']['siret']}" for u in ccas) or "aucun")
        )
    if nature == "7113":
        lines.append(
            "Repère : PJJ et SPIP s'inscrivent avec le SIRET de leur service territorial (7172), pas du ministère."
        )
    lines.append(f"Fiche : https://annuaire-entreprises.data.gouv.fr/etablissement/{siret}")
    return "\n".join(lines)


def query(sql: str, **params) -> list[list] | None:
    result = execute_autometa_tables_query(sql, caller=CallerType.AGENT, params=params, timeout=20)
    return result.data["rows"] if result.success else None


def platform(siret: str, org: int | None) -> list[str]:
    """Les organisations de La plateforme au même SIRET, puis au même SIREN en comptes, hors celle vérifiée."""
    # Why: les identifiants commencent à 1 ; 0 n'exclut rien quand l'organisation n'est pas donnée.
    other = org or 0
    same_siret = query(
        "SELECT id, nom, type, habilitée, date_inscription FROM organisations"
        " WHERE siret_org_prescripteur = :siret AND id <> :org ORDER BY id",
        siret=siret,
        org=other,
    )
    same_siren = query(
        "SELECT type, habilitée, count(*) FROM organisations"
        " WHERE left(siret_org_prescripteur, 9) = :siren AND id <> :org GROUP BY 1, 2 ORDER BY 3 DESC, 1",
        siren=siret[:9],
        org=other,
    )
    return [
        "Même SIRET sur La plateforme : "
        + listed(
            same_siret,
            lambda row: f"{row[0]} {row[1]} — {row[2]}, {authorized(row[3])}, inscrite le {row[4]}",
            "aucune autre organisation",
        ),
        "Même SIREN sur La plateforme : "
        + listed(same_siren, lambda row: f"{row[0]} {authorized(row[1])} ×{row[2]}", "aucune autre organisation"),
    ]


def authorized(flag: int) -> str:
    return "habilitée" if flag else "non habilitée"


def listed(rows: list[list] | None, line, empty: str) -> str:
    if rows is None:
        return "requête en échec, à relancer à la main (skill autometa_tables_db)"
    return "; ".join(line(row) for row in rows) or empty


def data_inclusion(siret: str) -> str:
    """Les structures data·inclusion du même SIREN, hors la reprise de la déclaration faite sur La plateforme."""
    rows = query(
        "SELECT source, nom, siret, commune, site_web, reseaux_porteurs FROM data_inclusion.structures_v1"
        " WHERE left(siret, 9) = :siren AND source <> 'emplois-de-linclusion' ORDER BY siret = :siret DESC LIMIT 20",
        siren=siret[:9],
        siret=siret,
    )
    return "data·inclusion, même SIREN : " + listed(
        rows,
        lambda row: (
            f"{row[0]} — {row[1]} ({row[3]}, SIRET {row[2]}"
            + (f", réseaux {', '.join(row[5])}" if row[5] else "")
            + (f", {row[4]}" if row[4] else "")
            + ")"
        ),
        "aucune structure",
    )


def domains(org: int) -> str:
    """Les domaines des adresses des membres, calculés en SQL pour ne jamais lire les adresses."""
    rows = query(
        "SELECT split_part(email, '@', 2), count(*) FROM utilisateurs WHERE id_organisation = :org GROUP BY 1 ORDER BY 2 DESC",
        org=org,
    )
    return "Domaines des membres : " + listed(rows, lambda row: f"{row[0]} ×{row[1]}", "aucun membre rattaché")


def national_list() -> str:
    try:
        article = get_zendesk().get_article(NATIONAL_LIST)
    except (ZendeskError, httpx.HTTPError) as error:
        return f"Liste nationale indisponible ({error}) : lire l'article Zendesk Guide {NATIONAL_LIST}."
    text = html.unescape(nh3.clean(re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", article.body), tags=set()))
    return f"Liste nationale ({article.html_url}) :\n" + "\n".join(
        line.strip() for line in text.splitlines() if line.strip()
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("siret", help="SIRET de l'établissement (14 chiffres, espaces tolérés)")
    parser.add_argument("--org", type=int, help="identifiant de l'organisation vérifiée, sur La plateforme")
    args = parser.parse_args()
    siret = re.sub(r"\s", "", args.siret)
    try:
        print(facts(siret))
    except httpx.HTTPStatusError as error:
        sys.exit(f"Recherche d'entreprises répond {error.response.status_code} : réessayer dans une minute.")
    except httpx.TransportError:
        sys.exit("Recherche d'entreprises ne répond pas.")
    if not re.fullmatch(r"\d{14}", siret):
        return
    print(*platform(siret, args.org), sep="\n")
    if args.org:
        print(domains(args.org))
    print(data_inclusion(siret))
    print(national_list())


if __name__ == "__main__":
    main()
