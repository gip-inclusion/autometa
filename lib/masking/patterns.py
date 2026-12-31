"""How French support tickets write numbers, addresses, names and the clues that tell a user from a professional."""

import re

CONSUMER_DOMAIN = re.compile(
    r"^(gmail|googlemail|hotmail|outlook|live|msn|yahoo|ymail|orange|wanadoo|free|sfr|neuf|bbox|laposte|icloud|me|aol|gmx"
    r"|proton|protonmail|numericable|messagerie|courriel)\.(com|fr|net|me|example|be|ch|de)$",
    re.I,
)
OWN_DOMAIN = re.compile(r"plateforme|zendesk|inclusion\.(?:beta\.)?gouv")
OWN_ADDRESS = re.compile(r"plateforme|inclusion\.(?:beta\.)?gouv")
EMAIL = re.compile(r"[\w.+'-]+(?:@|%40)[\w-]+(?:\.[\w-]+)+")
AT = re.compile("@|%40")

PHONE = re.compile(
    r"(?<![\d/])(?:(?:\+|00)\s?33[ .\-]*(?:\(0\))?[ .\-]*|\(?0\)?[ .\-/]?)[1-9](?:[ .\-/]{0,2}\d){8}(?![\d])"
)
PHONE_PREFIX = re.compile(r"^(?:\+|00)\s?33[ .\-]*(?:\(0\)[ .\-]*)?|^\(0\)")
PHONE_GROUPS = ([10], [9], [2] * 5, [1, 2, 2, 2, 2], [4, 3, 3], [3, 3, 3], [4, 2, 2, 2])
MONTH = (
    r"(?:janv(?:ier|\.)?|f[ée]v(?:rier|\.)?|mars|avr(?:il|\.)?|mai|juin|juil(?:let|\.)?|ao[uû]t|sept(?:embre|\.)?"
    r"|oct(?:obre|\.)?|nov(?:embre|\.)?|d[ée]c(?:embre|\.)?)"
)
DATE = re.compile(
    r"(?<![\d/])(?:(?:0?[1-9]|[12]\d|3[01])(?:er)?\s?[/.\- ]\s?(?:0?[1-9]|1[0-2])\s?[/.\- ]\s?((?:19|20)?\d\d)"
    r"|((?:19|20)\d\d)-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
    rf"|(?:0?[1-9]|[12]\d|3[01])(?:er)?\s+{MONTH}\s+((?:19|20)?\d\d))(?![\d/])",
    re.I,
)
LONG_YEAR = re.compile(r"(?:19|20)\d\d")
BIRTH_CLUE = re.compile(r"\bn[ée]+(?:\s?\(e\)|e|\.e)?s?\s+(?:le|en)?\s*:?|naissance|\bddn\b|\bdate de n", re.I)
BORN_JUST_BEFORE = re.compile(r"(?:\bn[ée]+(?:\s?\(e\)|e)?s?\s+(?:le|en)?|naissance|\bddn)\s*:?\s*$", re.I)
BIRTH_WITHOUT_SEPARATOR = re.compile(
    rf"(?:\bn[ée]+(?:\(e\)|e)?\s+(?:le|en)|naissance|\bddn\b)\s*:?\s*(\d{{8}}(?!\d)|{MONTH}\s+(?:19|20)\d\d"
    r"|(?:19|20)\d\d(?![\d\-]))",
    re.I,
)
DATED_ACT = re.compile(
    r"agr[ée]ment|d[ée]cret|arr[êe]t[ée]|\bloi\b|cr[ée][ée]{1,2}|circulaire|convention|depuis|ouvert"
    r"|contrat (?:du|d[ée]marr\w*|sign[ée]\w*)",
    re.I,
)

