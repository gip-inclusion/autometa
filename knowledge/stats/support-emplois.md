---
source: autometa_tables_db
verifie_le: 2026-12-24
---
# Support de La plateforme de l'inclusion (ex-Emplois)

Données du support utilisateurs de La plateforme, issues de **Zendesk**.

**Tables :** schéma `public` d'`autometa_tables_db`, absentes du catalogue `documentation.doc_autometa_tables` : cette fiche en tient lieu
**Mise à jour :** En temps réel via webhooks n8n à chaque création ou modification de ticket
**Source :** Zendesk

## Schéma relationnel

```
support_emplois_tickets_infos  ──┐
(1 ligne par ticket)              ├── id_du_ticket ──> support_emplois_tickets_metrics
support_emplois_tickets_tags   ──┘                     (plusieurs lignes par ticket)
(N lignes par ticket)
```

Les trois tables se joignent via `id_du_ticket` (integer).

## Tables

### public.support_emplois_tickets_metrics

Métriques clés par ticket : délais de traitement, nombre de réouvertures, etc.

**Volumétrie :** plusieurs lignes par ticket. Le webhook ajoute une ligne à chaque envoi, le plus souvent identique aux précédentes : au 12/12/2026, 97 973 lignes pour 45 748 tickets, et un ticket sur trois seulement n'a qu'une ligne. Un `COUNT(*)`, une moyenne ou une jointure sur la table brute compte donc les tickets plusieurs fois.

Ramener d'abord la table à une ligne par ticket, la plus avancée. Faute d'horodatage d'insertion, réouvertures puis assignation départagent deux lignes à égalité :

```sql
WITH metrics AS (
    SELECT DISTINCT ON (id_du_ticket) *
    FROM public.support_emplois_tickets_metrics
    ORDER BY id_du_ticket, replies_number DESC NULLS LAST, full_resolution_time_minutes DESC NULLS LAST,
             reopens_number DESC NULLS LAST, assigned_at DESC NULLS LAST
)
SELECT COUNT(*) FROM metrics;
```

| Colonne | Type | Description |
|---------|------|-------------|
| `id_du_ticket` | integer | Identifiant du ticket ; il se répète, ce n'est pas une clé primaire |
| `created_at` | date | Date de création du ticket |
| `assigned_at` | date | Date d'assignation à un agent |
| `solved_at` | date | Date de résolution |
| `reopens_number` | integer | Nombre de réouvertures du ticket |
| `replies_number` | integer | Nombre de réponses échangées |
| `first_reply_time_minutes` | integer | Délai avant la première réponse (en minutes) |
| `first_resolution_time_minutes` | integer | Délai avant la première résolution (en minutes) |
| `full_resolution_time_minutes` | integer | Délai total jusqu'à la résolution définitive (en minutes) |

```sql
-- Temps de réponse moyen par mois (en heures)
WITH metrics AS (
    SELECT DISTINCT ON (id_du_ticket) *
    FROM public.support_emplois_tickets_metrics
    ORDER BY id_du_ticket, replies_number DESC NULLS LAST, full_resolution_time_minutes DESC NULLS LAST,
             reopens_number DESC NULLS LAST, assigned_at DESC NULLS LAST
)
SELECT
    DATE_TRUNC('month', created_at) as mois,
    COUNT(*) as nb_tickets,
    ROUND(AVG(first_reply_time_minutes) / 60.0, 1) as delai_premiere_reponse_h,
    ROUND(AVG(full_resolution_time_minutes) / 60.0, 1) as delai_resolution_h
FROM metrics
WHERE solved_at IS NOT NULL
GROUP BY 1
ORDER BY 1;
```

---

### public.support_emplois_tickets_tags

Tags associés aux tickets. Une ligne par tag par ticket.

**Volumétrie :** N lignes par ticket (autant que de tags)

| Colonne | Type | Description |
|---------|------|-------------|
| `tag_id` | text | Clé primaire composite (`{id_du_ticket}_{tag}`) |
| `id_du_ticket` | integer | FK vers les deux autres tables |
| `tag` | text | Valeur du tag |

**Origine des tags :**
- **Automatique** : générés depuis le formulaire de contact rempli par l'utilisateur
- **Manuel** : ajoutés par les agents de support

**Format des tags :** Les tags encodent souvent des informations structurées, ex :
- `c.b_aide-inscription_num-ss-invalide` → type d'acteur (`c.b`), sujet (`aide-inscription`), sous-problème (`num-ss-invalide`)
- `ddets`, `ddets-dreets` → type d'institution concernée
- `closed_by_merge` → action effectuée sur le ticket

```sql
-- Tags les plus fréquents
SELECT tag, COUNT(*) as nb_tickets
FROM public.support_emplois_tickets_tags
GROUP BY tag
ORDER BY nb_tickets DESC
LIMIT 20;

-- Tickets avec un tag spécifique
WITH metrics AS (
    SELECT DISTINCT ON (id_du_ticket) *
    FROM public.support_emplois_tickets_metrics
    ORDER BY id_du_ticket, replies_number DESC NULLS LAST, full_resolution_time_minutes DESC NULLS LAST,
             reopens_number DESC NULLS LAST, assigned_at DESC NULLS LAST
)
SELECT t.*, i.canal, m.full_resolution_time_minutes
FROM public.support_emplois_tickets_tags t
JOIN public.support_emplois_tickets_infos i ON t.id_du_ticket = i.id_du_ticket
JOIN metrics m ON t.id_du_ticket = m.id_du_ticket
WHERE t.tag = 'ddets'
ORDER BY i.ticket_cree_date DESC;
```

