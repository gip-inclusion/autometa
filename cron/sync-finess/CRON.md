---
title: Référentiel FINESS des établissements
schedule: daily
timeout: 600
batch: synchros
---

Recharge l'extraction nationale FINESS des établissements (data.gouv) dans `dashboard_storage.finess_etablissements`, seulement quand data.gouv publie une nouvelle édition : les autres jours, la tâche lit la somme de contrôle de la ressource et s'arrête. Le code vit dans `lib/finess.py`.

Le skill `verify_prescriber_authorization` s'en sert pour donner la catégorie (CADA, CHRS, pension de famille…) des établissements d'un SIRET et de son SIREN, que l'API Recherche d'entreprises ne donne pas.