SEPARATOR = r"[ .\-\u00a0]"
NIR_BODY = rf"(?<!\d)[1-478]{SEPARATOR}?\d\d{SEPARATOR}?\d\d{SEPARATOR}?\d[\dAB]{SEPARATOR}?\d{{3}}{SEPARATOR}?\d{{3}}"
NIR = re.compile(rf"(?=({NIR_BODY}(?:{SEPARATOR}?/?{SEPARATOR}?\d\d)(?!\d)))")
NIR_WITHOUT_KEY = re.compile(rf"(?=({NIR_BODY}(?!\d)))")
NIR_CLUE = re.compile(r"s[ée]cu|\bnir\b|vitale|\bss\b", re.I)
LONG_NUMBER = re.compile(r"(?<![\d])[1-478](?:[ .\-]?[\dAB]){12,14}(?![\d])")
SIRET = re.compile(r"(?=((?<!\d)\d{3}[ .\u00a0]?\d{3}[ .\u00a0]?\d{3}[ .\u00a0]?\d{5}(?!\d)))")
SIRET_CLUE = re.compile(r"siret\W{0,4}$", re.I)
PASS = re.compile(r"(?<!\d)\d{5}[ .\-]?\d{2}[ .\-]?\d{5}(?!\d)")
PASS_AFTER_WORD = re.compile(r"\bpass\b[^\n\d]{0,20}(\d(?:[ .\-]{0,2}\d){11})(?!\d)", re.I)
IBAN = re.compile(
    r"\bFR\s?\d\d(?:[ \-]?[\dA-Z]){23}\b"
    r"|\b(?:BE|ES|DE|IT|PT|LU|NL|RO|PL)\d\d(?:[ \-]?[\dA-Z]{4}){3,6}(?:[ \-]?[\dA-Z]{1,3})?\b"
)
AMOUNT = re.compile(r"(?<!\d)\d{1,3}(?:[ .\u00a0]\d{3})*(?:,\d\d)?\s?(?:€|euros?\b)")
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
JOB_SEEKER_ID = re.compile(r"(?<![\d\w])\d{7}\s?[A-Z](?![\w])")
JOB_SEEKER_ID_AFTER_WORD = re.compile(
    r"(?:identifiant|\bid\b|\bide\b|n°|num[ée]ro)[^\n\d]{0,25}(?:france travail|p[ôo]le emploi|\bft\b|\bpe\b"
    r"|demandeu(?:r|se) d['’]emploi)[^\n\d]{0,12}(\d{7,11}\s?[A-Z]?)(?!\d)"
    r"|(?:france travail|p[ôo]le emploi|\bFT\b)\s*[:=(]\s*(\d{8,11})(?!\d)",
    re.I,
)
ORDER_REFERENCE = re.compile(r"commande|r[ée]f|facture|devis", re.I)
ADMIN_USER_ID = re.compile(r"/admin/users/user/(\d+)")

STREET = (
    r"(?:rue|avenue|av\.?|boulevard|bd|bld|place|impasse|all[ée]es?|chemin|route|cours|quai|square|passage"
    r"|r[ée]sidence|lotissement|villa|sentier|esplanade|mail|faubourg|mont[ée]e|cit[ée]|hameau)"
)
ADDRESS = re.compile(
    r"(?:(?i:appt?\.?|appartement|b[âa]t(?:iment)?\.?|chez [^,\n]{2,30}|r[ée]sidence [^,\n]{2,30})\s?\w{0,4},?\s*)?"
    rf"\b\d{{1,4}}\s?(?:bis|ter|quater|[a-dA-D]\b)?,?\s+(?i:{STREET})\s[^\n,;()]{{2,45}}?"
    r"(?:(?:\s?[,\-–\n]\s?|\s)(?:[^\n,;()\d]{2,30},\s?)?\d{5}\s+[A-ZÀ-Ýa-zà-ÿ][\w'’\-]+"
    r"(?:[ \-](?:(?:sur|sous|en|lès|les|la|le|de|du|des)[ \-])?[A-ZÀ-Ý][\w'’\-]*){0,3}"
    r"|(?=[,;()\n.]|$|\s(?:et|mais|qui|car|depuis|à|a|est|ne)\s))"
)
POSTAL_ADDRESS_LINE = re.compile(r"adresse postale[^:\n]*:[ \u00a0]*([^\n]*\d{5}[^\n]*)$", re.I | re.M)
HOME_CLUE = re.compile(
    r"habit|domicil|demeur|r[ée]sid|log[ée]|chez (?:lui|elle|moi)"
    r"|adresse (?:postale|personnelle|du salari|de la salari)|mon adresse|h[ée]berg|d[ée]m[ée]nag|vit |inscri",
    re.I,
)
OFFICE_CLUE = re.compile(
    r"si[èe]ge|locaux|antenne|bureaux|agence|structure|[ée]tablissement|entreprise|association|foyer|ccas|chrs"
    r"|mission locale|dep[ôo]t|atelier|nous (?:on )?(?:est|sommes)",
    re.I,
)

