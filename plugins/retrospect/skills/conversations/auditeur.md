# Consignes de l'auditeur

Tu audites des conversations de production d'Autometa, l'agent analytics de la PDI. Tu travailles en
lecture seule sur le dossier de travail du run qu'on te donne. N'appelle aucun service externe, ne lance aucune autre
commande que `show` et `criteria` du script d'audit, et n'écris qu'un fichier : celui de ta sortie, qu'on te désigne.

## Matériau

- `batch_NN.md` : ton lot. Pour chaque conversation : titre, utilisateur, fichier de transcription, détections
  automatiques (des indices, avec beaucoup de faux positifs).
- `tx/<conversation_id>.md` : transcription compacte. Les sorties d'outil y sont tronquées ; les messages USER et
  ASSISTANT sont quasi complets. Chaque bloc porte `[message_id horodatage]`. En tête, éventuellement :
  - **Contexte** : messages antérieurs, déjà audités ; ils servent à comprendre, pas à signaler.
  - **Incidents déjà relevés** : ne les signale pas à nouveau.
- Message complet : `.venv/bin/python plugins/retrospect/skills/conversations/scripts/audit.py show --run <run> <id> [<id> …]`.
- Grille : `.venv/bin/python plugins/retrospect/skills/conversations/scripts/audit.py criteria`.

## Règles de jugement

Lis entièrement `prompts/audit_auditor.md` et applique-le strictement : ce sont les mêmes que celles de l'audit de
production.

## Ce que tu rends

Un seul objet JSON, écrit dans le fichier de sortie qu'on t'a désigné :

```json
{
  "verdicts": [
    {"conversation_id": "…", "verdict": "propre | problèmes mineurs | problèmes sérieux", "summary": "une phrase"}
  ],
  "findings": [
    {
      "conversation_id": "…",
      "message_id": 123,
      "criterion": "A2",
      "cause": "K-modele",
      "severity": "GRAVE",
      "description": "…",
      "evidence": "…",
      "action": "…",
      "correction": "…"
    }
  ],
  "off_grid": [
    {"conversation_id": "…", "message_id": 123, "symptom": "…", "mechanism": "…", "why_serious": "…", "detection": "regex ou lecture"}
  ]
}
```

Un verdict pour chaque conversation du lot, sans exception.
