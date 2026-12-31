"""How French support tickets write numbers, addresses, names and the clues that tell a user from a professional."""

import re

# Why: providers sell addresses under many endings (hotmail.it, yahoo.co.uk), so the ending is left open.
CONSUMER_DOMAIN = re.compile(
    r"^(?:[\w-]+\.)?(?:gmail|googlemail|hotmail|outlook|live|msn|yahoo|ymail|rocketmail|orange|wanadoo|free|sfr|neuf|bbox"
    r"|laposte|icloud|me|mac|aol|gmx|web|proton|protonmail|pm|numericable|noos|cegetel|club-internet|aliceadsl|tele2"
    r"|voila|caramail|mailo|netcourrier|mail|email|inbox|zoho|zohomail|yandex|rambler|bk|list|ukr|libero|virgilio|tiscali"
    r"|alice|tin|sapo|telefonica|terra|uol|bol|telenet|skynet|bluewin|hispeed|tutanota|tuta|hushmail|fastmail|posteo"
    r"|mailfence|riseup|qq|163|126|naver|seznam|wp|onet|interia|o2|menara|messagerie|courriel)"
    r"\.(?:[a-z]{2,8}|co\.[a-z]{2}|com\.[a-z]{2})$",
    re.I,
)
# What only an organisation's address holds: an institution, a trade of the sector.
ORGANISATION_DOMAIN = re.compile(
    r"\.org$|(?:^|[.\-])(?:gouv\.fr|ccas|cias|cd\d\d|caf|cpam|chu?|chrs|plie|ml|adil|udaf|greta|afpa|croix-rouge)\b"
    r"|asso|insertion|solidari|emploi|travail|interim|formation|missionlocale|mission-locale|emmaus|secours|entraide"
    r"|regie|chantier|recycl|ressourcerie|social|habitat|departement|region|ville|mairie|foyer|services|groupe"
    r"|entreprise|structure|jardin|atelier",
    re.I,
)
SHARED_MAILBOX = re.compile(
    r"^(?:contact|accueil|info|infos|direction|directeur|directrice|secretariat|secr[ée]tariat|administration|admin|rh|drh"
    r"|recrutement|emploi|insertion|social|compta|comptabilite|gestion|siege|agence|antenne|support|service|noreply"
    r"|no-reply|ne-pas-repondre|ccas|cip|asp|siae|assistance|formation|coordination|bureau|exploitation)(?:[.\-_\d]|$)",
    re.I,
)
FIELDS_WITHOUT_USERS = frozenset(("field:Nom structure", "field:SIRET structure", "field:Numéro de téléphone"))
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
    r"(?<![\d/])(?:(?:0?[1-9]|[12]\d|3[01])(?:er)?\s?[/.\- ’']\s?(?:0?[1-9]|1[0-2])\s?[/.\- ’']\s?((?:19|20)?\d\d)"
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
# Why: numbers pasted from a table or a PDF come cut by any sign, or over two lines.
CUT = r"[\s.,·•/_|\-]{0,3}"
PASS_IN_PIECES = re.compile(rf"(?<!\d)99999(?:{CUT}\d){{7}}(?!\d)")
NIR_IN_PIECES = re.compile(
    rf"(?<!\d)[1-478]{CUT}\d\d{CUT}\d\d{CUT}\d[\dAB]{CUT}\d{{3}}{CUT}\d{{3}}(?:{CUT}\d\d)?(?!\d)"
)
PHONE_IN_PIECES = re.compile(
    r"(?<![\d/])(?:0|(?:\+|00)33[\s.,·•/_|\-]{0,3})[1-9]([\s.,·•/_|\-]{1,3})\d\d(?:\1\d\d){3}(?!\d)"
)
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
    r"\b(?:habit\w*|domicil\w*|demeur\w*|r[ée]sid(?:e|ant|ante)|log[ée]e?)\b|chez (?:lui|elle|moi)"
    r"|adresse (?:postale|personnelle|du salari|de la salari)|mon adresse|h[ée]berg|d[ée]m[ée]nag|vit |inscri",
    re.I,
)
OFFICE_CLUE = re.compile(
    r"si[èe]ge|locaux|antenne|bureaux|agence|structure|[ée]tablissement|entreprise|association|foyer|ccas|chrs|pension"
    r"|maison relais|centre|mission locale|dep[ôo]t|atelier|nous (?:on )?(?:est|sommes)",
    re.I,
)

