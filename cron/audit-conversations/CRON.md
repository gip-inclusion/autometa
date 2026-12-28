---
title: Auditer les conversations
schedule: daily
batch: xl
timeout: 25200
---

Audite les conversations de la nuit (`web/audit_night.py` : le run nocturne, puis le lundi la passe hebdomadaire).
Elle tourne dans le lot `xl`, dont le conteneur tient plusieurs auditeurs à la fois ; l'audit dure plus longtemps que
les synchros et ne doit pas les retarder. Un run que la limite de temps arrête est repris la nuit suivante.

La limite de 7 h couvre le pire cas : 3 h 20 pour les quatre lots d'une nuit (deux à la fois, un essai de 40 min puis un
de 60 min), et le lundi 3 h pour la passe hebdomadaire, plus 30 min par tranche de 150 incidents à regrouper au-delà de
la première. La recalculer si `AUDIT_BATCHES_PER_NIGHT` augmente.

L'audit lit les messages arrivés depuis le run précédent, les fait relire par des modèles qui n'ont que des outils
de lecture, et enregistre les incidents dans les tables `audit_*`. Un message de comptes part dans le canal d'alerte ;
le reste se lit sur la page `/audit`, réservée aux administrateurs.

En production seulement : ailleurs la tâche ne fait rien. Un run interrompu est repris la nuit suivante, qui le dit dans
le canal d'alerte avant tout travail ; la fenêtre suivante attend alors la nuit d'après. Repris deux fois sans
s'achever, ses lots restants sont abandonnés et la fenêtre suivante s'ouvre la même nuit. Un lot qui échoue plusieurs nuits de suite est abandonné : ses conversations restent non
auditées, le run le note et le message le dit.

Pour l'éteindre, ajouter `cron: false` dans ce front-matter.
