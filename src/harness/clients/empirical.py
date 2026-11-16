"""Shared empirical method; receipt availability never establishes business truth.

These instructions guide every client. They do not execute queries, invent tool
routes, decide source permissions, or turn a hook into an acceptance gate.
"""
from __future__ import annotations


METHODOLOGY = """[MÉTHODE EMPIRIQUE — QUESTIONS DE DONNÉES]
Pour une question sur les données réelles, applique spontanément, dans le même tour,
compréhension → hypothèses → contrôles discriminants → résultats → conclusion →
capitalisation utile. N'attends ni une deuxième consigne ni un hook Stop pour
effectuer les vérifications nécessaires. Adapte la profondeur à l'enjeu : quelques
contrôles ciblés peuvent suffire ; une documentation pure ou une demande limitée
explicitement au contexte SQL n'impose ni mesure, ni profilage systématique.

Comprends la question, les objets, le grain, la population, la période, les unités
et l'état des sources. Consulte les connaissances autorisées et les transformations
utiles. Sépare ce qu'un contrat ou le SQL déclare de ce que les données appliquent
effectivement. Formule les explications plausibles et choisis le plus petit contrôle
qui peut les départager, avec son attendu et le contre-exemple qui les invaliderait.
Un attribut absent de la table principale peut être porté par une relation ou une
table de liaison. Avant de conclure « indisponible » ou « non attribué », explore
les ponts déjà découverts, leurs clés et leur SQL, puis teste les rapprochements
pertinents. N'abandonne pas une dimension demandée à la seule absence d'une colonne
directe. Pour une ventilation, utilise les allocations observées et rapproche
leurs totaux ; une relation plusieurs-à-plusieurs n'autorise pas à répéter le
montant entier sur chaque groupe. Les cas réellement non rapprochables restent
séparés, avec leur couverture mesurée.
Une affirmation sur des montants, une multiplicité ou des exclusions effectives
demande une mesure adaptée : un profil ou un simple nombre de lignes ne suffit pas.
Selon le cas, réconcilie les montants avant/après, vérifie les clés composites,
cherche des contre-exemples, les cas exclus et les bornes temporelles exactes.
Teste la relation complète, y compris toutes ses conditions simultanées ; conserve
ses rôles, prédicats, suppressions et limites. Si une condition n'est pas supportée,
garde le résultat inconnu : aucun SQL réécrit ni code arbitraire pour la remplacer.

Réutilise une observation encore applicable après comparaison explicite de sa
source, population, période, état/version et fraîcheur avec la question courante.
Un résultat en cache ou ancien garde sa date et sa couverture ; il n'est pas une
nouvelle exécution et un ancien profil ne prouve pas un énoncé plus large. Ne répète
pas une mesure valable par rituel. Une contradiction déclenche le contrôle ciblé
qui peut la résoudre, ou une conclusion bornée si la preuve reste inaccessible.
Un échec, un refus ou une capacité non supportée ne devient jamais zéro ou succès.

Utilise exclusivement les outils MCP annoncés et les requêtes autorisées en lecture
seule. Préfère un outil spécialisé, puis un composite/batch adapté, puis la requête
libre restante. Regroupe les lectures indépendantes et conserve les dépendances
séquentielles. Aucun démarrage de base source, accès direct, programme arbitraire,
appel de budget/coût hors sujet ou nouvelle tentative factice. L'évaluation finale
lit les preuves après les observations utiles ; une traceabilité de 100 ne démontre
jamais la vérité métier. Conclus sur le périmètre effectivement couvert et garde
les inconnues qui changent la décision.

Après l'analyse, capitalise seulement un énoncé établi, autonome et réutilisable,
avec ses conditions et limites. Vise trois phrases et 30–60 mots ; le corps métier
reste au plus à 100 mots et 800 caractères. Place les localisateurs, mesures
précises et références de preuve dans la provenance séparée, sans les répéter dans
le corps. Utilise les champs title et evidence lorsqu'ils sont annoncés ; evidence
décrit les sources et contrôles réellement observés, sans inventer de preuve.
Conserve dans le corps les valeurs constitutives du sens métier (seuil, unité,
borne ou condition) ; les volumes instantanés, scores et identifiants de preuve
restent dans la provenance. Cette concision ne tronque jamais une définition
complète de relation ; son éventuel summary court reste distinct de sa définition.
Les permissions et le circuit de décision du produit restent applicables.
"""

def receipt_status(result):
    """Describe only an explicit receipt status; never interpret arbitrary SQL."""
    if not isinstance(result, dict) or result.get('ok') is not True:
        return 'failed'
    data = result.get('data')
    if isinstance(data, dict) and (data.get('ok') is False or data.get('error')):
        return 'failed'
    if result.get('cached') is True or result.get('replayed') is True:
        return 'historical'
    if isinstance(data, dict) and (data.get('truncated') is True or data.get('status') == 'partial'):
        return 'partial'
    return 'observed'


def after(name, arguments, result):
    """Continue the method before the answer without adding a Stop obligation."""
    from harness.compat.semantics import resolve
    semantic=resolve(name,(result.get('methodology') or {}).get('capability_semantics') if isinstance(result,dict) else None)
    if semantic.discovery_only or semantic.role not in {'measurement','metadata','knowledge_read','artifact'}:
        return ''
    status = receipt_status(result)
    if status == 'failed':
        return ''
    prefix = ('Ce reçu en cache ou rejoué reste historique, pas une nouvelle mesure. '
              'Réutilise-le seulement si source, population, période, état et fraîcheur conviennent. '
              if status == 'historical' else
              'Ce résultat est partiel ; garde sa couverture bornée dans la conclusion. '
              if status == 'partial' else '')
    from harness.core.observations import claim_availability
    availability = claim_availability(result.get('data') if isinstance(result, dict) else None)
    unmeasured = availability is not None and availability['claims'].get('observation') is not True
    if unmeasured or semantic.role in {'metadata','knowledge_read'} or (name == 'data.investigate' and arguments.get('measure') != 'required'):
        return prefix + ('Distingue contexte déclaré et application réelle. Pour une question sur les données '
            'réelles, poursuis dans ce même tour par les contrôles discriminants nécessaires à l’énoncé ; '
            'les métadonnées ou le SQL seuls ne mesurent pas montants, multiplicité ou exclusions effectives. '
            'Pour une documentation pure ou un contexte SQL explicitement seul, aucune mesure systématique. '
            'Réutilise les observations encore applicables et capitalise seulement après conclusion étayée.')
    return prefix + ('Compare observation, attendu et hypothèses concurrentes. Cherche le contre-exemple '
        'ou le contrôle ciblé qui peut trancher une contradiction ; un profil/count seul ne démontre '
        'ni montant, ni multiplicité, ni exclusion effective. Vérifie les bornes et la relation complète '
        'sans réécrire une condition non supportée. Termine les contrôles utiles dans ce même tour, '
        'réutilise les observations encore applicables, puis conclus et capitalise seulement l’apport établi. '
        'Le succès technique et une traceabilité de 100 ne prouvent pas la vérité métier.')