---

### public.support_emplois_tickets_infos

Informations contextuelles sur chaque ticket : identité du demandeur, sujet, canal.

**Volumétrie :** 1 ligne par ticket (au 14/12/2026, 47 682 lignes pour 47 682 tickets distincts)

| Colonne | Type | Description |
|---------|------|-------------|
| `id_du_ticket` | integer | Clé primaire (FK vers les deux autres tables) |
| `e_mail_du_demandeur` | text | Email de la personne au nom de qui le ticket est créé |
| `e_mail_de_l_envoyeur` | text | Email de la personne qui a effectivement soumis le ticket (peut différer si soumis par un tiers) |
| `sujet_du_ticket` | text | Intitulé du ticket |
| `ticket_cree_date` | date | Date de création (format date) |
| `ticket_cree_horodatage` | timestamp | Date et heure de création (format timestamp) |
| `canal` | text | Canal de contact (ex: `Web`) |

**Note :** `e_mail_du_demandeur` et `e_mail_de_l_envoyeur` peuvent différer si un agent ou un tiers soumet le ticket au nom d'un utilisateur.

**Usagers non masqués ici :** contrairement au skill `zendesk`, cette table rend les sujets et les e-mails tels que Zendesk les a reçus, usagers compris. Ne pas sélectionner `sujet_du_ticket`, `e_mail_du_demandeur` ni `e_mail_de_l_envoyeur`, et ne pas s'en servir pour retrouver une personne masquée ailleurs : les compter ou les joindre dans un agrégat suffit. Pour lire un sujet, passer par le skill `zendesk`.

```sql
-- Vue complète d'un ticket
WITH metrics AS (
    SELECT DISTINCT ON (id_du_ticket) *
    FROM public.support_emplois_tickets_metrics
    ORDER BY id_du_ticket, replies_number DESC NULLS LAST, full_resolution_time_minutes DESC NULLS LAST,
             reopens_number DESC NULLS LAST, assigned_at DESC NULLS LAST
)
SELECT
    i.id_du_ticket,
    i.ticket_cree_date,
    i.canal,
    m.first_reply_time_minutes,
    m.full_resolution_time_minutes,
    m.reopens_number,
    STRING_AGG(t.tag, ', ' ORDER BY t.tag) as tags
FROM public.support_emplois_tickets_infos i
JOIN metrics m ON i.id_du_ticket = m.id_du_ticket
LEFT JOIN public.support_emplois_tickets_tags t ON i.id_du_ticket = t.id_du_ticket
GROUP BY i.id_du_ticket, i.ticket_cree_date, i.canal, m.first_reply_time_minutes,
         m.full_resolution_time_minutes, m.reopens_number
ORDER BY i.ticket_cree_date DESC;
```

## Cas d'usage typiques

### Volume de tickets dans le temps

```sql
SELECT
    DATE_TRUNC('month', ticket_cree_date) as mois,
    COUNT(*) as nb_tickets,
    COUNT(DISTINCT e_mail_du_demandeur) as demandeurs_uniques
FROM public.support_emplois_tickets_infos
GROUP BY 1
ORDER BY 1;
```

### Tickets non résolus

```sql
WITH metrics AS (
    SELECT DISTINCT ON (id_du_ticket) *
    FROM public.support_emplois_tickets_metrics
    ORDER BY id_du_ticket, replies_number DESC NULLS LAST, full_resolution_time_minutes DESC NULLS LAST,
             reopens_number DESC NULLS LAST, assigned_at DESC NULLS LAST
)
SELECT i.id_du_ticket, i.ticket_cree_date,
       m.reopens_number, m.replies_number
FROM public.support_emplois_tickets_infos i
JOIN metrics m ON i.id_du_ticket = m.id_du_ticket
WHERE m.solved_at IS NULL
ORDER BY i.ticket_cree_date;
```

### Lien avec les utilisateurs de La plateforme

L'email du demandeur peut être croisé avec `public.utilisateurs` pour identifier son profil (employeur, prescripteur…). `type` ne le distingue plus : le profil se lit au rattachement, et la table a une ligne par rattachement, donc un e-mail se ramène d'abord à une ligne :

```sql
WITH profil AS (
    SELECT email,
        CASE WHEN bool_or(id_structure IS NOT NULL) THEN 'employeur'
             WHEN bool_or(id_organisation IS NOT NULL) THEN 'prescripteur ou orienteur'
             WHEN bool_or(id_institution IS NOT NULL) THEN 'institution' END AS profil
    FROM public.utilisateurs
    GROUP BY email
),
metrics AS (
    SELECT DISTINCT ON (id_du_ticket) *
    FROM public.support_emplois_tickets_metrics
    ORDER BY id_du_ticket, replies_number DESC NULLS LAST, full_resolution_time_minutes DESC NULLS LAST,
             reopens_number DESC NULLS LAST, assigned_at DESC NULLS LAST
)
SELECT
    COALESCE(p.profil, 'inconnu') as profil,
    COUNT(DISTINCT i.id_du_ticket) as nb_tickets,
    ROUND(AVG(m.full_resolution_time_minutes) / 60.0, 1) as delai_resolution_h
FROM public.support_emplois_tickets_infos i
LEFT JOIN profil p ON i.e_mail_du_demandeur = p.email
JOIN metrics m ON i.id_du_ticket = m.id_du_ticket
GROUP BY 1
ORDER BY nb_tickets DESC;
```