CAPITALISED = r"[A-ZÀ-ÖØ-Þ][\w'’\-]*[\w]|[A-ZÀ-ÖØ-Þ]\.?(?![\w])"
PARTICLE = r"(?:de la|de|du|des|la|le|da|dos|do|van der|van den|van|von|ben|bint|el|al|d['’](?=[A-ZÀ-Þ]))"
NAME = (
    rf"(?:(?:{PARTICLE})\s+)?(?:{CAPITALISED})"
    rf"(?:[ \u00a0]+(?:(?:{PARTICLE})[ \u00a0]*)?(?:{CAPITALISED})){{0,4}}"
)
FULL_NAME = re.compile(NAME)
TITLE = r"(?:monsieur|madame|mademoiselle|mme|mlle|melle|mr|mrs|m\.|m(?=\s[A-Z]))"
FEMALE_TITLE = re.compile(r"(?:madame|mademoiselle|mme|mlle|melle|mrs)\.?\s*$", re.I)
MALE_TITLE = re.compile(r"(?:monsieur|\bmr|\bm\.?)\s*$", re.I)
TITLE_JUST_BEFORE = re.compile(rf"(?i:{TITLE})\.?\s*$")
TITLED_NAME = re.compile(rf"\b(?i:{TITLE})\.?[ \u00a0]+({NAME})")
TITLED_LOWER_CASE_NAME = re.compile(
    r"\b(?i:monsieur|madame|mme|mlle|mr)\.?[ \u00a0]+([a-zà-ÿ][\w'’\-]{2,}(?:[ ][a-zà-ÿ][\w'’\-]{2,})?)"
)
LEADING_TITLE = re.compile(rf"\s*(?:(?:(?i:de|du|la|le|à)\s+)*(?i:{TITLE})\.?\s+)?")
FORM_LINE = re.compile(
    r"^[ \t>*\-•]*((?:nom|pr[ée]nom|noms?\s*(?:et|/|,)\s*pr[ée]noms?|pr[ée]noms?\s*(?:et|/|,)\s*noms?|nom complet"
    r"|titulaire|salari[ée]e?|candidate?|usag[eè]re?|b[ée]n[ée]ficiaire|demandeu(?:r|se)|prescripteur|employeur"
    r"|r[ée]f[ée]rente?|contact|interlocut\w+|utilisat\w+|personne)(?:[^:\n]{0,40}))\s*:[ \u00a0]*([^\n]{2,70})$",
    re.I | re.M,
)
NAME_AFTER_ROLE = re.compile(
    r"\b(?i:salari[ée]e?s?|candidate?s?|b[ée]n[ée]ficiaires?|usag[eè]re?s?|coll[èe]gues?|int[ée]rimaire|stagiaire"
    r"|jeune|nomm[ée]e?|appel[ée]e?|s['’]appelle|au nom de|pour|de|d['’]|avec|chez)[ \u00a0]*"
    rf"({NAME})"
)
CAPITALISED_PARTICLE = re.compile(r"(?<=[\w,] )(?:Le|La|De|Du|Da|Dos|El|Ben|Van|Von) $")
PARTICLES_JUST_BEFORE = re.compile(r"(?:\b(?:de la|de|du|des|la|le|da|dos|el|ben|van|von)\s+)+$", re.I)
ELISION = re.compile(r"(?:c|j|qu|n|s|m|t|lorsqu|puisqu)'")