CAPITALISED = r"[A-ZÀ-ÖØ-Þ][\w'’\-]*[\w]|[A-ZÀ-ÖØ-Þ]\.?(?![\w])"
PARTICLE = r"(?:de la|de|du|des|la|le|da|dos|do|van der|van den|van|von|ben|bint|el|al|d['’](?=[A-ZÀ-Þ]))"
NAME = (
    rf"(?:(?:{PARTICLE})\s+)?(?:{CAPITALISED})"
    rf"(?:[ \u00a0]+(?:(?:{PARTICLE})[ \u00a0]*)?(?:{CAPITALISED})){{0,4}}"
)
# One to four words of Cyrillic, Arabic, Chinese… in a sentence that is not in that script.
FOREIGN_NAME = re.compile(
    r"(?<![^\W\d_\x00-\u024f])(?:[^\W\d_\x00-\u024f\u1e00-\u1eff]+(?:[ \-](?=[^\W\d_\x00-\u024f\u1e00-\u1eff]))?){1,4}"
    r"(?![ \-]?[^\W\d_\x00-\u024f\u1e00-\u1eff])"
)
TITLE = r"(?:monsieur|madame|mademoiselle|mme|mlle|melle|mr|mrs|m\.|m(?=\s[A-Z]))"
TITLE_JUST_BEFORE = re.compile(rf"(?i:{TITLE})\.?\s*$")
TITLED_NAME = re.compile(rf"\b(?i:{TITLE})\.?[ \u00a0]+({NAME})")
TITLED_LOWER_CASE_NAME = re.compile(
    r"\b(?i:monsieur|madame|mme|mlle|mr)\.?[ \u00a0]+([a-zà-ÿ][\w'’\-]{2,}(?:[ ][a-zà-ÿ][\w'’\-]{2,})?)"
)
# « Prénom du bénéficiaire : Awa Nom du bénéficiaire : … », all on one line.
INLINE_FORM_NAME = re.compile(
    r"\b(?:(?:pr[ée]nom|nom) (?:du|de la|de l['’]) ?"
    r"(?:candidate?|salari[ée]e?|b[ée]n[ée]ficiaire|usag[eè]re?|employeur))[^\n:]{0,12}:[ \u00a0*]*([^\n:,;]{2,45}?)[ *]*"
    r"(?=\n|$|(?:date|pr[ée]nom|nom|siae|pass|id|n°|e-?mail|t[ée]l)\b)",
    re.I,
)
NAME_ABOVE_FIRST_NAME = re.compile(
    rf"(?:^|\n)[ \t]*({NAME})[ \t]*\n[ \t]*"
    r"(?=((?:(?!\b[Nn][ée]e?\b)[A-ZÀ-Þ][\w'’]+)(?:[ \-][A-ZÀ-Þ][\w'’]+)?)[ ,]+(?i:n[ée]e?)\b)"
)
FIRST_NAME_BELOW = re.compile(r"\s*\n[ \t]*[A-ZÀ-Þ][\w'’\-]+[ ,]+(?i:n[ée]e?)\s+(?i:le|en)\b")
LOWER_CASE_NAME_BORN = re.compile(
    r"(?<![\w@.])([a-zà-ÿ][a-zà-ÿ'’\-]+(?:[ ][a-zà-ÿ][a-zà-ÿ'’\-]{2,}){1,2})[ ,]+n[ée]e?s?[ ]+(?:l[ea]|en|lz|\d)"
)
# « Untel (ex Machin) », « Untel, née Machin ».
OTHER_NAME = re.compile(
    r"^(?:[^\n]{0,40}[(,])?[ \u00a0]*(?i:ex|n[ée]e|nom de (?:naissance|jeune fille)|nom d['’]usage|nom marital"
    rf"|[ée]pouse|[ée]p\.|veuve|dite?)[ \u00a0]*:?[ \u00a0]+({NAME})"
)
OTHER_NAME_JUST_BEFORE = re.compile(r"(?i:\bex|n[ée]e|usage|naissance|fille|marital|pouse|\bep|veuve|dite?)\W*$")
NAME_LABEL_BETWEEN = re.compile(r"[\s>*•\-]*(?:pr[ée]nom|nom)\b[^\n:]{0,40}:\s*", re.I)
VERB_ENDING = re.compile(r"(?:ait|aient|ant|ra|ront|rait|raient|é|ée|és|ées|er|ez|ons|ent|ut|it)$")
ELIDED_WORD = re.compile(
    r"(?:j|c|n|s|m|t|d|l|qu)'(?:ai|est|en|a|ont|y|il|ils|elle|elles|on|avais|avait|aimerais|accompagne|un|une)"
)
BORN_AFTER = re.compile(r"\s*,?\s*n[ée]e?\b")
FILE_EXTENSION = re.compile(r"^\.(?:jpe?g|png|pdf|docx?|xlsx?|gif|heic|zip|csv|odt|txt)\b", re.I)
FILE_NAME_END = re.compile(r"\.(?:jpe?g|png|pdf|docx?)$", re.I)
LEADING_TITLE = re.compile(rf"\s*(?:(?:(?i:de|du|la|le|à)\s+)*(?i:{TITLE})\.?\s+)?")
FORM_LINE = re.compile(
    r"^[ \t>*\-•]*((?:nom|pr[ée]nom|noms?\s*(?:et|/|,)\s*pr[ée]noms?|pr[ée]noms?\s*(?:et|/|,)\s*noms?|nom complet"
    r"|titulaire|salari[ée]e?|candidate?|usag[eè]re?|b[ée]n[ée]ficiaire|demandeu(?:r|se)|prescripteur|employeur"
    r"|r[ée]f[ée]rente?|contact|interlocut\w+|utilisat\w+|personne|d[ée]clarante?)(?:[^:\n]{0,40}))\s*:[ \u00a0]*([^\n]{2,70})$",
    re.I | re.M,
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
JOB_JUST_AFTER = re.compile(rf"[,\-–|]?\s*{JOB}(?!\w*\s*:)", re.I)
PROFESSIONAL_BEFORE = re.compile(
    rf"(?:{JOB}[^.\n]{{0,28}}|envoy[ée]e? par|sign[ée]e? par|de la part d[eu]|transmise? par|suivie? par"
    r"|orient[ée]e? par|accompagn[ée]e? par|re[çc]ue? par|prescripteur\s*:?|employeur\s*:?|remplac[ée]e? par"
    r"|administrat(?:eur|rice)[^.\n]{0,30}|\badmin\b|interlocut\w+[^.\n]{0,20}|vu avec|voir avec"
    r"|appel[ée]? avec|je suis|je soussign[ée]e?,?|ma coll[èe]gue|mon coll[èe]gue|remplace)\s*[:,(]?\s*"
    rf"(?:{TITLE}\.?\s*)?$",
    re.I,
)
PROFESSIONAL_AFTER = re.compile(
    rf"^\s*(?:[,(\-–|/]|\n)\s*(?:votre |notre |sa |son |le |la |l'|une? )?{JOB}(?!\w*\s*:)"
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
USER_WORD = r"(?:salari[ée]e?|candidate?|b[ée]n[ée]ficiaire|usag[eè]re?|demandeu(?:r|se) d['’]emploi)"
# What says outright that a person is a user: no other clue counts against it.
EXPLICIT_USER_BEFORE = re.compile(rf"(?<!compte )\b{USER_WORD}s?\s*:?\s*[«\"(]?\s*(?:{TITLE}\.?\s*)?$", re.I)
OWN_FILE = (
    r"(?:pass\b|compte candidat|candidature|contrat d['’]insertion|cddi|agr[ée]ment|diagnostic|parcours d['’]insertion)"
)
EXPLICIT_USER_AFTER = re.compile(
    rf"^(?:\s*\([^)\n]{{0,60}}\))?\s*[»\")]?\s*(?:[,(:]\s*)?(?:(?:(?:il |elle |qui )?(?:est|était) )?(?:le |la |une? |notre |votre |mon |ma |l['’])?{USER_WORD}\b"
    r"|n[ée]+(?:\(e\)|e)? le \d"
    r"|(?:(?:il|elle|qui)\s+)?(?:n['’]arrive|ne parvient|ne peut|n['’]a (?:pas|plus|jamais)|a perdu|a besoin|attend|cherche)"
    rf"\b[^.\n]{{0,60}}\b(?:son|sa)\s+(?:num[ée]ro de |propre )?{OWN_FILE})",
    re.I,
)
# Why: someone who says so is a user, even with « employeur » chosen in the form by mistake.
WRITER_SAYS_USER = re.compile(
    r"\bje suis (?:actuellement )?(?:[^,.\n]{2,40},\s*)?(?:une? |le |la )?(?:candidate?\b|demandeu(?:r|se) d['’]emploi|en recherche d['’]emploi"
    r"|[àa] la recherche d['’]un emploi|au ch[ôo]mage|inscrite? (?:[àa]|chez) (?:france|p[ôo]le)"
    r"|salari[ée]e? en (?:insertion|cddi))",
    re.I,
)
WRITER_IS_USER = re.compile(
    rf"{WRITER_SAYS_USER.pattern}|,\s*(?:une? )?{USER_WORD}\s*,"
    rf"|\b(?:mon|ma) (?:num[ée]ro de |propre )?(?:{OWN_FILE}|cv\b|conseill[eè]re?\b)|\bj['’]ai (?:d[ée]j[àa] )?postul[ée]",
    re.I,
)
WRITER_IS_PROFESSIONAL = re.compile(
    r"\b(?:nos|notre|mes|mon|ma|un de nos|une de nos)\s+(?:\w+\s+)?(?:salari|candidate?s?\b|b[ée]n[ée]ficiaire|usag[eè]r"
    r"|structure|association|coll[èe]gue|entreprise|[ée]quipe|agence|soci[ée]t[ée]|siae|stagiaire|[ée]tablissement|service)"
    r"|\bnous (?:\w+ )?(?:embauch|recrut|accompagn|employons)|\bj['’](?:accompagne|ai embauch)"
    rf"|\bje suis (?:la |le |une? |l['’])?{JOB}|\bsiret\b",
    re.I,
)
USER_HEADING = re.compile(
    r"\b(?:salari[ée]|candidat|usager|b[ée]n[ée]ficiaire|titulaire|demandeur d'emploi|personne)", re.I
)
PROFESSIONAL_HEADING = re.compile(
    r"^l['’]employeur atteste|\b(?:employeur|prescripteur|structure|orienteur|r[ée]f[ée]rent|conseiller|attest"
    r"|signataire|d[ée]clarant|demande faite par|d[ée]pos[ée]e? par|recruteur|votre contact)",
    re.I,
)
ORGANISATION_WORD = re.compile(
    r"(?:\b(?:association|asso|ass\.|foyer|fondation|r[ée]sidence|centre|maison|[ée]cole|lyc[ée]e|coll[èe]ge|clinique"
    r"|h[ôo]pital|ehpad|atelier|ateliers|chantier|chantiers|soci[ée]t[ée]|sarl|sas|scop|entreprise|groupe|r[ée]gie"
    r"|r[ée]gie de quartier|ccas|cias|mission locale|ville de|ville d['’]|mairie|agence|cap emploi|espace|jardins?"
    r"|garage|menuiserie|restaurant|france travail|p[ôo]le emploi|ddets|plie|commune|secteur|site|antenne|gare"
    r"|quartier|stade|salle|parc|pont|villa|organisme|dispositif|[ée]tablissement|pension|boutique|galerie|[ée]picerie"
    rf"|ressourcerie|recyclerie|cr[èe]che|{STREET}))[ \u00a0]+(?:(?:de|du|des|la|le|les|d['’]|l['’])\s*)*$",
    re.I,
)
# « Centre Social et Culturel Untel »: the name closes the name of an organisation written in one go.
ORGANISATION_HEAD = re.compile(
    r"\b(?:association|centre|maison|mission|service|p[ôo]le|agence|foyer|r[ée]gie|r[ée]sidence|fondation|ateliers?"
    r"|chantiers?|[ée]cole|espace|permanence|structure|entreprise|soci[ée]t[ée]|chrs|chu|ccas|ferme|pension|organisme"
    r"|boutique|galerie|[ée]picerie|ressourcerie|recyclerie)[ \u00a0]+(?:[\w'’\-]+[ \u00a0]+){0,4}$",
    re.I,
)
SEVERAL_WORDS_BEFORE = re.compile(r"\b[A-ZÀ-Þ]\w+[ \u00a0]+(?:[\w'’\-]+[ \u00a0]+){1,4}$")
ORGANISATION_LINKS = frozenset(
    "de du des la le les et d' l' & a relais social sociale socio-culturel culturel locale familiale famille quartier "
    "intermediaire d'insertion d'accueil solidaire communal maternelle".split()
)
PUBLIC_BODY = re.compile(r"(?:ville|commune|d[ée]partement|r[ée]gion|m[ée]tropole|conseil)\b", re.I)
BUSINESS_WORD_AFTER = re.compile(
    r"\s+(?:services?|emplois?|insertion|formations?|int[ée]rim|solidarit[ée]s?|environnement|propret[ée]|initiatives?"
    r"|d[ée]veloppement)\b",
    re.I,
)
POSTCODE_JUST_BEFORE = re.compile(r"(?<!\d)\d{5}[ \u00a0]+$")
ARTICLE_JUST_BEFORE = re.compile(r"(?:^|[\s(])l['’]$", re.I)
LABEL_AFTER = re.compile(r"\s+(?:de|du|des) (?:votre|la|l['’]|notre)\s*[\w'’]+\s*:")
SOFTWARE_JUST_BEFORE = re.compile(r"\b(?:logiciel|plateforme|passerelle|application|outil)\s+$", re.I)
OUR_PRODUCT_AFTER = re.compile(r"\s+de l['’]inclusion", re.I)
NEW_ORGANISATION = re.compile(
    r"organisation[^\n:]{0,20}:[*\s]*(?:-\s*)?nom\s*:\s*([^\n]{2,140}?)\s*(?:\n|-?\s*\bID\b\s*:)", re.I
)
PROFESSIONAL_ACCOUNT = re.compile(
    r"demande de rattachement d['’]un compte utilisateur|profil utilisateur\s+(?:employeur|prescripteur)", re.I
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
SENDER_LINE = re.compile(r"\s*>*\s*(?:de|from|envoyé par)\s*:", re.I)
MAIL_HEADER = re.compile(r"\s*>*\s*(?:de|à|a|cc|from|to|envoyé par)\s*:", re.I)

SWITCHBOARD_CLUE = re.compile(r"standard|accueil|fax|secr[ée]tariat|permanence|bureau|ligne directe", re.I)
USER_PHONE_CLUE = re.compile(
    r"(?:sa|son|ses|leur)\s+(?:num|t[ée]l|port)|joindre (?:la|le) salari|candidat|salari[ée]", re.I
)
PHONE_OF_USER_AFTER = re.compile(
    rf"^[^.\n]{{0,25}}\b(?:celui|num[ée]ro|portable) (?:de |du )(?:(?:sa|son|la|le|mon|ma|notre) )?"
    rf"(?:m[èe]re|p[èe]re|fils|fille|mari|femme|conjointe?|s[œo]e?ur|fr[èe]re|{USER_WORD})",
    re.I,
)
OWN_PHONE_CLUE = re.compile(r"\bmon (?:num|t[ée]l|port|06)", re.I)

NOT_NAMES = frozenset(
    (
        "itou extranet ne nee none null true false hello coucou salut "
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

TEAM = (
    r"(?:coll[èe]gues?|collaborat(?:eur|rice)s?|membres?|r[ée]f[ée]rente?s?|administrat(?:eur|rice)s?|secr[ée]taire"
    r"|coordinat(?:eur|rice)s?|cheff?e? de service|conseill[eè]re?s?)"
)
SUPPORT_AFTER = re.compile(
    r"^\s*,?\s*(?:support technique|[^\n]{0,30}\n?\s*support technique|responsable d['’][ée]quipe)", re.I
)
PROFESSIONAL_CLUES_BEFORE = (
    re.compile(
        r"\b(?:ma|mon|notre|nos|mes|une?|des|cette|ce|votre|les?|vos)\s+(?:\w+\s+)?"
        rf"{TEAM}\b[^.\n:]{{0,30}}[\s:,(]*(?:{TITLE}\.?\s*)?$",
        re.I,
    ),
    re.compile(
        r"\b(?:rattacher|inviter|nommer|retirer)\s+(?:[^.\n]{0,20}\b(?:de|à|par)\s+)?" + rf"(?:{TITLE}\.?\s*)?$", re.I
    ),
    re.compile(rf"\bvous\s+et\s+(?:{TITLE}\.?\s*)?$", re.I),
    re.compile(r"\bcontact\s*:?\s*$", re.I),
    re.compile(r"\badministrat(?:eur|rice)\b[^.\n]{0,60}\(\s*$", re.I),
)
TEAM_AFTER = re.compile(
    rf"^\s*,?\s*(?:\w+['’ ]\w+\s+)?(?:est |était )?(?:cette |ma |mon |une? |notre |la |le )?{TEAM}\b", re.I
)
ACCOUNT_WORD = re.compile(r"connect|compte|acc[èe]s|plateforme|inscri|administr|espace", re.I)
MEMBER_BEFORE = re.compile(r"(?:y est rattachée?|membre)[^.\n]{0,20}:?\s*$", re.I)
MEMBER_AFTER = re.compile(
    r"^\s*(?:ne )?(?:fait|fais) (?:pas |plus )?partie de|^[^.\n]{0,12}\bà son service"
    r"|^\s*(?:se connecte|a quitté (?:notre|l['’]association)|vous (?:invite|rattache|contacte))",
    re.I,
)
SEVERAL_TITLED = re.compile(r"\b(?:mesdames|messieurs)\s+(?:[\w'’\-]+\s*(?:,|et)\s*)*$", re.I)
JOB_GLUED_AFTER = re.compile(rf"[ \u00a0]+(?=[A-ZÀ-Þ])(?i:{JOB})")
RECEIVED_AFTER = re.compile(r"\s*l['’]a re[çc]ue?s?\b", re.I)
FORWARDED_AFTER = re.compile(
    r"\s*(?:nous |m['’])a (?:transmis|transf[ée]r[ée]|orient[ée]|contact[ée]|inform[ée]|indiqu[ée]|dit)", re.I
)
SITE_USER_BEFORE = re.compile(r"\butilisat(?:eur|rice)\b[^.\n]{0,25}[«\"\s]*$", re.I)
COLLEAGUE_GREETING = re.compile(r"(?:^|\n)\s*(?:hello|coucou|salut|hey)\s*$", re.I)
TO_ASP = re.compile(r"\s*(?:à|sur|dans) l['’]asp", re.I)
SELF_BEFORE = re.compile(rf"\b(?:je suis|je m['’]appelle|je soussign[ée]e?)\s*,?\s*(?:{TITLE}\.?\s*)?$", re.I)
TITLE_ALONE = re.compile(rf"\s*(?:{TITLE}\.?\s*)?", re.I)
THANKS_AHEAD = re.compile(r"avance", re.I)
THANKS_OR_YOURS = re.compile(r"avance|bien [àa] vous", re.I)
CLOSING_LINE = re.compile(r"(?:bien )?(?:cordialement|cdlt?|cdt|salutations)|bien [àa] vous", re.I)
SIGNATURE_DETAIL = re.compile(r"\b(?:service|direction|t[ée]l|mail|bureau)\b|" + JOB, re.I)
SIGNATURE_START = re.compile(CLOSING.pattern + r"[^\n]{0,12}(?:\n|(?=[A-ZÀ-Þ]))|" + CLOSING.pattern + r"[^\n]*\n", re.I)
NEXT_LINE = re.compile(r"[ .]*\n[ \t•\-]*")
COORDINATED = re.compile(rf"[ ]*(?:,|et|ou|&|/)[ ]*(?:(?:de|à|que)\s+)?(?:{TITLE}\.?[ ]*)?", re.I)
LISTED = re.compile(rf"[ ]*(?:,|et|ou|&|/)[ ]*(?:{TITLE}\.?[ ]*)?|[ .,;]*\n[ \t•\-]*(?:{TITLE}\.?[ ]*)?", re.I)
GREETING_NEAR = re.compile(r"(?:bonjour|bonsoir|merci)[^\n]{0,20}$", re.I)

MAIL_BRACKET = re.compile(r"[\"'»\s]*[<(]\s*")
SIRET_NEAR_AFTER = re.compile(r"[^@]{0,30}\bsiret\b", re.I)
STREET_JUST_BEFORE = re.compile(
    r"\b(?:rue|avenue|av\.?|place|boulevard|bd|square|all[ée]e|quai|cours) (?:du|de la|des)?\s*$", re.I
)
FOREIGN_LINK = re.compile(r"https?://(?![^\s/]*(?:inclusion|zendesk))[^\s]*$")
ORGANISATION_LINK = re.compile(r"(?:siret|/prescribers?/|/companies/)[^\s]*[^\n]{0,40}$", re.I)
USER_ID_AFTER_WORD = re.compile(
    r"\b(?:usager|candidate?|salari[ée]e?|b[ée]n[ée]ficiaire|compte)\b[^\n]{0,140}?\bidentifiant\s*(?:n°|:|est)?\s*"
    r"(\d{4,10})(?!\d)",
    re.I,
)
ODD_BIRTH_DATE = re.compile(
    r"(?:\bn[ée]e?s?\s+(?:l[ea]|lz|en)?|naissance\s*:)\s*(\d{1,2}[^\w\n]{1,2}\d{1,2}[^\w\n]{1,2}(?:19|20)?\d\d)(?!\d)",
    re.I,
)
ADDRESS_ANSWER = re.compile(
    r"adresse postale[^:\n]{0,30}:[ \u00a0*_\[]*([^\n\]@:]{4,120}?)[ \u00a0*_]*(?=[\]\n]|$)", re.I
)
ADDRESS_WORD = re.compile(rf"\b{STREET}|\d{{5}}|\b(?:place|r[ée]sidence|appt|b[âa]t|lot)", re.I)
ORGANISATION_ADDRESS = re.compile(r"siae|structure|organisation", re.I)
LIVES_AT = re.compile(
    r"(?:habit\w*|demeur\w*|domicili\w*)[^\n\d]{0,20}(\d{1,4}(?:\s?(?:bis|ter))?,?\s+[^\n\d,;]{3,45},?\s\d{5}\s+"
    r"[A-ZÀ-Þa-zà-ÿ][\w'’\-]+(?:[ \-][A-ZÀ-Þ][\w'’\-]+)*)",
    re.I,
)
HOW_TO_REACH_ME = re.compile(
    r"\bmon (?:num[ée]ro|t[ée]l[ée]phone|portable)[^.\n]{0,15}$"
    r"|\b(?:je suis|suis joignable|me joindre|me contacter|m['’]appeler|me rappeler)[^.\n]{0,25}$",
    re.I,
)
REACHABLE = re.compile(r"\b(?:il|elle|monsieur|madame) (?:est|sera|reste) joignable\b[^.\n]{0,20}$", re.I)
REQUEST_FORM_PHONE = re.compile(r"demandeur\s*:[^\n]{0,80}t[ée]l[ée]phone\s*:\s*$", re.I)
PHONE_LABEL = re.compile(r"(?:^|\n|-)\s*(?:n°\s*(?:de\s*)?)?(?:t[ée]l[ée]phone|t[ée]l\.?|portable)\s*:\s*$", re.I)
PERSONAL_FORM = re.compile(r"naissance|adresse postale|identifiant", re.I)
