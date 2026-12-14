---
title: Inventaire des connecteurs (Notion, Tally)
schedule: daily
timeout: 300
batch: synchros
---

Rafraîchit ce que contient chaque connecteur externe (racines Notion partagées, espaces Tally…) pour la page « Sources de données ». Un connecteur en échec conserve son inventaire précédent et fait enregistrer `failure` par `web.cron` (`cron_runs`, alerte Slack).