JOB = (
    r"(?:direct(?:eur|rice)|cheff?e?|responsable|charg[ée]e? d|conseill[eè]re?|r[ée]f[ée]rente?|coordinat(?:eur|rice)"
    r"|coordo|encadrante?|assistante?|secr[ée]taire|comptable|g[ée]rante?|pr[ée]sidente?|trésori|inspect(?:eur|rice)"
    r"|formateur|formatrice|tut(?:eur|rice)|gestionnaire|accompagnat(?:eur|rice)|[ée]ducat(?:eur|rice)"
    r"|travailleu(?:r|se) social|agent d'accueil|\bcip\b|\bcisp\b|\bdrh\b|\brh\b|\bd\.?r\.?h\b|manager|permanente?"
    r"|coll[èe]gue|adjointe?|animat(?:eur|rice)|consultante?|juriste|standard|recruteu(?:r|se)|support)"
)
JOB_JUST_AFTER = re.compile(r"[,\-–|]?\s*" + JOB, re.I)
PROFESSIONAL_BEFORE = re.compile(
    rf"(?:{JOB}[^.\n]{{0,28}}|envoy[ée]e? par|sign[ée]e? par|de la part d[eu]|transmise? par|suivie? par"
    r"|orient[ée]e? par|accompagn[ée]e? par|re[çc]ue? par|prescripteur\s*:?|employeur\s*:?|remplac[ée]e? par"
    r"|administrat(?:eur|rice)[^.\n]{0,30}|\badmin\b|interlocut\w+[^.\n]{0,20}|demandez|contactez|vu avec|voir avec"
    r"|appel[ée]? avec|je suis|je soussign[ée]e?,?|ma coll[èe]gue|mon coll[èe]gue|remplace)\s*[:,(]?\s*"
    rf"(?:{TITLE}\.?\s*)?$",
    re.I,
)
PROFESSIONAL_AFTER = re.compile(
    rf"^\s*(?:[,(\-–|/]|\n)\s*(?:votre |notre |sa |son |le |la |l'|une? )?{JOB}"
    r"|^\s*(?:me remplace|m['’]assure|qui (?:le|la|les) suivait|recrute|nous a confirm"
    r"|(?:a|n['’]a pas|n['’]a|pourra|peut|doit)\s+(?:encore |ensuite |aussi |bien |m[êe]me )?"
    r"(?:valid|refus|r[ée]pondu|sign[ée]|confirm|invit|vous |envoy[ée] (?:votre|la|sa)|transmis|re[çc]ue? votre)"
    r"|demande une r[ée]initialisation"
    rf"|(?:est|=)\s*(?:la |le |une? |notre |votre |l['’])?{JOB}|d[ée]j[àa] admin)",
    re.I,
)
USER_BEFORE = re.compile(
    r"(?:\b(?:salari[ée]e?s?|candidate?s?|b[ée]n[ée]ficiaires?|usag[eè]re?s?|titulaire|int[ée]rimaire|stagiaire|jeune"
    r"|locataire|agent(?:e)? polyvalente?|ouvri[eè]re?)\b[^.\n:]{0,22}:?"
    r"|\b(?:pass|pass iae|agr[ée]ment|nir|diagnostic|dossier|fiche|fiche salari[ée]e?|embauche|contrat|cddi"
    r"|candidature|cv|suspension|prolongation|renouvellement|cl[ôo]ture|compte|num[ée]ro|recrutement|situation"
    r"|arriv[ée]e|d[ée]part|absence|arr[êe]t(?: de travail| maladie)?|licenciement|d[ée]mission|carte vitale"
    r"|inscription|profil|entretien)\b[^.\n:]{0,18}(?:\bde|\bd['’]|\bpour|\bau nom de|\bà|:)"
    r"|arr[êe]t (?:de travail|maladie)|accompagne|embauch(?:er|[ée]e?|ons)|recrut(?:er|[ée]e?|ons)|prolonger"
    r"|suspendre|re[çc]ois|suis pour|concernant|concerne|nomm[ée]e?|s['’]appelle|habite chez|m[èe]re de|p[èe]re de"
    rf"|fils|fille|fr[èe]re|s[œo]e?ur)\s*:?\s*[«\"(]?\s*(?:{TITLE}\.?\s*)?$",
    re.I,
)
USER_AFTER = re.compile(
    r"^\s*[»\")]?\s*(?:[,(|\-–;:]\s*)?"
    r"(?:(?:=|est|,)\s*(?:le |la |une? |notre |votre |l['’])?(?:salari|candidat|b[ée]n[ée]ficiaire|usag)"
    r"|n[ée]+(?:\(e\)|e)?s? (?:le|en|\d)|ddn|nir\b|pass\b|n° ?(?:pass|s[ée]cu)|num[ée]ro de s[ée]cu|habite"
    r"|\d{2}[/.\-]\d{2}[/.\-](?:19|20)|99999|a (?:commenc|quitt|d[ée]missionn|perdu|re[çc]u|postul|obtenu|trouv|besoin)"
    r"|n['’]a (?:pas|plus|jamais)|ne (?:peut|parvient|parle|re[çc]oit)|commence|travaill"
    r"|est (?:en arr[êe]t|arriv[ée]|sorti|absent|enceinte|inscrit|suivi|embauch|accompagn|malentendant)"
    r"|doit (?:signer|commencer|se )|souhaite)",
    re.I,
)
INSTITUTION_AFTER = re.compile(
    r"^\s*,?\s*(?:de|du|des|à|au|chez|pour)\s+(?:la |le |l['’]|notre |votre )?"
    r"(?:mission locale|france travail|p[ôo]le emploi|ccas|cias|cap emploi|plie|d[ée]partement|mairie|ddets|dreets"
    r"|spip|pjj|chrs|asp\b|support|conseil d[ée]partemental|maison de l['’]emploi)",
    re.I,
)
VERB = re.compile(r"^\s*(?:me |m['’])?(?:a|n['’]a|ne|pourra|peut|doit|commence|travaill\w*|souhaite|assure)\b", re.I)
CONTRACT_NEARBY = re.compile(r"\bcddi\b|\bpass\b|en insertion|salari[ée]e? en|contrat d'insertion", re.I)
USER_HEADING = re.compile(
    r"\b(?:salari[ée]|candidat|usager|b[ée]n[ée]ficiaire|titulaire|demandeur d'emploi|personne)", re.I
)
PROFESSIONAL_HEADING = re.compile(
    r"^l['’]employeur atteste|\b(?:employeur|prescripteur|structure|orienteur|r[ée]f[ée]rent|conseiller|attest"
    r"|signataire|demande faite par|d[ée]pos[ée]e? par|recruteur|votre contact)",
    re.I,
)
ORGANISATION_WORD = re.compile(
    r"(?:\b(?:association|asso|ass\.|foyer|fondation|r[ée]sidence|centre|maison|[ée]cole|lyc[ée]e|coll[èe]ge|clinique"
    r"|h[ôo]pital|ehpad|atelier|ateliers|chantier|chantiers|soci[ée]t[ée]|sarl|sas|scop|entreprise|groupe|r[ée]gie"
    r"|r[ée]gie de quartier|ccas|cias|mission locale|ville de|ville d['’]|mairie|agence|cap emploi|espace|jardins?"
    r"|garage|menuiserie|restaurant|france travail|p[ôo]le emploi|ddets|plie|commune|secteur|site|antenne|gare"
    rf"|quartier|stade|salle|parc|pont|villa|{STREET}))[ \u00a0]+(?:(?:de|du|des|la|le|les|d['’]|l['’])\s*)*$",
    re.I,
)
TOWN_CLUE = re.compile(
    r"(?:\b(?:à|a|de|sur|vers|vs|en|au|pour|quitt\w+|ville|commune|naissance|né|née)\s*:?\s*|\d{5}\s+)$", re.I
)
CLOSING = re.compile(
    r"(?:cordialement|cdt|cdlt|salutations|merci|bien [àa] vous"
    r"|bonne (?:journ[ée]e|semaine|soir[ée]e|r[ée]ception|fin)|sinc[èe]res|respectueu|remerciements|[àa] bient[ôo]t"
    r"|bon courage)",
    re.I,
)
CLOSING_JUST_BEFORE = re.compile(r"(?:cordialement|cdlt?|cdt|salutations)\s*[,.\-]?\s*$", re.I)
GREETING_JUST_BEFORE = re.compile(rf"(?:bonjour|bonsoir|merci|coucou|hello)\s*,?\s*(?:{TITLE}\.?\s*)?$", re.I)
SUPPORT_GREETING = re.compile(rf"\s*(?:bonjour|bonsoir|re-?bonjour|ch[eè]re?)\s*(?:(?i:{TITLE})\.?\s*)?$", re.I)
SENT_BY = re.compile(rf"\bpar\s+(?:{TITLE}\.?\s*)?$", re.I)
MAIL_HEADER = re.compile(r"\s*>*\s*(?:de|à|a|cc|from|to|envoyé par)\s*:", re.I)

