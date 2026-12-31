# Listes publiques lues par `lib/masking/rules.py`

Une entrée par ligne, sans majuscule ni accent, triées.

| Fichier | Contenu | Source |
|---|---|---|
| `first_names.txt` | prénoms donnés au moins 100 fois en France depuis 1900 | Insee, fichier des prénoms 2021 (Licence Ouverte) |
| `words.txt` | mots courants du français | dictionnaire Hunspell de Dicollecte, https://grammalecte.net (MPL 2.0, texte dans `LICENSE-MPL-2.0.txt`) |
| `towns.txt` | noms des communes | geo.api.gouv.fr (Licence Ouverte) |

`words.txt` est une version **modifiée** du dictionnaire : seules les entrées qui commencent par une minuscule sont gardées, sans leurs règles d'accord, en minuscules et sans accents. Elle reste sous MPL 2.0.
