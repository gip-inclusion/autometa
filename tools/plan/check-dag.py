#!/usr/bin/env python3
"""Checks <plan>/dag.json (sheets, dependencies, cycles, decisions) and prints the waves and the critical path."""

import argparse
import json
import os
import re
import subprocess
import sys

SECTIONS = ["## But", "## Périmètre", "## Vérification", "## Fini quand"]
WEIGHT = {"S": 1, "M": 2, "L": 4}


def repo_root(path):
    out = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else os.path.abspath(path)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("plan")
    p.add_argument("--root")
    a = p.parse_args()
    plan = os.path.abspath(a.plan)
    root = os.path.abspath(a.root) if a.root else repo_root(plan)
    dag = json.load(open(os.path.join(plan, "dag.json")))
    tasks = dag["taches"]
    errors, warnings = [], []

    ids = [t.get("id") for t in tasks]
    for i in {i for i in ids if ids.count(i) > 1}:
        errors.append(f"{i}: id en double")
    byid = {t["id"]: t for t in tasks}

    decisions_path = os.path.join(plan, "decisions.md")
    decisions = (
        set(re.findall(r"^\|\s*(D\d+)\s*\|", open(decisions_path).read(), re.M))
        if os.path.exists(decisions_path)
        else set()
    )
    covered = set()

    for t in tasks:
        tid = t.get("id", "?")
        for field in ("id", "titre", "fiche", "dependances"):
            if field not in t:
                errors.append(f"{tid}: champ {field} manquant")
        if t.get("effort") and t["effort"] not in WEIGHT:
            errors.append(f"{tid}: effort {t['effort']} inconnu (S, M, L)")
        fiche = os.path.join(root, t.get("fiche", ""))
        if not os.path.isfile(fiche):
            errors.append(f"{tid}: fiche absente {t.get('fiche')}")
        else:
            text = open(fiche).read()
            missing = [s for s in SECTIONS if s not in text]
            if missing:
                warnings.append(f"{tid}: sections absentes de la fiche : {', '.join(missing)}")
        errors += [f"{tid}: dépendance inconnue {d}" for d in t.get("dependances", []) if d not in byid]
        for d in t.get("couvre", []):
            covered.add(d)
            if decisions and d not in decisions:
                errors.append(f"{tid}: décision inconnue {d}")
    if decisions:
        for d in sorted(decisions - covered, key=lambda x: int(x[1:])):
            warnings.append(f"{d}: couverte par aucune tâche")

    state, order = {}, []

    def visit(i, path):
        if state.get(i) == 1:
            errors.append("cycle : " + " -> ".join(path + [i]))
            return
        if state.get(i) == 2 or i not in byid:
            return
        state[i] = 1
        for d in byid[i].get("dependances", []):
            visit(d, path + [i])
        state[i] = 2
        order.append(i)

    for i in byid:
        visit(i, [])

    for w in warnings:
        print("attention :", w)
    if errors:
        print("\n".join(errors))
        sys.exit(1)

    level, finish, prev = {}, {}, {}
    for i in order:
        deps = byid[i].get("dependances", [])
        level[i] = 1 + max((level[d] for d in deps), default=0)
        best = max(deps, key=lambda d: finish[d], default=None)
        prev[i] = best
        finish[i] = WEIGHT.get(byid[i].get("effort", "M"), 2) + (finish[best] if best else 0)
    for n in range(1, max(level.values(), default=0) + 1):
        wave = [i for i in order if level[i] == n]
        print(f"vague {n} : " + ", ".join(i + ("*" if byid[i].get("parallelisable") is False else "") for i in wave))
    poids = max(finish.values(), default=0)
    end = max(finish, key=finish.get, default=None)
    path = []
    while end:
        path.append(end)
        end = prev[end]
    print("chemin critique :", " -> ".join(reversed(path)), f"(poids {poids}, S=1 M=2 L=4)")
    print(f"OK, {len(tasks)} tâches  (* = tourne seule)")


if __name__ == "__main__":
    main()