SWITCHBOARD_CLUE = re.compile(r"standard|accueil|fax|secr[ée]tariat|permanence|bureau|ligne directe", re.I)
USER_PHONE_CLUE = re.compile(
    r"(?:sa|son|ses|leur)\s+(?:num|t[ée]l|port)|joindre (?:la|le) salari|candidat|salari[ée]", re.I
)
OWN_PHONE_CLUE = re.compile(r"\bmon (?:num|t[ée]l|port|06)", re.I)

NOT_NAMES = frozenset(
    (
        "bonjour bonsoir merci cordialement madame monsieur nom prenom oui non le la les un une je il elle nous vous de "
        "du des en pour avec dans sur par pas est et ou mais donc ce cette mon ma mes notre nos votre vos son sa ses "
        "pass iae nir siae sans suite lien objet date adresse telephone tel mail email courriel cv rqth cdd cdi cddi "
        "ccas ddets fiche compte demande statut motif support plateforme inclusion emplois france travail cap emploi "
        "pole mission locale salarie salariee candidat candidate employeur prescripteur titulaire beneficiaire usager "
        "envoye iphone re tr fw fwd ok bjr asp aci ei etti ai geiq quand comme si voici voir verifie trouve suite aucun "
        "aucune equipe l'equipe mme mlle mr dr me hier demain lundi mardi mercredi jeudi vendredi samedi dimanche "
        "janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre siret siren urgent rdv "
        "plie cip dt rh drh bilan attestation contrat numero identifiant erreur bug dora pix"
    ).split()
)
PARTICLES = frozenset("de du des la le les da dos do van der den von ben bint el al".split())
