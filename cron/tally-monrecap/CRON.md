---
title: Nouvelles réponses Tally Mon Récap
schedule: daily
timeout: 120
batch: synchros
---

Lit les réponses complètes du formulaire de satisfaction Mon Récap (Tally `3xM8Er`) soumises
depuis le dernier passage, ne publie que les questions de la liste d'autorisation (toute question
absente — y compris les champs cachés — est ignorée), et affiche le résultat sur stdout pour
l'agent `temoignages-monrecap`.

Le curseur (horodatage de la dernière réponse traitée) est rangé dans
`dashboard_storage.tally_monrecap_state`. Au premier passage, la fenêtre couvre les 30 derniers
jours. Le code vit dans `lib/tally_monrecap.py`.

Exige `TALLY_API_KEY` dans l'environnement.
