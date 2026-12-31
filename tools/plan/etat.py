#!/usr/bin/env python3
"""Holds the run state of a plan: init, pretes, set, piege, fait, resume. Only the orchestrator calls it."""

import argparse
import datetime
import json
import os
import subprocess
import sys

STATUTS = ["a-lancer", "en-cours", "a-verifier", "fusionnee", "bloquee"]
ACTIFS = ("en-cours", "a-verifier")


def load(plan):
    dag = json.load(open(os.path.join(plan, "dag.json")))
    rel = dag.get("chantier", {}).get("etat")
    if rel:
        out = subprocess.run(["git", "-C", plan, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        root = out.stdout.strip() if out.returncode == 0 else plan
        path = os.path.join(root, rel)
    else:
        path = os.path.join(plan, "etat.json")
    state = json.load(open(path)) if os.path.exists(path) else None
    return dag, path, state


def save(path, state):
    with open(path, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")


WEIGHT = {"S": 1, "M": 2, "L": 4}


def remaining(tasks):
    """Longest weighted path from each task to the end of the DAG: the launch priority."""
    children = {i: [] for i in tasks}
    for t in tasks.values():
        for d in t["dependances"]:
            children[d].append(t["id"])
    memo = {}

    def walk(i):
        if i not in memo:
            memo[i] = WEIGHT.get(tasks[i].get("effort", "M"), 2) + max((walk(c) for c in children[i]), default=0)
        return memo[i]

    return {i: walk(i) for i in tasks}


def ready(dag, state):
    """Ready tasks, most critical first. A task that runs alone and comes first holds back the others."""
    tasks = {t["id"]: t for t in dag["taches"]}
    st = state["taches"]
    running = [i for i, s in st.items() if s["statut"] in ACTIFS]
    if any(tasks[i].get("parallelisable") is False for i in running):
        return []
    prio = remaining(tasks)
    candidates = sorted(
        (
            t
            for t in dag["taches"]
            if st[t["id"]]["statut"] == "a-lancer" and all(st[d]["statut"] == "fusionnee" for d in t["dependances"])
        ),
        key=lambda t: -prio[t["id"]],
    )
    if candidates and candidates[0].get("parallelisable") is False:
        return [] if running else [candidates[0]]
    cap = dag.get("chantier", {}).get("max_paralleles", 3) - len(running)
    return [t for t in candidates if t.get("parallelisable") is not False][: max(cap, 0)]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("plan")
    p.add_argument("cmd", choices=["init", "pretes", "set", "piege", "fait", "resume"])
    p.add_argument("args", nargs="*")
    p.add_argument("--raison")
    p.add_argument("--champ", action="append", default=[])
    a = p.parse_args()
    plan = os.path.abspath(a.plan)
    dag, path, state = load(plan)

    if a.cmd == "init":
        if state is not None:
            sys.exit(f"état déjà présent : {path}")
        now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        state = {
            "demarre": now,
            "pieges": [],
            "faits": [],
            "taches": {t["id"]: {"statut": "a-lancer", "tentatives": 0} for t in dag["taches"]},
        }
        save(path, state)
        print(f"état créé : {path}")
        return
    if state is None:
        sys.exit(f"pas d'état : lance d'abord `etat.py {a.plan} init`")
    for t in dag["taches"]:
        state["taches"].setdefault(t["id"], {"statut": "a-lancer", "tentatives": 0})

    if a.cmd == "pretes":
        for t in ready(dag, state):
            print(f"{t['id']}\t{t['titre']}" + ("\t(seule)" if t.get("parallelisable") is False else ""))
        return
    if a.cmd == "set":
        if len(a.args) != 2 or a.args[1] not in STATUTS:
            sys.exit("usage : set Txx <statut>, statuts : " + ", ".join(STATUTS))
        tid, statut = a.args
        if tid not in state["taches"]:
            sys.exit(f"tâche inconnue {tid}")
        entry = state["taches"][tid]
        if statut == "en-cours" and entry["statut"] != "en-cours":
            entry["tentatives"] = entry.get("tentatives", 0) + 1
        entry["statut"] = statut
        if a.raison:
            entry["raison"] = a.raison
        for kv in a.champ:
            k, _, v = kv.partition("=")
            entry[k] = v
        save(path, state)
        print(f"{tid} : {statut}")
        return
    if a.cmd in ("piege", "fait"):
        if not a.args:
            sys.exit("texte manquant")
        state["pieges" if a.cmd == "piege" else "faits"].append(" ".join(a.args))
        save(path, state)
        return
    counts = {s: 0 for s in STATUTS}
    for t in dag["taches"]:
        e = state["taches"][t["id"]]
        counts[e["statut"]] += 1
        extra = f" ({e['raison']})" if e.get("raison") else ""
        print(f"{t['id']}\t{e['statut']}\t{t['titre']}{extra}")
    print(" · ".join(f"{s} {n}" for s, n in counts.items()))


if __name__ == "__main__":
    main()
