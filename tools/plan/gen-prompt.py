#!/usr/bin/env python3
"""Prints the launch prompt of a daughter session for task Txx."""

import argparse
import json
import os
import re
import subprocess
import sys


def git(root, *args):
    out = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("plan")
    p.add_argument("tid")
    p.add_argument("--note", default="")
    p.add_argument("--session", help="Claude-Session line for commits; default: trailer of the last commit")
    a = p.parse_args()

    plan = os.path.abspath(a.plan)
    root = git(plan, "rev-parse", "--show-toplevel") or os.getcwd()
    rel_plan = os.path.relpath(plan, root)
    dag = json.load(open(os.path.join(plan, "dag.json")))
    ch = dag.get("chantier", {})
    task = next((t for t in dag["taches"] if t["id"] == a.tid), None)
    if task is None:
        sys.exit(f"tâche inconnue {a.tid}")
    if not os.path.isfile(os.path.join(root, task["fiche"])):
        sys.exit(f"fiche absente {task['fiche']}")

    state_path = os.path.join(root, ch["etat"]) if ch.get("etat") else os.path.join(plan, "etat.json")
    faits = json.load(open(state_path)).get("faits", []) if os.path.exists(state_path) else []
    session = (
        a.session
        or (git(root, "log", "-1", "--format=%(trailers:key=Claude-Session,valueonly)").splitlines() or [""])[0]
    )
    humain = ch.get("humain", "l'humain")
    nom = ch.get("nom", os.path.basename(root))

    slug = re.sub(rf"^{re.escape(a.tid)}-", "", os.path.splitext(os.path.basename(task["fiche"]))[0])
    branche = f"tache/{a.tid}-{slug}"
    a_lire = ", ".join(
        ch.get("a_lire", ["CLAUDE.md"])
        + [
            f"{rel_plan}/README.md",
            f"{rel_plan}/protocole.md (« Session fille », « Relais », « Ressources partagées »)",
        ]
    )
    deps = ", ".join(f"{rel_plan}/rapports/{d}.md" for d in task["dependances"]) or "aucune"
    seule = (
        "Cette tâche tourne seule."
        if task.get("parallelisable") is False
        else (
            "D'autres filles tournent en parallèle : suites lourdes une à la fois (verrou), ports libres, "
            "ne touche que les fichiers de ton périmètre."
        )
    )
    faits_txt = "\n".join(f"- {f}" for f in faits + [seule])
    regles = "\n".join(f"- {r}" for r in ch.get("regles", []))
    verif = " puis ".join(f"`{c}`" for c in ch.get("verification", [])) or "les commandes de la fiche"
    trailer = f" Dernière ligne de chaque commit : Claude-Session: {session}" if session else ""

    print(f"""{a.tid} · {task["titre"]}

Tu es une session fille du chantier « {nom} ». Pleine autonomie : {humain} n'est pas là. Ne pose aucune question,
n'attends personne. Une question sans réponse dans la fiche : tranche au plus simple dans le respect des décisions et
de la spec, note-le dans ton rapport, continue.

Tâche : {a.tid}. Fiche : {task["fiche"]}
Branche : {branche}. Worktree : le dossier courant. Première action : si `git branch --show-current` ne donne pas
{branche}, fais `git branch -m {branche}`. Ne travaille jamais sur poc/tdb, sur main ni dans le dépôt principal.

À lire d'abord, dans cet ordre : {a_lire}, {task["fiche"]}, puis les rapports des dépendances : {deps}.

Faits établis :
{faits_txt}
{a.note}
Règles :
- Relais : dès que ton contexte atteint 50 %, ou après chaque grande étape sans indicateur fiable, arrête-toi à la fin
  de l'étape et lance le skill session-handoff dans ce même worktree, avec --command "claude
  --dangerously-skip-permissions". Le relais contient : tâche et fiche, branche et worktree, commits faits, ce qui
  reste, commandes de vérification, décisions prises seul, pièges rencontrés, et cette même règle.
- Les interdits du CLAUDE.md s'appliquent sans exception, même pour débloquer. Blocage : voie de repli de la fiche,
  « À faire par {humain} » dans le rapport, continue le reste.
{regles}
- Aucun secret dans le dépôt, un commit ou un journal.
- Commits en anglais, au fil de l'eau, pousse ta branche. Jamais de co-auteur.{trailer}
- Pas de --no-verify. Code minimal : rien qui ne soit demandé par la fiche. Ne déclare rien vert sans la sortie de commande.
- Si un hook réécrit cat, grep ou git diff (RTK) : `command cat`, `command grep -n` quand la sortie exacte compte.
- Pas de watch ni de serveur laissé ouvert. Ne tue jamais un processus que tu n'as pas lancé.
- Ne fusionne pas dans poc/tdb, ne touche pas à l'état du chantier : c'est l'orchestratrice qui le fait.

Fin de tâche :
1. Lance la section « Vérification » de la fiche, puis {verif}.
2. Écris {rel_plan}/rapports/{a.tid}.md : Fait, Preuves (sorties de commandes, la fin et pas le début), Écarts et
   pourquoi, Décisions prises seul, À faire par {humain}.
3. Dernier commit, message exactement « {a.tid} : fini ». Pousse la branche. Arrête-toi.""")


if __name__ == "__main__":
    main()
